# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Langer BPS 204 high-voltage EM fault injection device controller.

This module provides :class:`LangerBPS204` and its integrated pulse generator
:class:`BPS204PulseGenerator` for Electromagnetic Fault Injection (EMFI) with
Langer ICI-DP micro-probes.

Key Capabilities
----------------
* **Double-Pulse Injection**: Generates single or double pulses with fine
  inter-pulse offset control (approx. 25 ns to 336 ns in 0.7 ns steps).
* **Configurable Polarity**: Supports both positive and negative output pulses
  via :class:`~faultsmith.drivers.fault_injectors.PulsePolarityMixin`.
* **External Sync & Probe Triggering**: Supports free-running continuous mode,
  BPS SYNC single/double-edge triggering, and direct ICI-DP probe triggering.

Performance Stats
-----------------
* **Voltage**: 50--1000 V (queried dynamically from the connected unit).
* **Probes**: ICI-DP HH150/250/500/1000 (150 um to 1000 um probe tips).
* **Probe Pulse Length**: Constant 10 ns.
* **Main Trigger Delay**: approx. 35 ns fixed (trigger at the probe) or
  approx. 100--420 ns (trigger at the BPS 204 ``sync`` input, typ. 0.7 ns
  steps). The exact limits are unit-specific and queried from the connected
  unit.
* **Double-Pulse Offset**: ~25--336 ns (0.7 ns step resolution).

One Unit per Process
--------------------
Only one connected :class:`LangerBPS204` per process is supported due to process-wide
state in the shared library ``bps204.so``. Connecting a second instance raises
:class:`~faultsmith.core.errors.DeviceError`.

Installation & udev Rules
-------------------------
Copy the proprietary ``bps204.so`` shared library supplied by Langer into
``/usr/lib/``, ``/usr/local/lib/``, or ``~/.local/lib/`` (or pass
``library_path=...`` explicitly).

For non-root Linux access, install the following udev rules in
``/etc/udev/rules.d/99-langer-bps204.rules`` and reload with
``sudo udevadm control --reload-rules && sudo udevadm trigger``:

.. code-block:: text

    SUBSYSTEMS=="usb", ATTRS{manufacturer}=="Langer EMV-Tech.", \
        ATTRS{product}=="BPS204", MODE="0666"

    ACTION=="add", SUBSYSTEM=="usb", \
        ATTRS{manufacturer}=="Langer EMV-Tech.", \
        ATTRS{product}=="BPS204", \
        RUN+="/bin/sh -c 'chmod 666 /sys%p/%k:1.*/driver/unbind'"
"""

from __future__ import annotations

__doc_title__ = "Langer BPS 204"

import atexit
import ctypes
import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Protocol, cast, override

from faultsmith.core import (
    DeviceError,
    NotConnectedError,
    SDKError,
    requires_connection,
    tag_errors,
)
from faultsmith.devices.abstract import Device, Resettable
from faultsmith.drivers.fault_injectors import (
    EMFIInjector,
    EMFIInjectorCapabilities,
    PulsePolarity,
    PulsePolarityMixin,
)
from faultsmith.drivers.misc.usb_utils import USBDeviceNotFoundError, USBPort
from faultsmith.drivers.power import GuardedPowerSwitch, PowerSwitch
from faultsmith.drivers.signal_generation import (
    Continuous,
    EdgeTrigger,
    MultiplePulsesMixin,
    PulseGenerator,
    PulseGeneratorCapabilities,
    RisingEdgeTrigger,
    TriggerDelayMixin,
    TriggerMode,
    TriggerModeMixin,
    TriggerModeSpec,
)
from faultsmith.log import SourceLogger, fmt, get_logger

#: Default sysfs root used when unbinding ``ftdi_sio`` from BPS 204 interfaces.
_DEFAULT_SYS_ROOT: Path = Path("/sys")

#: Langer DLL error code indicating a voltage setpoint outside hardware bounds.
_BPS_ERR_VOLTAGE_OUT_OF_RANGE: int = 35

#: Raw trigger modes in which the hardware ignores the main trigger delay:
#: ``0`` (free-running), ``3`` and ``4`` (trigger at the probe).
_TRIGGER_MODES_WITHOUT_DELAY: frozenset[int] = frozenset({0, 3, 4})

#: Map from hardware polarity register value to :class:`PulsePolarity`.
_HW_TO_POLARITY: dict[int, PulsePolarity] = {
    0: PulsePolarity.POSITIVE,
    1: PulsePolarity.NEGATIVE,
}

#: Map from :class:`PulsePolarity` to hardware polarity register value.
_POLARITY_TO_HW: dict[PulsePolarity, int] = {
    PulsePolarity.POSITIVE: 0,
    PulsePolarity.NEGATIVE: 1,
}


class BPS204State(Enum):
    """Operating state reported by ``bps_get_state``."""

    #: Device is idle and not generating pulses.
    IDLE = 0
    #: Device is busy transitioning or processing a command.
    BUSY = 1
    #: Device is pulsing continuously in free-running mode.
    CONTINUOUS = 2
    #: Device is armed and waiting for an external BPS SYNC trigger.
    WAITING_SYNC_TRIGGER = 3
    #: Device is armed and waiting for a direct ICI-DP probe trigger.
    WAITING_PROBE_TRIGGER = 4


@dataclass(frozen=True)
class BPS204DeviceInfo:
    """Immutable hardware and firmware identity of a Langer BPS 204 unit."""

    #: Serial number of the connected BPS 204 unit.
    serial: int
    #: Device ID reported by ``bps_get_device_id``.
    device_id: int
    #: Firmware ID reported by ``bps_get_firmware_id``.
    firmware_id: int
    #: Hardware revision ID reported by ``bps_get_hardware_id``.
    hardware_id: int


@dataclass(frozen=True)
class BPS204ProbeInfo:
    """Immutable identity of the ICI-DP probe attached to a BPS 204 unit.

    Note:
        ``bps_get_probe_state`` from ``bps204.so`` is intentionally not bound
        because it appears broken in the vendor library (always returns ``0``
        even when a probe is connected and its serial number is detected).
    """

    #: Probe device ID reported by ``bps_get_probe_device_id``.
    device_id: int
    #: Probe firmware ID reported by ``bps_get_probe_firmware_id``.
    firmware_id: int
    #: Probe serial number reported by ``bps_get_probe_serial``.
    serial: int


@dataclass(frozen=True)
class BPSDoubleTrigger(TriggerMode):
    """Two rising edges on the BPS SYNC line trigger two EM pulses.

    In double-pulse mode (``num_pulses=2``), the BPS 204 does not auto-generate
    the second pulse; instead, two rising edges on the BPS SYNC input are
    expected, and each EM pulse is offset by ``trigger_delay`` from its
    respective rising edge. ``pulse_distance`` is ignored in this mode. In
    single-pulse mode (``num_pulses=1``), this behaves like a standard rising
    edge trigger.
    """


@dataclass(frozen=True)
class ProbeTriggerSingle(TriggerMode):
    """Trigger EM pulses directly on the ICI-DP probe via a single SYNC cable.

    The BPS 204 internal pulse generator is bypassed; ``pulse_width``,
    ``pulse_distance``, ``trigger_delay``, and ``frequency`` are ignored. EM
    pulses are emitted at a fixed delay (approx. 35 ns) after the trigger
    rising edge on the probe's ``SYNC 1`` input. In double-pulse mode, both
    trigger pulses are expected on ``SYNC 1``.
    """


@dataclass(frozen=True)
class ProbeTriggerDual(TriggerMode):
    """Trigger EM pulses directly on the ICI-DP probe via dual SYNC cables.

    Similar to :class:`ProbeTriggerSingle`, the BPS 204 internal pulse
    generator is bypassed and ``pulse_width``, ``pulse_distance``,
    ``trigger_delay``, and ``frequency`` are ignored. In double-pulse mode, the
    first pulse is triggered on ``SYNC 1`` and the second pulse on ``SYNC 2``
    of the ICI-DP probe.
    """


class _BPS204Library(Protocol):
    """Protocol matching the C functions exported by ``bps204.so``."""

    def bps_init(self) -> int:
        """Initialize the BPS 204 library."""

    def bps_destroy(self) -> int:
        """Shut down the BPS 204 library and stop background threads."""

    def bps_search(self, new_units_out: Any) -> int:
        """Add newly connected units to the library's device list."""

    def bps_connect_single(self, serial_out: Any) -> int:
        """Initialize, search, and write the serial of the first free unit."""

    def bps_open(self, serial: int) -> int:
        """Open a connection to the BPS 204 with ``serial``."""

    def bps_close(self, serial: int) -> int:
        """Close the connection to the BPS 204 with ``serial``."""

    def bps_lost_connection(self, serial: int, lost_out: Any) -> int:
        """Write ``1`` to ``lost_out`` if the USB connection was lost."""

    def bps_set_reset(self, serial: int) -> int:
        """Reset the BPS 204 unit to default settings."""

    def bps_control(self, serial: int, state: int) -> int:
        """Enable (``1``) or disable (``0``) high-voltage generation."""

    def bps_get_device_id(self, serial: int, out: Any) -> int:
        """Read the BPS 204 device ID."""

    def bps_get_firmware_id(self, serial: int, out: Any) -> int:
        """Read the BPS 204 firmware ID."""

    def bps_get_hardware_id(self, serial: int, out: Any) -> int:
        """Read the BPS 204 hardware ID."""

    def bps_get_state(self, serial: int, out: Any) -> int:
        """Read the BPS 204 operating state."""

    def bps_get_hv_state(self, serial: int, out: Any) -> int:
        """Read the high-voltage stability state (``0`` unstable, ``1`` stable)."""

    def bps_get_probe_device_id(self, serial: int, out: Any) -> int:
        """Read the attached probe device ID."""

    def bps_get_probe_firmware_id(self, serial: int, out: Any) -> int:
        """Read the attached probe firmware ID."""

    def bps_get_probe_serial(self, serial: int, out: Any) -> int:
        """Read the attached probe serial number."""

    def bps_get_pulse_level(self, serial: int, out: Any) -> int:
        """Read the output voltage setpoint in volts."""

    def bps_set_pulse_level(self, serial: int, level: float) -> int:
        """Write the output voltage setpoint in volts."""

    def bps_get_pulse_level_minimum(self, serial: int, out: Any) -> int:
        """Read the minimum supported output voltage in volts."""

    def bps_get_pulse_level_maximum(self, serial: int, out: Any) -> int:
        """Read the maximum supported output voltage in volts."""

    def bps_get_pulse_polarity(self, serial: int, out: Any) -> int:
        """Read the pulse polarity (``0`` positive, ``1`` negative)."""

    def bps_set_pulse_polarity(self, serial: int, polarity: int) -> int:
        """Write the pulse polarity (``0`` positive, ``1`` negative)."""

    def bps_get_trigger_delay(self, serial: int, channel: int, out: Any) -> int:
        """Read main (``0``) or delta (``1``) trigger delay in hardware steps."""

    def bps_set_trigger_delay(self, serial: int, channel: int, delay: int) -> int:
        """Write main (``0``) or delta (``1``) trigger delay in hardware steps."""

    def bps_get_main_trigger_delay_minimum(self, serial: int, out: Any) -> int:
        """Read the minimum main trigger delay in hardware steps."""

    def bps_get_main_trigger_delay_maximum(self, serial: int, out: Any) -> int:
        """Read the maximum main trigger delay in hardware steps."""

    def bps_get_delta_trigger_delay_minimum(self, serial: int, out: Any) -> int:
        """Read the minimum delta trigger delay in hardware steps."""

    def bps_get_delta_trigger_delay_maximum(self, serial: int, out: Any) -> int:
        """Read the maximum delta trigger delay in hardware steps."""

    def bps_get_pulse_frequency(self, serial: int, out: Any) -> int:
        """Read the continuous-mode pulse frequency in Hz."""

    def bps_set_pulse_frequency(self, serial: int, frequency: float) -> int:
        """Write the continuous-mode pulse frequency in Hz."""

    def bps_get_pulse_frequency_minimum(self, serial: int, out: Any) -> int:
        """Read the minimum continuous-mode pulse frequency in Hz."""

    def bps_get_pulse_frequency_maximum(self, serial: int, out: Any) -> int:
        """Read the maximum continuous-mode pulse frequency in Hz."""

    def bps_get_pulse_mode(self, serial: int, out: Any) -> int:
        """Read the pulse mode (``0`` single pulse, ``1`` double pulse)."""

    def bps_set_pulse_mode(self, serial: int, mode: int) -> int:
        """Write the pulse mode (``0`` single pulse, ``1`` double pulse)."""

    def bps_get_trigger_mode(self, serial: int, out: Any) -> int:
        """Read the hardware trigger mode code (``0``--``4``)."""

    def bps_set_trigger_mode(self, serial: int, mode: int) -> int:
        """Write the hardware trigger mode code (``0``--``4``)."""


#: Explicit ``ctypes`` ``argtypes`` for every ``bps204.so`` function used.
_LIBRARY_ARGTYPES: dict[str, list[Any]] = {
    "bps_init": [],
    "bps_destroy": [],
    "bps_search": [ctypes.POINTER(ctypes.c_uint8)],
    "bps_connect_single": [ctypes.POINTER(ctypes.c_uint32)],
    "bps_open": [ctypes.c_uint32],
    "bps_close": [ctypes.c_uint32],
    "bps_lost_connection": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8)],
    "bps_set_reset": [ctypes.c_uint32],
    "bps_control": [ctypes.c_uint32, ctypes.c_uint8],
    "bps_get_device_id": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_firmware_id": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_hardware_id": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_state": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8)],
    "bps_get_hv_state": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8)],
    "bps_get_probe_device_id": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_probe_firmware_id": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_probe_serial": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)],
    "bps_get_pulse_level": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)],
    "bps_set_pulse_level": [ctypes.c_uint32, ctypes.c_float],
    "bps_get_pulse_level_minimum": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)],
    "bps_get_pulse_level_maximum": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)],
    "bps_get_pulse_polarity": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8)],
    "bps_set_pulse_polarity": [ctypes.c_uint32, ctypes.c_uint8],
    "bps_get_trigger_delay": [
        ctypes.c_uint32,
        ctypes.c_uint8,
        ctypes.POINTER(ctypes.c_uint16),
    ],
    "bps_set_trigger_delay": [ctypes.c_uint32, ctypes.c_uint8, ctypes.c_uint16],
    "bps_get_main_trigger_delay_minimum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint16),
    ],
    "bps_get_main_trigger_delay_maximum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint16),
    ],
    "bps_get_delta_trigger_delay_minimum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint16),
    ],
    "bps_get_delta_trigger_delay_maximum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint16),
    ],
    "bps_get_pulse_frequency": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)],
    "bps_set_pulse_frequency": [ctypes.c_uint32, ctypes.c_float],
    "bps_get_pulse_frequency_minimum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_float),
    ],
    "bps_get_pulse_frequency_maximum": [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_float),
    ],
    "bps_get_pulse_mode": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint16)],
    "bps_set_pulse_mode": [ctypes.c_uint32, ctypes.c_uint8],
    "bps_get_trigger_mode": [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint16)],
    "bps_set_trigger_mode": [ctypes.c_uint32, ctypes.c_uint8],
}


def _configure_library(lib: ctypes.CDLL) -> _BPS204Library:
    """Configure explicit ``argtypes`` and ``restype`` on a loaded ``bps204.so``.

    Args:
        lib: Loaded :class:`ctypes.CDLL` handle for ``bps204.so``.

    Returns:
        The configured library typed as :class:`_BPS204Library`.
    """
    for name, argtypes in _LIBRARY_ARGTYPES.items():
        fn = getattr(lib, name)
        fn.argtypes = argtypes
        fn.restype = ctypes.c_int
    return cast("_BPS204Library", lib)


def _default_library_candidates() -> tuple[Path, ...]:
    """Return standard search paths for ``bps204.so`` in priority order.

    Returns:
        Tuple of candidate library paths.
    """
    return (
        Path("/usr/lib/bps204.so"),
        Path("/usr/local/lib/bps204.so"),
        Path.home() / ".local" / "lib" / "bps204.so",
        Path(__file__).resolve().parent / "bps204.so",
    )


def _load_bps204_library(
    library_path: Path | None = None,
    *,
    search_paths: Sequence[Path] | None = None,
) -> _BPS204Library:
    """Locate, load, and configure the Langer ``bps204.so`` shared library.

    Args:
        library_path: Explicit path to ``bps204.so``. When omitted, standard
            system and user library directories are searched. Defaults to
            ``None``.
        search_paths: Optional override for the fallback search locations
            (used in tests). Defaults to ``None``.

    Returns:
        Configured :class:`_BPS204Library` handle.

    Raises:
        FileNotFoundError: If ``bps204.so`` cannot be found at ``library_path``
            or in any standard search location.
    """
    if library_path is not None:
        if not library_path.is_file():
            raise FileNotFoundError(
                f"Specified BPS 204 library not found at '{library_path}'."
            )
        return _configure_library(ctypes.cdll.LoadLibrary(str(library_path)))

    candidates = (
        tuple(search_paths)
        if search_paths is not None
        else _default_library_candidates()
    )
    for candidate in candidates:
        if candidate.is_file():
            return _configure_library(ctypes.cdll.LoadLibrary(str(candidate)))

    searched = ", ".join(str(p) for p in candidates)
    raise FileNotFoundError(
        "Cannot find 'bps204.so' shared library. Copy it from the Langer USB "
        "drive to /usr/lib/, /usr/local/lib/, or ~/.local/lib/, or pass "
        f"library_path=... (searched: {searched})."
    )


class _ProcessState:
    """State of ``bps204.so``, which exists once per process."""

    #: Loaded library, or ``None`` before the first :meth:`LangerBPS204.connect`.
    library: ClassVar[_BPS204Library | None] = None

    #: Instance holding the open unit, or ``None``.
    owner: ClassVar[LangerBPS204 | None] = None


def _shared_library(library_path: Path | None) -> _BPS204Library:
    """Load ``bps204.so`` once per process and shut it down at exit.

    ``bps_destroy`` stops background threads that only loading the library
    starts, and a second call aborts the process. Exiting without it aborts
    too. It therefore runs exactly once, as an :mod:`atexit` handler.

    Args:
        library_path: Explicit path to ``bps204.so``, or ``None`` for the
            standard search order. Ignored once the library is loaded.

    Returns:
        The library handle shared by the whole process.
    """
    if _ProcessState.library is None:
        lib = _load_bps204_library(library_path)
        atexit.register(lib.bps_destroy)
        _ProcessState.library = lib
    return _ProcessState.library


def _validate_positive_finite(name: str, value: float) -> float:
    """Validate that ``value`` is a finite strictly positive real number.

    Args:
        name: Parameter name used in error messages.
        value: Value to validate.

    Returns:
        The validated value as a ``float``.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not a real number.
        ValueError: If ``value`` is non-finite or ``<= 0``.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number, got {type(value).__name__}.")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number, got {value!r}.")
    return float(value)


def _main_delay_steps_to_ns(steps: int) -> float:
    """Convert raw main trigger delay hardware steps to nanoseconds.

    Args:
        steps: Non-negative hardware register step count.

    Returns:
        Approximate main trigger delay in nanoseconds.
    """
    return (
        LangerBPS204.MAIN_TRIGGER_DELAY_OFFSET_NS + steps * LangerBPS204.DELAY_STEP_NS
    )


def _main_delay_ns_to_steps(delay_ns: float, *, min_steps: int, max_steps: int) -> int:
    """Convert a main trigger delay in nanoseconds to clamped hardware steps.

    Args:
        delay_ns: Requested trigger delay in nanoseconds.
        min_steps: Inclusive minimum hardware step count.
        max_steps: Inclusive maximum hardware step count.

    Returns:
        Nearest hardware step count clamped to ``[min_steps, max_steps]``.
    """
    steps = round(
        (delay_ns - LangerBPS204.MAIN_TRIGGER_DELAY_OFFSET_NS)
        / LangerBPS204.DELAY_STEP_NS
    )
    return max(min_steps, min(max_steps, steps))


def _delta_delay_steps_to_ns(steps: int) -> float:
    """Convert raw delta trigger delay hardware steps to pulse distance in ns.

    Args:
        steps: Hardware register step count.

    Returns:
        Approximate inter-pulse distance in nanoseconds.
    """
    return (
        steps - LangerBPS204.DELTA_TRIGGER_DELAY_OFFSET_STEPS
    ) * LangerBPS204.DELAY_STEP_NS


def _delta_delay_ns_to_steps(
    distance_ns: float, *, min_steps: int, max_steps: int
) -> int:
    """Convert a pulse distance in nanoseconds to clamped delta delay steps.

    Args:
        distance_ns: Requested inter-pulse distance in nanoseconds.
        min_steps: Inclusive minimum hardware step count.
        max_steps: Inclusive maximum hardware step count.

    Returns:
        Nearest hardware step count clamped to ``[min_steps, max_steps]``.
    """
    steps = round(
        distance_ns / LangerBPS204.DELAY_STEP_NS
        + LangerBPS204.DELTA_TRIGGER_DELAY_OFFSET_STEPS
    )
    return max(min_steps, min(max_steps, steps))


def _unbind_ftdi_sio(
    usb_port: USBPort | None,
    *,
    logger: SourceLogger,
    sys_root: Path = _DEFAULT_SYS_ROOT,
) -> None:
    """Unbind the Linux ``ftdi_sio`` kernel driver from BPS 204 USB interfaces.

    ``bps204.so`` uses ``libftd2xx`` directly and cannot open the device while
    the kernel's ``ftdi_sio`` driver holds its USB interface. Interfaces bound
    to any other driver are left alone.

    Args:
        usb_port: Specific :class:`USBPort` to unbind, or ``None`` to unbind
            all connected Langer BPS 204 USB devices.
        logger: Component logger used for diagnostic messages.
        sys_root: Root of the sysfs tree. Defaults to ``Path("/sys")``.

    Raises:
        USBDeviceNotFoundError: If no matching BPS 204 USB device is connected.
        PermissionError: If the sysfs ``driver/unbind`` file is not writable
            (typically missing udev rules).
    """
    if usb_port is not None:
        if not usb_port.is_connected:
            raise USBDeviceNotFoundError(
                f"No Langer BPS 204 USB device connected to port {usb_port.name}."
            )
        ports = [usb_port]
    else:
        ports = USBPort.find_all(
            manufacturer=LangerBPS204.USB_MANUFACTURER,
            product=LangerBPS204.USB_PRODUCT,
            sys_root=sys_root,
        )
        if not ports:
            raise USBDeviceNotFoundError(
                "No connected Langer BPS 204 USB device found "
                f"(manufacturer={LangerBPS204.USB_MANUFACTURER!r}, "
                f"product={LangerBPS204.USB_PRODUCT!r})."
            )

    for port in ports:
        for interface_id in port.info().interfaces:
            driver_dir = port.sysfs_dir / interface_id / "driver"
            # A unit opened by another process is bound to "usbfs"; unbinding
            # that would take the unit away from it.
            if driver_dir.resolve().name != "ftdi_sio":
                continue
            unbind_path = driver_dir / "unbind"
            try:
                unbind_path.write_text(interface_id, encoding="utf-8")
            except PermissionError as err:
                raise PermissionError(
                    f"No permission to write to '{unbind_path}'. Install the "
                    "Langer BPS 204 udev rules and replug the device."
                ) from err
            logger.debug("Unbound kernel driver from USB interface %s", interface_id)


class LangerBPS204(Device, Resettable, PulsePolarityMixin, EMFIInjector):
    """Device controller for the Langer BPS 204 EMFI pulse source.

    Exposes HV output control and polarity configuration via
    :class:`~faultsmith.drivers.fault_injectors.EMFIInjector` /
    :class:`~faultsmith.drivers.fault_injectors.PulsePolarityMixin`, and timing
    and trigger control via :attr:`pulsegen` (:class:`BPS204PulseGenerator`).
    """

    #: USB manufacturer descriptor string used for sysfs driver unbinding.
    USB_MANUFACTURER: ClassVar[str] = "Langer EMV-Tech."

    #: USB product descriptor string used for sysfs driver unbinding.
    USB_PRODUCT: ClassVar[str] = "BPS204"

    #: Approximate duration of one hardware delay register step in nanoseconds.
    DELAY_STEP_NS: ClassVar[float] = 0.7

    #: Fixed propagation delay offset of the BPS 204 main trigger path in ns.
    MAIN_TRIGGER_DELAY_OFFSET_NS: ClassVar[float] = 105.0

    #: Internal hardware step offset subtracted when computing pulse distance.
    DELTA_TRIGGER_DELAY_OFFSET_STEPS: ClassVar[int] = 29

    #: Fixed output pulse width in nanoseconds for ICI-DP micro-probes.
    FIXED_PULSE_WIDTH_NS: ClassVar[float] = 10.0

    #: Default timeout in seconds when waiting for HV stabilization.
    DEFAULT_HV_STABILITY_TIMEOUT: ClassVar[float] = 5.0

    #: Polling interval in seconds while waiting for HV stabilization.
    _hv_poll_interval: float = 0.1

    #: Settling delay in seconds after disarming the HV output.
    _disarm_settle_delay: float = 0.5

    #: Settling delay in seconds between disarm and re-arm on trigger mode switch.
    _rearm_settle_delay: float = 0.1

    #: Serial number requested by the caller, or ``None`` for any free unit.
    _requested_serial: int | None

    #: Optional physical USB port of the BPS 204 unit.
    _usb_port: USBPort | None

    #: Explicit path to ``bps204.so``, or ``None`` for standard search order.
    _library_path: Path | None

    #: Default HV stabilization timeout in seconds.
    _hv_stability_timeout: float

    #: Private handle to the loaded ``bps204.so`` shared library.
    _lib: _BPS204Library | None

    #: Active serial handle opened with ``bps_open``, or ``None`` if closed.
    _bps_serial: int | None

    #: Cached frozen EMFI capabilities queried during :meth:`connect`.
    _capabilities: EMFIInjectorCapabilities | None

    #: Whether HV generation was switched on by this driver.
    _hv_enabled: bool

    #: Integrated pulse generator sub-driver.
    _pulsegen: BPS204PulseGenerator

    def __init__(
        self,
        serial: int | None = None,
        *,
        usb_port: USBPort | str | None = None,
        library_path: str | os.PathLike[str] | None = None,
        power: PowerSwitch | None = None,
        hv_stability_timeout: float = DEFAULT_HV_STABILITY_TIMEOUT,
        label: str | None = None,
    ) -> None:
        """Initialize a :class:`LangerBPS204` controller without hardware I/O.

        ``bps204.so`` is loaded lazily during :meth:`connect`.

        Args:
            serial: Optional numeric serial of the BPS 204 unit to open. When
                omitted, :meth:`connect` opens the first free unit. Defaults to
                ``None``.
            usb_port: Optional physical USB port or topology string (e.g.
                ``"3-1.4"``) used to scope ``ftdi_sio`` driver unbinding.
                Defaults to ``None``.
            library_path: Optional explicit path to ``bps204.so``. Defaults to
                ``None`` (searches standard system/user library paths). The
                library is loaded once per process, by the first
                :meth:`connect`.
            power: Optional external :class:`PowerSwitch` (e.g. a switched
                mains outlet). Wrapped in :class:`GuardedPowerSwitch` so
                cutting power always disarms and disconnects first. Defaults to
                ``None``.
            hv_stability_timeout: Default timeout in seconds when waiting for
                the HV stage to stabilize after arming or changing voltage.
                Defaults to :attr:`DEFAULT_HV_STABILITY_TIMEOUT` (``5.0``).
            label: Optional custom log source label. Defaults to ``None``.

        Raises:
            TypeError: If ``serial`` is not an ``int`` (or is a ``bool``), or
                if ``hv_stability_timeout`` is not a real number.
            ValueError: If ``serial`` is not positive, or if
                ``hv_stability_timeout`` is not finite and positive.
        """
        if serial is not None:
            if isinstance(serial, bool) or not isinstance(serial, int):
                raise TypeError(
                    f"serial must be an int or None, got {type(serial).__name__}."
                )
            if serial <= 0:
                raise ValueError(f"serial must be a positive int, got {serial!r}.")

        validated_timeout = _validate_positive_finite(
            "hv_stability_timeout", hv_stability_timeout
        )

        resolved_port: USBPort | None = None
        if usb_port is not None:
            resolved_port = (
                usb_port if isinstance(usb_port, USBPort) else USBPort(usb_port)
            )

        initial_id = (
            str(serial)
            if serial is not None
            else (resolved_port.name if resolved_port is not None else "")
        )
        super().__init__(id=initial_id, label=label)

        self._requested_serial = serial
        self._usb_port = resolved_port
        self._library_path = Path(library_path) if library_path is not None else None
        self._hv_stability_timeout = validated_timeout
        self._lib = None
        self._bps_serial = None
        self._capabilities = None
        self._hv_enabled = False

        self._pulsegen = BPS204PulseGenerator(self)

        if power is not None:
            self.power = GuardedPowerSwitch(
                power, before_off=self._prepare_for_power_off
            )

    def _prepare_for_power_off(self) -> None:
        """Attempt to disarm and disconnect cleanly before cutting power."""
        if self._bps_serial is None:
            return
        try:
            self.disconnect()
        except Exception as err:
            self._bps_serial = None
            self._capabilities = None
            self._pulsegen._clear_cached_limits()
            self._logger.warning(
                fmt.Safety(
                    f"Clean disarm/disconnect failed before power-off ({err}); "
                    "proceeding with power-off"
                )
            )

    def _check_rc(self, func_name: str, error_code: int) -> None:
        """Raise :class:`SDKError` if a ``bps204.so`` call returned non-zero.

        Args:
            func_name: Name of the C library function that was called.
            error_code: Integer status code returned by ``bps204.so``.

        Raises:
            SDKError: If ``error_code != 0``.
        """
        if error_code != 0:
            raise SDKError(self, f"{func_name}() failed with error code {error_code}.")

    def _require_handle(self) -> tuple[_BPS204Library, int]:
        """Return ``(lib, serial)`` assuming the connection guard passed.

        Returns:
            Tuple of the loaded :class:`_BPS204Library` and open serial handle.

        Raises:
            DeviceError: If the internal library or serial handle is unset.
        """
        if self._lib is None or self._bps_serial is None:
            raise DeviceError(self, "BPS 204 library handle is not initialized.")
        return self._lib, self._bps_serial

    def _acquire_library(self) -> _BPS204Library:
        """Load and return ``bps204.so`` if not already loaded.

        Returns:
            Loaded :class:`_BPS204Library` handle.
        """
        if self._lib is None:
            self._lib = _shared_library(self._library_path)
        return self._lib

    @property
    def usb_port(self) -> USBPort | None:
        """Physical USB port passed at construction, or ``None`` (read-only)."""
        return self._usb_port

    @property
    def pulsegen(self) -> BPS204PulseGenerator:
        """Integrated pulse generator sub-driver for this BPS 204 (read-only)."""
        return self._pulsegen

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    @tag_errors
    @override
    def connect(self) -> None:
        """Unbind ``ftdi_sio``, open the BPS 204 via ``bps204.so``, and reset.

        Note:
            Device discovery and selection are handled by ``bps204.so`` based
            on ``serial``; ``usb_port`` only restricts ``ftdi_sio`` unbinding.
            When multiple units are attached, pass ``serial`` explicitly to
            target a specific device.

        Raises:
            FileNotFoundError: If ``bps204.so`` cannot be located.
            USBDeviceNotFoundError: If no Langer BPS 204 USB device is found.
            PermissionError: If ``ftdi_sio`` cannot be unbound due to missing
                udev permissions.
            ~faultsmith.core.errors.DeviceError: If another instance in this
                process is connected.
            ~faultsmith.core.errors.SDKError: If ``bps204.so`` returns a
                non-zero error code during initialization or open.
        """
        if self._bps_serial is not None:
            self.disconnect()

        if _ProcessState.owner is not None:
            raise DeviceError(
                self,
                "Only one BPS 204 per process is supported; "
                "disconnect the other instance first.",
            )

        lib = self._acquire_library()
        _unbind_ftdi_sio(self._usb_port, logger=self._logger)

        if self._requested_serial is None:
            bps_serial = ctypes.c_uint32()
            error_code = lib.bps_connect_single(ctypes.byref(bps_serial))
            if error_code != 0 or bps_serial.value == 0:
                raise SDKError(
                    self,
                    f"bps_connect_single() failed (error code {error_code}, "
                    f"serial={bps_serial.value}). Check USB connection and udev rules.",
                )
            opened_serial = int(bps_serial.value)
        else:
            # bps_open accepts only units that bps_search has found.
            new_units = ctypes.c_uint8()
            self._check_rc("bps_init", lib.bps_init())
            self._check_rc("bps_search", lib.bps_search(ctypes.byref(new_units)))
            opened_serial = self._requested_serial

        self._check_rc("bps_open", lib.bps_open(opened_serial))
        _ProcessState.owner = self
        self._bps_serial = opened_serial
        self.id = str(opened_serial)

        try:
            self._capabilities = self._query_capabilities()
            self._pulsegen._refresh_limits()
            probe = self.probe_info
            self._logger.debug(
                "Connected to BPS 204 serial=%d (probe id=%d, serial=%d, fw=%d)",
                opened_serial,
                probe.device_id,
                probe.serial,
                probe.firmware_id,
            )
            self.reset()
        except Exception:
            # Keep the original error: a cleanup failure is only logged.
            try:
                self.disconnect()
            except Exception as cleanup_err:
                self._logger.warning(
                    "Error during cleanup after failed connect() (%s: %s)",
                    type(cleanup_err).__name__,
                    cleanup_err,
                )
            raise

        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        """Disarm and close the BPS 204 connection safely and idempotently.

        ``bps204.so`` itself stays loaded until the process exits.
        """
        if self._bps_serial is None or self._lib is None:
            return

        lib = self._lib
        serial = self._bps_serial
        try:
            if self.is_connected:
                self.disarm()
        finally:
            self._bps_serial = None
            self._capabilities = None
            self._hv_enabled = False
            self._pulsegen._clear_cached_limits()
            _ProcessState.owner = None
            try:
                self._check_rc("bps_close", lib.bps_close(serial))
            finally:
                self._logger.info(fmt.State("connected", "disconnected"))

    @property
    @override
    def is_connected(self) -> bool:
        """Whether the BPS 204 currently has an active USB connection.

        A failing ``bps_lost_connection`` query (e.g. after the USB cable was
        pulled) counts as disconnected and is logged as a warning, so guarded
        methods raise :class:`~faultsmith.core.errors.NotConnectedError`.
        """
        if self._bps_serial is None or self._lib is None:
            return False

        lost = ctypes.c_uint8()
        error_code = self._lib.bps_lost_connection(self._bps_serial, ctypes.byref(lost))
        if error_code != 0:
            self._logger.warning(
                "bps_lost_connection() failed with error code %d; "
                "treating the BPS 204 as disconnected",
                error_code,
            )
            return False
        return lost.value == 0

    @requires_connection
    @override
    def reset(self) -> None:
        """Disarm, reset the BPS 204 hardware, and restore default trigger mode.

        Switches HV generation off, issues ``bps_set_reset``, and configures
        :attr:`pulsegen` for ``EdgeTrigger(slope="rising")``. The device is
        disarmed afterwards.
        """
        lib, serial = self._require_handle()
        # Disarm first: the trigger mode switch below re-arms while HV is on.
        self.disarm()
        self._logger.info("Issuing hardware reset to Langer BPS 204.")
        self._check_rc("bps_set_reset", lib.bps_set_reset(serial))
        self._pulsegen.trigger_mode = EdgeTrigger(slope="rising")

    # ---------------------------------------------------------------------------- #
    #                          EMFIInjector Base Methods                           #
    # ---------------------------------------------------------------------------- #

    @property
    @requires_connection
    @override
    def capabilities(self) -> EMFIInjectorCapabilities:
        """Hardware capabilities and voltage limits queried at connect (read-only)."""
        if self._capabilities is None:
            self._capabilities = self._query_capabilities()
        return self._capabilities

    @requires_connection
    @override
    def arm(self, timeout: float | None = None) -> None:
        """Enable high-voltage generation and wait until HV output is stable.

        Depending on the active trigger mode, the BPS 204 either begins pulsing
        immediately (:class:`~faultsmith.drivers.signal_generation.Continuous`)
        or waits for an external trigger. Arming fails if no probe or HV cable
        is attached.

        Args:
            timeout: Maximum seconds to wait for HV stabilization. Defaults to
                the ``hv_stability_timeout`` passed to ``__init__``.

        Raises:
            TypeError: If ``timeout`` is a ``bool`` or not a real number.
            ValueError: If ``timeout`` is not finite and positive.
            TimeoutError: If the high voltage does not stabilize within
                ``timeout``.
            ~faultsmith.core.errors.SDKError: If ``bps_control`` fails.
        """
        self._logger.warning(
            fmt.Safety(
                "Langer BPS 204 couples HV and trigger: arming high voltage "
                "also arms pulse generation"
            )
        )
        self._arm_hv(timeout=timeout)

    @requires_connection
    @override
    def disarm(self) -> None:
        """Stop high-voltage generation and wait for the HV stage to settle."""
        lib, serial = self._require_handle()
        self._check_rc("bps_control", lib.bps_control(serial, 0))
        self._hv_enabled = False
        if self._disarm_settle_delay > 0:
            time.sleep(self._disarm_settle_delay)
        self._logger.info(fmt.Safety("Langer BPS 204 disarmed"))

    @property
    @requires_connection
    @override
    def is_armed(self) -> bool:
        """Whether high-voltage generation is currently active and stable."""
        return self._is_hv_stable()

    @requires_connection
    @override
    def _get_voltage(self) -> float:
        lib, serial = self._require_handle()
        level = ctypes.c_float()
        self._check_rc(
            "bps_get_pulse_level", lib.bps_get_pulse_level(serial, ctypes.byref(level))
        )
        return float(level.value)

    @requires_connection
    @override
    def _set_voltage(self, value: float) -> None:
        lib, serial = self._require_handle()
        error_code = lib.bps_set_pulse_level(serial, float(value))
        if error_code == _BPS_ERR_VOLTAGE_OUT_OF_RANGE:
            caps = self.capabilities
            raise ValueError(
                f"Voltage {value} V is outside valid range "
                f"[{caps.min_voltage}, {caps.max_voltage}] V."
            )
        self._check_rc("bps_set_pulse_level", error_code)

        # A new level makes HV unstable for a while, so check the switch state
        # instead of is_armed (HV stability).
        if self._hv_enabled:
            self._wait_hv_stability(timeout=self._hv_stability_timeout)

    @requires_connection
    @override
    def _get_pulse_polarity(self) -> PulsePolarity:
        lib, serial = self._require_handle()
        raw = ctypes.c_uint8()
        self._check_rc(
            "bps_get_pulse_polarity",
            lib.bps_get_pulse_polarity(serial, ctypes.byref(raw)),
        )
        polarity = _HW_TO_POLARITY.get(raw.value)
        if polarity is None:
            raise DeviceError(
                self, f"BPS 204 reported unknown pulse polarity code {raw.value!r}."
            )
        return polarity

    @requires_connection
    @override
    def _set_pulse_polarity(self, value: PulsePolarity) -> None:
        lib, serial = self._require_handle()
        self._check_rc(
            "bps_set_pulse_polarity",
            lib.bps_set_pulse_polarity(serial, _POLARITY_TO_HW[value]),
        )

    # ---------------------------------------------------------------------------- #
    #                         Device Metadata & Status                             #
    # ---------------------------------------------------------------------------- #

    @property
    @requires_connection
    def device_info(self) -> BPS204DeviceInfo:
        """Hardware and firmware identifiers of the connected BPS 204 (read-only)."""
        lib, serial = self._require_handle()
        device_id = ctypes.c_uint32()
        firmware_id = ctypes.c_uint32()
        hardware_id = ctypes.c_uint32()
        self._check_rc(
            "bps_get_device_id", lib.bps_get_device_id(serial, ctypes.byref(device_id))
        )
        self._check_rc(
            "bps_get_firmware_id",
            lib.bps_get_firmware_id(serial, ctypes.byref(firmware_id)),
        )
        self._check_rc(
            "bps_get_hardware_id",
            lib.bps_get_hardware_id(serial, ctypes.byref(hardware_id)),
        )
        return BPS204DeviceInfo(
            serial=serial,
            device_id=int(device_id.value),
            firmware_id=int(firmware_id.value),
            hardware_id=int(hardware_id.value),
        )

    @property
    @requires_connection
    def probe_info(self) -> BPS204ProbeInfo:
        """Identity of the connected ICI-DP probe (read-only)."""
        lib, serial = self._require_handle()
        probe_id = ctypes.c_uint32()
        probe_fw = ctypes.c_uint32()
        probe_serial = ctypes.c_uint32()
        self._check_rc(
            "bps_get_probe_device_id",
            lib.bps_get_probe_device_id(serial, ctypes.byref(probe_id)),
        )
        self._check_rc(
            "bps_get_probe_firmware_id",
            lib.bps_get_probe_firmware_id(serial, ctypes.byref(probe_fw)),
        )
        self._check_rc(
            "bps_get_probe_serial",
            lib.bps_get_probe_serial(serial, ctypes.byref(probe_serial)),
        )
        return BPS204ProbeInfo(
            device_id=int(probe_id.value),
            firmware_id=int(probe_fw.value),
            serial=int(probe_serial.value),
        )

    @property
    @requires_connection
    def state(self) -> BPS204State:
        """Current operating state reported by the BPS 204 (read-only).

        Raises:
            ~faultsmith.core.errors.DeviceError: If the hardware reports an
                unrecognized state code.
        """
        lib, serial = self._require_handle()
        raw = ctypes.c_uint8()
        self._check_rc("bps_get_state", lib.bps_get_state(serial, ctypes.byref(raw)))
        try:
            return BPS204State(raw.value)
        except ValueError as err:
            raise DeviceError(
                self, f"BPS 204 reported unknown state code {raw.value!r}."
            ) from err

    # ---------------------------------------------------------------------------- #
    #                         Internal Hardware Primitives                         #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def _is_hv_stable(self) -> bool:
        """Return whether high-voltage output is set and stable.

        Returns:
            ``True`` if ``bps_get_hv_state`` reports a stable HV output.

        Raises:
            ~faultsmith.core.errors.SDKError: If ``bps_get_hv_state`` fails.
        """
        lib, serial = self._require_handle()
        hv_state = ctypes.c_uint8()
        self._check_rc(
            "bps_get_hv_state", lib.bps_get_hv_state(serial, ctypes.byref(hv_state))
        )
        return hv_state.value == 1

    def _arm_hv(self, timeout: float | None = None) -> None:
        """Enable HV generation and wait for stability without coupling warning.

        If the wait fails or is interrupted, HV generation is switched off
        again (best effort) and ``TimeoutError`` is raised.

        Args:
            timeout: Maximum seconds to wait for HV stabilization. Defaults to
                ``None``, which uses the ``hv_stability_timeout`` passed to
                ``__init__``.

        Raises:
            TypeError: If ``timeout`` is a ``bool`` or not a real number.
            ValueError: If ``timeout`` is not finite and positive.
            TimeoutError: If the high voltage does not stabilize within
                ``timeout``.
            ~faultsmith.core.errors.SDKError: If ``bps_control`` or
                ``bps_get_hv_state`` fails.
        """
        wait_timeout = (
            self._hv_stability_timeout
            if timeout is None
            else _validate_positive_finite("timeout", timeout)
        )
        lib, serial = self._require_handle()
        self._check_rc("bps_control", lib.bps_control(serial, 1))
        self._hv_enabled = True
        try:
            self._wait_hv_stability(timeout=wait_timeout)
        except BaseException as err:
            # Never leave HV on after a failed or interrupted arm.
            try:
                self._check_rc("bps_control", lib.bps_control(serial, 0))
            except Exception as off_err:
                self._logger.warning(
                    fmt.Safety(
                        f"Arming failed ({type(err).__name__}) and switching HV "
                        f"off again also failed ({off_err}); HV may still be on"
                    )
                )
            else:
                self._hv_enabled = False
                self._logger.warning(
                    fmt.Safety(
                        f"Arming failed ({type(err).__name__}); HV switched off again"
                    )
                )
            raise
        self._logger.info(fmt.Safety("Langer BPS 204 armed (HV stable)"))

    def _query_capabilities(self) -> EMFIInjectorCapabilities:
        """Query voltage limits from the connected BPS 204.

        Returns:
            Frozen :class:`EMFIInjectorCapabilities` with queried voltage bounds.
        """
        lib, serial = self._require_handle()
        min_v = ctypes.c_float()
        max_v = ctypes.c_float()
        self._check_rc(
            "bps_get_pulse_level_minimum",
            lib.bps_get_pulse_level_minimum(serial, ctypes.byref(min_v)),
        )
        self._check_rc(
            "bps_get_pulse_level_maximum",
            lib.bps_get_pulse_level_maximum(serial, ctypes.byref(max_v)),
        )
        return EMFIInjectorCapabilities(
            min_voltage=float(min_v.value),
            max_voltage=float(max_v.value),
            supported_polarities=(PulsePolarity.POSITIVE, PulsePolarity.NEGATIVE),
        )

    def _wait_hv_stability(self, *, timeout: float) -> None:
        """Poll ``_is_hv_stable`` until True or ``timeout`` expires.

        Args:
            timeout: Maximum wait time in seconds.

        Raises:
            TimeoutError: If HV output does not stabilize within ``timeout``.
        """
        deadline = time.monotonic() + timeout
        while not self._is_hv_stable():
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"High voltage did not stabilize within {timeout} s."
                )
            time.sleep(self._hv_poll_interval)

    @requires_connection
    def _get_raw_trigger_delay(self, channel: int) -> int:
        """Read raw main (``0``) or delta (``1``) trigger delay steps.

        Args:
            channel: Delay channel (``0`` main, ``1`` delta).

        Returns:
            Raw hardware step count.
        """
        lib, serial = self._require_handle()
        delay = ctypes.c_uint16()
        self._check_rc(
            "bps_get_trigger_delay",
            lib.bps_get_trigger_delay(serial, channel, ctypes.byref(delay)),
        )
        return int(delay.value)

    @requires_connection
    def _set_raw_trigger_delay(self, channel: int, steps: int) -> None:
        """Write raw main (``0``) or delta (``1``) trigger delay steps.

        Args:
            channel: Delay channel (``0`` main, ``1`` delta).
            steps: Raw hardware step count.
        """
        lib, serial = self._require_handle()
        self._check_rc(
            "bps_set_trigger_delay", lib.bps_set_trigger_delay(serial, channel, steps)
        )

    @requires_connection
    def _get_main_trigger_delay_step_bounds(self) -> tuple[int, int]:
        """Query minimum and maximum raw main trigger delay steps.

        Returns:
            Tuple ``(min_steps, max_steps)``.
        """
        lib, serial = self._require_handle()
        min_steps = ctypes.c_uint16()
        max_steps = ctypes.c_uint16()
        self._check_rc(
            "bps_get_main_trigger_delay_minimum",
            lib.bps_get_main_trigger_delay_minimum(serial, ctypes.byref(min_steps)),
        )
        self._check_rc(
            "bps_get_main_trigger_delay_maximum",
            lib.bps_get_main_trigger_delay_maximum(serial, ctypes.byref(max_steps)),
        )
        return int(min_steps.value), int(max_steps.value)

    @requires_connection
    def _get_delta_trigger_delay_step_bounds(self) -> tuple[int, int]:
        """Query minimum and maximum raw delta trigger delay steps.

        Returns:
            Tuple ``(min_steps, max_steps)``.
        """
        lib, serial = self._require_handle()
        min_steps = ctypes.c_uint16()
        max_steps = ctypes.c_uint16()
        self._check_rc(
            "bps_get_delta_trigger_delay_minimum",
            lib.bps_get_delta_trigger_delay_minimum(serial, ctypes.byref(min_steps)),
        )
        self._check_rc(
            "bps_get_delta_trigger_delay_maximum",
            lib.bps_get_delta_trigger_delay_maximum(serial, ctypes.byref(max_steps)),
        )
        return int(min_steps.value), int(max_steps.value)

    @requires_connection
    def _get_pulse_frequency(self) -> float:
        """Read continuous-mode pulse frequency in Hz.

        Returns:
            Active pulse frequency in Hz.
        """
        lib, serial = self._require_handle()
        freq = ctypes.c_float()
        self._check_rc(
            "bps_get_pulse_frequency",
            lib.bps_get_pulse_frequency(serial, ctypes.byref(freq)),
        )
        return float(freq.value)

    @requires_connection
    def _set_pulse_frequency(self, frequency: float) -> None:
        """Write continuous-mode pulse frequency in Hz.

        Args:
            frequency: Pulse frequency in Hz.
        """
        lib, serial = self._require_handle()
        self._check_rc(
            "bps_set_pulse_frequency",
            lib.bps_set_pulse_frequency(serial, float(frequency)),
        )

    @requires_connection
    def _get_pulse_frequency_bounds(self) -> tuple[float, float]:
        """Query minimum and maximum continuous-mode pulse frequency in Hz.

        Returns:
            Tuple ``(min_frequency_hz, max_frequency_hz)``.
        """
        lib, serial = self._require_handle()
        min_f = ctypes.c_float()
        max_f = ctypes.c_float()
        self._check_rc(
            "bps_get_pulse_frequency_minimum",
            lib.bps_get_pulse_frequency_minimum(serial, ctypes.byref(min_f)),
        )
        self._check_rc(
            "bps_get_pulse_frequency_maximum",
            lib.bps_get_pulse_frequency_maximum(serial, ctypes.byref(max_f)),
        )
        return float(min_f.value), float(max_f.value)

    @requires_connection
    def _get_pulse_mode(self) -> int:
        """Read raw pulse mode register (``0`` single, ``1`` double).

        Returns:
            Raw pulse mode integer.
        """
        lib, serial = self._require_handle()
        mode = ctypes.c_uint16()
        self._check_rc(
            "bps_get_pulse_mode", lib.bps_get_pulse_mode(serial, ctypes.byref(mode))
        )
        return int(mode.value)

    @requires_connection
    def _set_pulse_mode(self, mode: int) -> None:
        """Write raw pulse mode register (``0`` single, ``1`` double).

        Note:
            Some pulse mode and trigger mode combinations are not practical
            (for example, single-pulse mode with :class:`BPSDoubleTrigger`).

        Args:
            mode: Raw pulse mode integer (``0`` single pulse, ``1`` double
                pulse).
        """
        lib, serial = self._require_handle()
        self._check_rc("bps_set_pulse_mode", lib.bps_set_pulse_mode(serial, mode))

    @requires_connection
    def _get_raw_trigger_mode(self) -> int:
        """Read raw trigger mode register (``0``--``4``).

        Returns:
            Raw trigger mode integer: ``0`` (free-running continuous),
            ``1`` (BPS single trigger), ``2`` (BPS double trigger),
            ``3`` (probe trigger single cable), or ``4`` (probe trigger dual
            cable).
        """
        lib, serial = self._require_handle()
        mode = ctypes.c_uint16()
        self._check_rc(
            "bps_get_trigger_mode",
            lib.bps_get_trigger_mode(serial, ctypes.byref(mode)),
        )
        return int(mode.value)

    @requires_connection
    def _set_raw_trigger_mode(self, mode: int) -> None:
        """Write raw trigger mode register, re-arming if HV is switched on.

        Args:
            mode: Raw trigger mode integer: ``0`` (free-running continuous),
                ``1`` (BPS single trigger), ``2`` (BPS double trigger),
                ``3`` (probe trigger single cable), or ``4`` (probe trigger dual
                cable).
        """
        lib, serial = self._require_handle()
        self._check_rc("bps_set_trigger_mode", lib.bps_set_trigger_mode(serial, mode))

        # Re-arming is required when switching from BPS SYNC trigger modes to
        # Continuous so the yellow "sync" status LED turns off cleanly.
        if self._hv_enabled:
            self.disarm()
            if self._rearm_settle_delay > 0:
                time.sleep(self._rearm_settle_delay)
            self._arm_hv()


class BPS204PulseGenerator(
    MultiplePulsesMixin, TriggerDelayMixin, TriggerModeMixin, PulseGenerator
):
    """Integrated :class:`PulseGenerator` sub-driver for :class:`LangerBPS204`.

    Pulse width is fixed at 10 ns by the ICI-DP micro-probe (read-only).
    Pulse count (``1`` or ``2``), inter-pulse distance, main trigger delay,
    and trigger mode are runtime-configurable and validated against hardware
    limits queried on :meth:`LangerBPS204.connect`.

    ``trigger_delay`` only applies to triggers at the BPS 204 ``sync`` input
    (:class:`~faultsmith.drivers.signal_generation.EdgeTrigger`,
    :class:`BPSDoubleTrigger`). The hardware ignores it in
    :class:`~faultsmith.drivers.signal_generation.Continuous` and the probe
    trigger modes; setting it there logs a warning.

    Supported Trigger Modes
    -----------------------
    * :class:`~faultsmith.drivers.signal_generation.Continuous`: Free-running
      periodic pulsing without an external trigger (requires ``frequency``).
    * :class:`~faultsmith.drivers.signal_generation.EdgeTrigger` /
      :class:`~faultsmith.drivers.signal_generation.RisingEdgeTrigger`:
      Rising-edge trigger on the BPS SYNC line. A single rising edge triggers
      one or two EM pulses, with the first pulse offset by ``trigger_delay``
      and the second offset by ``pulse_distance``.
    * :class:`BPSDoubleTrigger`: Double-pulse external trigger on the BPS SYNC
      line. Two rising edges are required (one per pulse), each offset by
      ``trigger_delay``; ``pulse_distance`` is ignored.
    * :class:`ProbeTriggerSingle`: Direct probe triggering via ``SYNC 1`` on
      the ICI-DP probe. Bypasses the BPS 204 pulse generator (``pulse_width``,
      ``pulse_distance``, ``trigger_delay``, and ``frequency`` are ignored);
      pulses fire at a fixed delay (approx. 35 ns) after the rising edge.
    * :class:`ProbeTriggerDual`: Direct dual-cable probe triggering via
      ``SYNC 1`` (first pulse) and ``SYNC 2`` (second pulse) on the ICI-DP
      probe. Bypasses the BPS 204 pulse generator.
    """

    #: Owning :class:`LangerBPS204` device controller.
    _bps: LangerBPS204

    #: Structured logger chained beneath the owning :class:`LangerBPS204`.
    _logger: SourceLogger

    #: Cached minimum main trigger delay in hardware steps.
    _main_min_steps: int | None

    #: Cached maximum main trigger delay in hardware steps.
    _main_max_steps: int | None

    #: Cached minimum delta trigger delay in hardware steps.
    _delta_min_steps: int | None

    #: Cached maximum delta trigger delay in hardware steps.
    _delta_max_steps: int | None

    #: Cached frozen pulse generator capabilities queried on connect.
    _capabilities: PulseGeneratorCapabilities | None

    def __init__(self, bps204: LangerBPS204) -> None:
        """Initialize the pulse generator sub-driver for ``bps204``.

        Args:
            bps204: Owning :class:`LangerBPS204` device instance.
        """
        self._logger = get_logger(self)
        self._bps = bps204
        self._clear_cached_limits()

    def _clear_cached_limits(self) -> None:
        """Initialize or clear cached hardware limits."""
        self._main_min_steps = None
        self._main_max_steps = None
        self._delta_min_steps = None
        self._delta_max_steps = None
        self._capabilities = None

    def _refresh_limits(self) -> None:
        """Query hardware delay and frequency limits and build capabilities."""
        main_min, main_max = self._bps._get_main_trigger_delay_step_bounds()
        delta_min, delta_max = self._bps._get_delta_trigger_delay_step_bounds()
        min_freq, max_freq = self._bps._get_pulse_frequency_bounds()

        self._main_min_steps = main_min
        self._main_max_steps = main_max
        self._delta_min_steps = delta_min
        self._delta_max_steps = delta_max
        self._capabilities = PulseGeneratorCapabilities(
            min_pulse_width=LangerBPS204.FIXED_PULSE_WIDTH_NS,
            max_pulse_width=LangerBPS204.FIXED_PULSE_WIDTH_NS,
            pulse_width_resolution=0.0,
            supports_individual_pulse_widths=False,
            max_num_pulses=2,
            min_pulse_distance=_delta_delay_steps_to_ns(delta_min),
            max_pulse_distance=_delta_delay_steps_to_ns(delta_max),
            pulse_distance_resolution=LangerBPS204.DELAY_STEP_NS,
            supports_individual_pulse_distances=False,
            min_trigger_delay=_main_delay_steps_to_ns(main_min),
            max_trigger_delay=_main_delay_steps_to_ns(main_max),
            trigger_delay_resolution=LangerBPS204.DELAY_STEP_NS,
            supported_trigger_modes=(
                TriggerModeSpec(
                    Continuous,
                    constraints={"frequency": lambda f: min_freq <= f <= max_freq},
                ),
                TriggerModeSpec(
                    EdgeTrigger,
                    constraints={
                        "slope": "rising",
                        "source": None,
                        "coupling": "DC",
                        "holdoff": None,
                        "level": None,
                    },
                ),
                TriggerModeSpec(
                    RisingEdgeTrigger,
                    constraints={
                        "source": None,
                        "coupling": "DC",
                        "holdoff": None,
                        "level": None,
                    },
                ),
                BPSDoubleTrigger,
                ProbeTriggerSingle,
                ProbeTriggerDual,
            ),
        )

    def _require_connected(self) -> None:
        """Raise :class:`NotConnectedError` if the owning BPS 204 is disconnected."""
        if not self._bps.is_connected:
            raise NotConnectedError(self._bps)

    @override
    def arm(self) -> None:
        """Arm the owning :class:`LangerBPS204` high voltage and pulse output."""
        self._require_connected()
        self._logger.warning(
            fmt.Safety(
                "Langer BPS 204 couples HV and trigger: arming the pulse "
                "generator also enables high-voltage output"
            )
        )
        self._bps._arm_hv()

    @override
    def disarm(self) -> None:
        """Disarm the owning :class:`LangerBPS204` high voltage and pulse output."""
        self._bps.disarm()

    @property
    @override
    def is_armed(self) -> bool:
        """Whether the owning :class:`LangerBPS204` is currently armed."""
        return self._bps.is_armed

    @property
    @override
    def capabilities(self) -> PulseGeneratorCapabilities:
        """Hardware capabilities of the BPS 204 pulse generator (read-only).

        Raises:
            ~faultsmith.core.errors.NotConnectedError: If the owning
                :class:`LangerBPS204` is not connected.
        """
        self._require_connected()
        if self._capabilities is None:
            self._refresh_limits()
        assert self._capabilities is not None
        return self._capabilities

    @property
    @override
    def pulse_width(self) -> float:
        """Fixed 10 ns output pulse width of ICI-DP probes (read-only).

        Raises:
            ~faultsmith.core.errors.NotConnectedError: If the owning
                :class:`LangerBPS204` is not connected.
        """
        self._require_connected()
        return LangerBPS204.FIXED_PULSE_WIDTH_NS

    @override
    def _get_trigger_delay(self) -> float:
        steps = self._bps._get_raw_trigger_delay(0)
        return _main_delay_steps_to_ns(steps)

    @override
    def _set_trigger_delay(self, value: float) -> None:
        if self._main_min_steps is None or self._main_max_steps is None:
            self._refresh_limits()
        assert self._main_min_steps is not None and self._main_max_steps is not None
        if self._bps._get_raw_trigger_mode() in _TRIGGER_MODES_WITHOUT_DELAY:
            self._logger.warning(
                "trigger_delay has no effect in the active trigger mode; it only "
                "applies to triggers at the BPS 204 sync input"
            )
        steps = _main_delay_ns_to_steps(
            value,
            min_steps=self._main_min_steps,
            max_steps=self._main_max_steps,
        )
        approx_ns = _main_delay_steps_to_ns(steps)
        # TODO: evaluate if this is the wanted behavior (auto adjustment / rounding)
        if not math.isclose(approx_ns, value, abs_tol=1e-6):
            self._logger.warning(
                "Adjusting trigger delay from %.2f ns to %d steps (approx. %.2f ns)",
                value,
                steps,
                approx_ns,
            )
        self._bps._set_raw_trigger_delay(0, steps)

    @override
    def _get_num_pulses(self) -> int:
        mode = self._bps._get_pulse_mode()
        if mode == 0:
            return 1
        if mode == 1:
            return 2
        raise DeviceError(self._bps, f"BPS 204 reported unknown pulse mode {mode!r}.")

    @override
    def _set_num_pulses(self, value: int) -> None:
        self._bps._set_pulse_mode(0 if value == 1 else 1)

    @override
    def _get_pulse_distance(self) -> float:
        steps = self._bps._get_raw_trigger_delay(1)
        return _delta_delay_steps_to_ns(steps)

    @override
    def _set_pulse_distance(self, value: float | tuple[float, ...]) -> None:
        distance = float(value[0]) if isinstance(value, tuple) else float(value)
        if self._delta_min_steps is None or self._delta_max_steps is None:
            self._refresh_limits()
        assert self._delta_min_steps is not None and self._delta_max_steps is not None
        steps = _delta_delay_ns_to_steps(
            distance,
            min_steps=self._delta_min_steps,
            max_steps=self._delta_max_steps,
        )
        approx_ns = _delta_delay_steps_to_ns(steps)
        # TODO: evaluate if this is the wanted behavior (auto adjustment / rounding)
        if not math.isclose(approx_ns, distance, abs_tol=1e-6):
            self._logger.warning(
                "Adjusting pulse distance from %.2f ns to %d steps (approx. %.2f ns)",
                distance,
                steps,
                approx_ns,
            )
        self._bps._set_raw_trigger_delay(1, steps)

    @override
    def _get_trigger_mode(self) -> TriggerMode:
        raw_mode = self._bps._get_raw_trigger_mode()
        if raw_mode == 0:
            return Continuous(frequency=self._bps._get_pulse_frequency())
        if raw_mode == 1:
            return EdgeTrigger(slope="rising")
        if raw_mode == 2:
            return BPSDoubleTrigger()
        if raw_mode == 3:
            return ProbeTriggerSingle()
        if raw_mode == 4:
            return ProbeTriggerDual()
        raise DeviceError(
            self._bps, f"BPS 204 reported unknown trigger mode {raw_mode!r}."
        )

    @override
    def _set_trigger_mode(self, value: TriggerMode) -> None:
        if isinstance(value, Continuous):
            self._bps._set_pulse_frequency(value.frequency)
            self._bps._set_raw_trigger_mode(0)
        elif isinstance(value, EdgeTrigger):
            self._bps._set_raw_trigger_mode(1)
        elif isinstance(value, BPSDoubleTrigger):
            if self.num_pulses == 1:
                self._logger.warning(
                    "BPS 204 is in single-pulse mode; BPSDoubleTrigger behaves like "
                    "rising-edge trigger until num_pulses is set to 2"
                )
            self._logger.warning(
                "BPSDoubleTrigger expects two rising edges on BPS SYNC; "
                "pulse_distance is ignored in this mode"
            )
            self._bps._set_raw_trigger_mode(2)
        elif isinstance(value, ProbeTriggerSingle):
            self._logger.warning(
                "ProbeTriggerSingle triggers pulses directly on the probe; "
                "the BPS 204 internal pulse generator is bypassed"
            )
            self._bps._set_raw_trigger_mode(3)
        elif isinstance(value, ProbeTriggerDual):
            self._logger.warning(
                "ProbeTriggerDual triggers pulses directly on the probe; "
                "the BPS 204 internal pulse generator is bypassed"
            )
            self._bps._set_raw_trigger_mode(4)
        else:
            raise ValueError(f"Unsupported trigger mode {value!r}.")


__all__ = [
    "BPS204DeviceInfo",
    "BPS204ProbeInfo",
    "BPS204PulseGenerator",
    "BPS204State",
    "BPSDoubleTrigger",
    "LangerBPS204",
    "ProbeTriggerDual",
    "ProbeTriggerSingle",
]
