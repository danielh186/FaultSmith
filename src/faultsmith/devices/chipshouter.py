# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""ChipSHOUTER (CW520) EM fault injection device controller.

This module provides :class:`ChipShouter`, the FaultSmith device controller for
the NewAE ChipSHOUTER (CW520) Electromagnetic Fault Injection (EMFI) platform.

The internal pulse generator and pattern trigger are intentionally disabled due
to their limited timing capabilities; drive the external SMB hardware trigger
input with a dedicated pulse generator instead.

Key Capabilities
----------------
* **Fixed Positive Pulse Polarity**: The internal HV capacitor bank generates a
  positive discharge (+150 V to +500 V). Changing the effective induced field
  polarity requires swapping between CW and CCW physical coil tips.
* **Single Pulse Injection**: No native double-pulse mode.
* **External Hardware Trigger**: Configured by default for active-high,
  high-impedance (~1.8 kOhm) SMB triggering.

Performance Stats
-----------------
* **Voltage**: 150--500 V (1 V step resolution).
* **Charge Rate**: 30--40 V/ms.
* **Probes**: 1 mm, 4 mm (CW / CCW).
* **Hardware Input Trigger Delay**: ~75 ns.

Installation
------------
The third-party ``chipshouter`` SDK is an optional dependency. Install it with:

.. code-block:: bash

    pip install 'faultsmith[chipshouter]'

Automatic Recovery
------------------
:class:`ChipShouter` inherits :class:`~faultsmith.devices.abstract.Recoverable`
to recover transparently from transient hardware faults and firmware freezes
(up to :attr:`~faultsmith.devices.abstract.Recoverable.max_recovery_attempts`
cycles, default ``3``).

Recovery Sequence
^^^^^^^^^^^^^^^^^
When a ``@recoverable`` operation raises a recoverable error
(``OSError``—including ``TimeoutError``—or
:class:`~faultsmith.core.errors.DeviceError` originating from this device;
custom exceptions from the third-party ``chipshouter`` SDK are translated into
:class:`~faultsmith.core.errors.SDKError`—a :class:`~faultsmith.core.errors.DeviceError`
subclass—at the SDK boundary):

1. **Thermal cooldown (best-effort)**: If the device is reachable and
   overheated (above :attr:`ChipShouter.DEFAULT_TEMPERATURE_THRESHOLD`,
   65 °C), waits up to 5 minutes for it to cool down.
2. **Stale handle cleanup (best-effort)**: Attempts to disarm and close the
   open serial client; if the device is hung, logs a safety warning and drops
   the stale handle so it does not block reconnection.
3. **Soft reconnect**: Calls :meth:`ChipShouter.connect`, which re-queries the
   live ``/dev/tty*`` node of :attr:`ChipShouter.usb_port` and issues a
   hardware :meth:`~ChipShouter.reset`.
4. **Power-cycle escalation**: If the soft reconnect fails with a recoverable
   error (for example, a completely frozen firmware), escalates to
   ``self.power.power_cycle()``, waits for the USB CDC ``/dev/tty*`` node to
   re-enumerate, and calls :meth:`ChipShouter.connect` again.
   If the power switch is unavailable
   (:class:`~faultsmith.drivers.power.power_switch.PowerControlError`, e.g., a
   USB hub without per-port power switching), logs a warning and re-raises the
   reconnect error.
5. **State restoration & retry**: Re-applies the configuration snapshot taken
   once when the fault occurred, before the first recovery attempt (voltage,
   trigger settings, mute, armed state), and retries the original operation.
   Every attempt restores this same snapshot, so a failed attempt that already
   disarmed or reset the device cannot replace the pre-fault configuration
   with the defaults. Re-arming uses the ``tolerance`` last passed to
   :meth:`ChipShouter.arm`.

Covered vs. Non-Recoverable Operations
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
* **Recoverable (auto-retried)**: Hardware-backed getters and setters
  (:attr:`~ChipShouter.voltage`, :attr:`~ChipShouter.is_armed`,
  :attr:`~ChipShouter.measured_voltage`, :attr:`~ChipShouter.hwtrig_mode`,
  :attr:`~ChipShouter.hwtrig_term`, :attr:`~ChipShouter.mute`,
  :attr:`~ChipShouter.has_faults`, :attr:`~ChipShouter.temperatures`),
  :meth:`~ChipShouter.arm`, and :meth:`~ChipShouter.disarm`. Recovering
  :meth:`~ChipShouter.disarm` is always safe: it records the disarmed target
  state before writing to the hardware, so recovery can only end disarmed,
  and a transient serial error no longer leaves the device armed at high
  voltage.
* **Not recoverable (never auto-retried)**: Explicit lifecycle operations—
  :meth:`~ChipShouter.connect`, :meth:`~ChipShouter.disconnect`,
  :meth:`~ChipShouter.reset`, :meth:`~ChipShouter.clear_faults`,
  :meth:`~ChipShouter.wait_for_safe`, and direct :attr:`~ChipShouter.power`
  calls. Before :attr:`~ChipShouter.power` cuts power, the device is disarmed
  and disconnected without recovery, so a hung device never delays power-off.

When Errors Escape Recovery
^^^^^^^^^^^^^^^^^^^^^^^^^^^
Errors propagate directly to the caller in four cases:

* **Non-recoverable exception types**: Validation errors (``ValueError``),
  precondition errors (:class:`~faultsmith.core.errors.NotConnectedError`),
  missing dependencies (``ImportError``), and programming bugs are never
  retried.
* **Errors from another device**: Exceptions tagged with a different
  :class:`~faultsmith.devices.abstract.Device` instance bypass recovery.
* **Non-recoverable failure during recovery**: If recovery itself raises a
  non-recoverable error (for example
  :class:`~faultsmith.drivers.misc.usb_utils.USBDeviceNotFoundError` when the
  USB device does not re-enumerate after a power cycle), recovery aborts
  immediately with the original fault chained as ``__context__`` and an
  explanatory traceback note.
* **Retry exhaustion**: If all ``max_recovery_attempts`` cycles fail (including
  when power-cycling is unavailable on a frozen device), the last recoverable
  error is re-raised with a ``gave up after N recovery attempts`` traceback
  note.
"""

from __future__ import annotations

__doc_title__ = "ChipSHOUTER"

import importlib
import math
import time
from collections.abc import Callable
from typing import Any, ClassVar, Protocol, cast, override

from faultsmith.core import DeviceError, SDKError, requires_connection, tag_errors
from faultsmith.devices.abstract import (
    Device,
    Recoverable,
    Resettable,
    recoverable,
)
from faultsmith.drivers.fault_injectors import (
    EMFIInjector,
    EMFIInjectorCapabilities,
    PulsePolarity,
)
from faultsmith.drivers.misc.usb_utils import USBPort, resolve_tty_path
from faultsmith.drivers.power import (
    GuardedPowerSwitch,
    PowerControlError,
    PowerSwitch,
    USBPower,
)
from faultsmith.log import fmt


class _ChipSHOUTERVoltage(Protocol):
    """Protocol matching ``chipshouter.ChipSHOUTER.voltage`` readback."""

    set: int
    measured: float


class _ChipSHOUTERClient(Protocol):
    """Protocol for the third-party ``chipshouter.ChipSHOUTER`` client."""

    id: str
    state: str
    armed: bool
    pulse: bool
    reset: bool
    hwtrig_mode: bool
    hwtrig_term: bool
    mute: bool
    absent_temp: int
    emode: bool
    arm_timeout: int
    pat_enable: bool
    faults_current: Any
    faults_latched: Any
    temperature_diode: float
    temperature_mosfet: float
    temperature_xformer: float
    trigger_safe: bool

    @property
    def voltage(self) -> _ChipSHOUTERVoltage:
        """Current voltage setpoint and measured capacitor voltage."""
        ...

    @voltage.setter
    def voltage(self, value: int) -> None: ...

    def status(self) -> bool:
        """Return whether the SDK considers the serial connection open."""

    def disconnect(self) -> None:
        """Close the serial connection to the ChipSHOUTER."""


class _SDKErrorProxy:
    """Proxy translating third-party ``chipshouter`` SDK errors into ``SDKError``.

    Any exception raised by attribute access, mutation, or method calls on the
    wrapped SDK object is wrapped in :class:`SDKError` so
    :class:`~faultsmith.devices.abstract.Recoverable` catches custom SDK
    exceptions (such as ``Timeout_Exception`` or ``Reset_Exception``).
    """

    __slots__ = ("_owner", "_target")

    def __init__(self, owner: Device, target: Any) -> None:
        """Initialize the SDK error-translating proxy.

        Args:
            owner: Device instance attributed to any raised :class:`SDKError`.
            target: Underlying third-party SDK object to wrap.
        """
        object.__setattr__(self, "_owner", owner)
        object.__setattr__(self, "_target", target)

    @staticmethod
    def call[T](
        owner: Device,
        action: str,
        fn: Callable[..., T],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Invoke ``fn(*args, **kwargs)``, translating unexpected SDK errors.

        Args:
            owner: Device instance attributed to any raised :class:`SDKError`.
            action: Short description of the SDK operation for error messages.
            fn: Callable to execute.
            *args: Positional arguments forwarded to ``fn``.
            **kwargs: Keyword arguments forwarded to ``fn``.

        Returns:
            The return value of ``fn(*args, **kwargs)``.

        Raises:
            SDKError: If ``fn`` raises a third-party SDK exception (any
                ``Exception`` other than ``OSError``, :class:`DeviceError`,
                ``AttributeError``, ``TypeError``, ``ValueError``, or
                ``ImportError``).
        """
        try:
            return fn(*args, **kwargs)
        except (
            OSError,
            DeviceError,
            AttributeError,
            TypeError,
            ValueError,
            ImportError,
        ):
            raise
        except Exception as err:
            raise SDKError(owner, f"ChipSHOUTER SDK error in {action}: {err}") from err

    def __getattr__(self, name: str) -> Any:
        """Read an attribute from the wrapped SDK object, translating errors.

        Callables are returned wrapped so invocations also translate SDK
        errors; the ``voltage`` sub-object is returned wrapped in a nested
        :class:`_SDKErrorProxy`.

        Args:
            name: Attribute name to read from the wrapped SDK object.

        Returns:
            The attribute value, a wrapped callable, or a nested proxy.
        """
        owner: Device = object.__getattribute__(self, "_owner")
        target: Any = object.__getattribute__(self, "_target")
        attr = self.call(owner, f"reading '{name}'", getattr, target, name)
        if callable(attr):
            return lambda *args, **kwargs: self.call(
                owner, f"{name}()", attr, *args, **kwargs
            )
        if name == "voltage":
            return _SDKErrorProxy(owner, attr)
        return attr

    def __setattr__(self, name: str, value: Any) -> None:
        """Write an attribute on the wrapped SDK object, translating errors.

        Args:
            name: Attribute name to set on the wrapped SDK object.
            value: Value to assign.
        """
        owner: Device = object.__getattribute__(self, "_owner")
        target: Any = object.__getattribute__(self, "_target")
        self.call(owner, f"setting '{name}'", setattr, target, name, value)


def _load_chipshouter_class() -> Callable[[str], _ChipSHOUTERClient]:
    """Import and return the third-party ``chipshouter.ChipSHOUTER`` class.

    Returns:
        The ``ChipSHOUTER`` constructor from the optional ``chipshouter``
        package.

    Raises:
        ImportError: If the optional ``chipshouter`` dependency is not
            installed.
    """
    try:
        module = importlib.import_module("chipshouter")
    except ImportError as err:
        raise ImportError(
            "The 'chipshouter' package is required to use ChipShouter. "
            "Install it with: pip install 'faultsmith[chipshouter]'"
        ) from err
    return module.ChipSHOUTER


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


class ChipShouter(Device, Resettable, Recoverable, EMFIInjector):
    """Device controller for the ChipSHOUTER (CW520) EMFI platform.

    Composes USB/external power control via :attr:`power` (wrapped in
    :class:`~faultsmith.drivers.power.power_switch.GuardedPowerSwitch` so
    cutting power always disarms and disconnects first) and supports
    transparent recovery from transient hardware faults via
    :class:`~faultsmith.devices.abstract.device_mixins.Recoverable`.
    """

    #: Default USB serial-by-id hint used for zero-argument auto-discovery.
    DEFAULT_SERIAL_HINT: ClassVar[str] = "NewAE_ChipSHOUTER_Serial"

    #: Minimum specified output voltage in volts.
    MIN_VOLTAGE: ClassVar[int] = 150

    #: Maximum specified output voltage in volts.
    MAX_VOLTAGE: ClassVar[int] = 500

    #: Output voltage step resolution in volts.
    VOLTAGE_STEP: ClassVar[float] = 1.0

    #: Default voltage setpoint applied on :meth:`reset`.
    DEFAULT_VOLTAGE: ClassVar[int] = 160

    #: Default internal temperature threshold in degrees Celsius.
    DEFAULT_TEMPERATURE_THRESHOLD: ClassVar[float] = 65.0

    #: Default allowed deviation in volts of the measured HV capacitor voltage
    #: from the setpoint before :meth:`arm` considers the voltage stable.
    DEFAULT_ARM_TOLERANCE: ClassVar[float] = 10.0

    #: Hardware capabilities reported via :attr:`capabilities`.
    CAPABILITIES: ClassVar[EMFIInjectorCapabilities] = EMFIInjectorCapabilities(
        min_voltage=float(MIN_VOLTAGE),
        max_voltage=float(MAX_VOLTAGE),
        supported_polarities=(PulsePolarity.POSITIVE,),
        voltage_step=VOLTAGE_STEP,
    )

    #: Delay in seconds after issuing a hardware reset.
    _reset_delay: float = 0.5

    #: Power-off dwell time in seconds when escalating recovery to power-cycle.
    _power_cycle_delay: float = 1.0

    #: Maximum time in seconds to wait for USB TTY re-enumeration after power-cycle.
    _reenum_timeout: float = 10.0

    #: Maximum cooldown wait time in seconds during recovery.
    _cooldown_timeout: float = 300.0

    #: Polling interval in seconds while waiting for cooldown during recovery.
    _cooldown_poll: float = 5.0

    #: Physical USB port backing this device.
    _usb_port: USBPort

    #: Currently open TTY device path, or ``None`` when disconnected.
    _active_tty: str | None

    #: Private handle to the third-party ``chipshouter.ChipSHOUTER`` client.
    _client: _ChipSHOUTERClient | None

    #: Tracked desired hardware configuration.
    _state: dict[str, Any]

    #: Snapshot of :attr:`_state` taken by :meth:`_begin_recovery` and restored
    #: by every :meth:`_recover` attempt of the same recovery sequence.
    _recovery_target: dict[str, Any] | None

    #: Voltage tolerance last passed to :meth:`arm`, reused when recovery
    #: re-arms the device.
    _arm_tolerance: float

    def __init__(
        self,
        usb_port: USBPort | str | None = None,
        *,
        serial: str | None = None,
        power: PowerSwitch | None = None,
        label: str | None = None,
    ) -> None:
        """Initialize a :class:`ChipShouter` controller without opening the port.

        The controller is always backed by a :class:`USBPort`, whose TTY node
        is queried live on every :meth:`connect` so connections remain valid
        across USB power cycles. Pass ``usb_port`` directly, or omit it to
        auto-discover via ``serial`` (defaults to :attr:`DEFAULT_SERIAL_HINT`).

        Args:
            usb_port: Physical USB port or topology string (e.g. ``"3-1.4"``).
                Omit to auto-discover via ``serial``. Defaults to ``None``.
            serial: USB serial ID hint for auto-discovery when ``usb_port`` is
                omitted. Defaults to ``None``.
            power: Optional custom :class:`PowerSwitch`. Defaults to
                :class:`USBPower` on the resolved :class:`USBPort`. The switch
                is always wrapped in :class:`GuardedPowerSwitch` to disarm and
                disconnect before cutting power. Defaults to ``None``.
            label: Optional custom log source label. Defaults to ``None``.

        Raises:
            ValueError: If both ``usb_port`` and ``serial`` are provided.
        """
        if usb_port is not None and serial is not None:
            raise ValueError("'serial' can only be used when 'usb_port' is omitted.")

        if usb_port is not None:
            resolved_port = (
                usb_port if isinstance(usb_port, USBPort) else USBPort(usb_port)
            )
        else:
            target_hint = serial if serial is not None else self.DEFAULT_SERIAL_HINT
            discovered_tty = resolve_tty_path(target_hint)
            resolved_port = USBPort.from_devnode(discovered_tty)

        super().__init__(id=resolved_port.name, label=label)

        self._usb_port = resolved_port
        self._active_tty = None
        self._client = None
        self._state = self._default_state()
        self._recovery_target = None
        self._arm_tolerance = self.DEFAULT_ARM_TOLERANCE

        base_power: PowerSwitch = (
            power if power is not None else USBPower(resolved_port)
        )
        self.power = GuardedPowerSwitch(
            base_power, before_off=self._prepare_for_power_off
        )

    @classmethod
    def _default_state(cls) -> dict[str, Any]:
        """Return a fresh copy of the default hardware configuration."""
        return {
            "voltage": cls.DEFAULT_VOLTAGE,
            "absent_temp": 60,  # Allow skipping temp checks for max 60 s
            "emode": False,  # Set Pin 12 to "arm"
            "hwtrig_mode": True,  # Active-high SMB hardware trigger
            "hwtrig_term": False,  # High-impedance (~1.8 kOhm) trigger input
            "mute": True,  # Mute buzzer
            "arm_timeout": 3,  # Disarm after 3 minutes of inactivity
            "pat_enable": False,  # Disable internal pattern trigger
            "armed": False,
        }

    def _prepare_for_power_off(self) -> None:
        """Attempt to disarm and disconnect cleanly before cutting power.

        Best-effort: if the ChipSHOUTER is unresponsive and ``disarm()`` or
        ``disconnect()`` raises, logs a warning, clears the stale client
        handle, and lets power-off proceed so a hung device can still be
        power-cycled. Recovery is suspended here, since it is only "best-effort".
        """
        if self._client is None:
            return
        try:
            with self._suspend_recovery():
                self.disconnect()
        except Exception as err:
            self._client = None
            self._active_tty = None
            self._logger.warning(
                fmt.Safety(
                    f"Clean disarm/disconnect failed before power-off ({err}); "
                    "proceeding with power-off"
                )
            )

    def _require_client(self) -> _ChipSHOUTERClient:
        """Return the active SDK client, assuming connection was verified."""
        if self._client is None:
            raise DeviceError(self, "ChipSHOUTER client handle is not initialized.")
        return self._client

    @property
    def usb_port(self) -> USBPort:
        """Physical USB port backing this device (read-only)."""
        return self._usb_port

    @property
    def tty(self) -> str | None:
        """Active ``/dev/tty*`` path while connected, or ``None`` (read-only)."""
        return self._active_tty

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #
    @tag_errors
    @override
    def connect(self) -> None:
        """Connect to the ChipSHOUTER and issue a hardware :meth:`reset`.

        The ``/dev/tty*`` node of :attr:`usb_port` is re-queried on every call
        so connections remain valid across USB power cycles.

        Raises:
            ImportError: If the optional ``chipshouter`` package is not
                installed.
            ~faultsmith.core.errors.DeviceError: If the ChipSHOUTER fails to
                connect.
        """
        if self._client is not None:
            self.disconnect()

        tty_path = self._usb_port.tty()

        client_cls = _load_chipshouter_class()
        # Guard SDK construction so frozen-firmware errors become recoverable SDKError.
        raw_client = _SDKErrorProxy.call(
            self, f"ChipSHOUTER({tty_path})", client_cls, tty_path
        )
        # Wrap the client so future SDK reads/writes/calls also raise SDKError.
        client = cast("_ChipSHOUTERClient", _SDKErrorProxy(self, raw_client))

        self._client = client
        self._active_tty = tty_path
        device_id = getattr(client, "id", "")
        if device_id:
            self.id = str(device_id)

        self.reset()
        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        """Disarm and disconnect cleanly from the ChipSHOUTER.

        Calling :meth:`disconnect` when already disconnected is safe and
        idempotent.
        """
        if self._client is None:
            return
        try:
            if self.is_connected:
                self.disarm()
        finally:
            # Recovery inside disarm() may have replaced the client handle.
            client = self._client
            try:
                if client is not None:
                    client.disconnect()
            finally:
                self._client = None
                self._active_tty = None
                self._logger.info(fmt.State("connected", "disconnected"))

    @property
    @override
    def is_connected(self) -> bool:
        """Whether the ChipSHOUTER currently has an active connection."""
        return self._client is not None and bool(self._client.status())

    @requires_connection
    @override
    def reset(self) -> None:
        """Perform a hardware reset and restore default configuration.

        Default state:
            * Voltage: 160 V
            * Absent temp: 60 s
            * emode (Pin 12 functionality): ``False`` (arm)
            * Hardware trigger mode: ``True`` (active-high)
            * Hardware trigger termination: ``False`` (high impedance,
              ~1.8 kOhm)
            * Mute: ``True`` (buzzer disabled)
            * Arm timeout: 3 min
            * Pattern trigger: ``False`` (disabled)
            * Armed: ``False``
        """
        client = self._require_client()
        self._logger.info(
            "Issuing hardware reset to ChipSHOUTER and restoring default config."
        )
        client.reset = True
        time.sleep(self._reset_delay)
        with self._suspend_recovery():
            self._apply_state(self._default_state())

    # ---------------------------------------------------------------------------- #
    #                           EMFIInjector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @property
    @override
    def capabilities(self) -> EMFIInjectorCapabilities:
        """Hardware capabilities and limits of the ChipSHOUTER (read-only)."""
        return self.CAPABILITIES

    @property
    @override
    def pulse_polarity(self) -> PulsePolarity:
        """Output pulse polarity of the ChipSHOUTER (read-only).

        The ChipSHOUTER always discharges a positive HV pulse; effective
        magnetic field polarity is inverted by swapping CW/CCW coil tips.
        """
        return PulsePolarity.POSITIVE

    @recoverable
    @requires_connection
    @override
    def _get_voltage(self) -> float:
        return float(self._require_client().voltage.set)

    @recoverable
    @requires_connection
    @override
    def _set_voltage(self, value: float) -> None:
        target = int(round(value))
        client = self._require_client()
        client.voltage = target
        actual = int(client.voltage.set)
        if actual != target:
            raise DeviceError(
                self,
                f"Failed to set voltage to {target} V (read back {actual} V).",
            )
        self._state["voltage"] = target

    @recoverable
    @requires_connection
    @override
    def arm(
        self,
        timeout: float = 10.0,
        *,
        tolerance: float = DEFAULT_ARM_TOLERANCE,
    ) -> None:
        """Prepare the ChipSHOUTER to fire a pulse on trigger.

        To work around a known firmware issue
        (``newaetech/ChipSHOUTER#5``), the device is always armed at
        :attr:`MIN_VOLTAGE` first and then ramped to the configured voltage
        setpoint once armed. Unless ``tolerance`` is ``math.inf``, :meth:`arm`
        then waits until the measured HV capacitor voltage stays within
        ``tolerance`` of the setpoint. Calling :meth:`arm` when already armed
        is idempotent (re-arming in firmware causes ``fault_trigger_glitch``).

        ``tolerance`` is remembered, so automatic recovery re-arms with the
        same tolerance.

        Args:
            timeout: Maximum time in seconds to wait for arming, and again
                for voltage stabilization. Defaults to ``10.0``.
            tolerance: Allowed deviation in volts of the measured voltage
                from the setpoint. ``math.inf`` skips the stabilization wait.
                Defaults to :attr:`DEFAULT_ARM_TOLERANCE` (10 V).

        Raises:
            TypeError: If ``tolerance`` is a ``bool`` or not a real number.
            ValueError: If ``timeout`` is not finite and positive, or if
                ``tolerance`` is NaN or negative.
            ~faultsmith.core.errors.DeviceError: If the ChipSHOUTER has active
                faults.
            TimeoutError: If the device does not arm or stabilize within
                ``timeout``.
        """
        validated_timeout = _validate_positive_finite("timeout", timeout)
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
            raise TypeError(
                f"tolerance must be a real number, got {type(tolerance).__name__}."
            )
        if math.isnan(tolerance) or tolerance < 0:
            raise ValueError(
                f"tolerance must be a non-negative number or inf, got {tolerance!r}."
            )
        client = self._require_client()
        self._arm_tolerance = float(tolerance)
        voltage_setpoint = self._state["voltage"]

        if self.has_faults:
            raise DeviceError(
                self,
                "Arming failed due to active ChipSHOUTER faults "
                f"(state={client.state!r}, "
                f"faults_current={client.faults_current!r}, "
                f"faults_latched={client.faults_latched!r}).",
            )

        if self.is_armed:
            self._state["armed"] = True
            return

        client.voltage = self.MIN_VOLTAGE
        client.armed = True
        self._wait_armed(timeout=validated_timeout)
        self._logger.info(
            fmt.Safety(f"ChipSHOUTER armed (ramping to {voltage_setpoint} V)")
        )

        self.voltage = voltage_setpoint
        if not math.isinf(tolerance):
            self._wait_voltage_stabilized(
                timeout=validated_timeout,
                tolerance=float(tolerance),
                target_voltage=voltage_setpoint,
            )
        self._state["armed"] = True

    @recoverable
    @requires_connection
    @override
    def disarm(self) -> None:
        """Disable the firing mechanism and place the ChipSHOUTER in a safe state.

        Recoverable: the disarmed target state is recorded before the hardware
        write, so automatic recovery after a transient error always ends with
        the device disarmed.
        """
        client = self._require_client()
        self._state["armed"] = False
        client.pulse = False
        client.armed = False
        self._logger.info(fmt.Safety("ChipSHOUTER disarmed"))

    @property
    @recoverable
    @requires_connection
    @override
    def is_armed(self) -> bool:
        """Whether the ChipSHOUTER is currently armed (read-only)."""
        return bool(self._require_client().armed)

    # ---------------------------------------------------------------------------- #
    #                            Device-Specific Members                           #
    # ---------------------------------------------------------------------------- #
    @property
    @recoverable
    @requires_connection
    def measured_voltage(self) -> float:
        """Live measured HV capacitor voltage in volts (read-only)."""
        return float(self._require_client().voltage.measured)

    @property
    @recoverable
    @requires_connection
    def hwtrig_mode(self) -> bool:
        """Hardware trigger polarity on the SMB connector.

        When configured as active-low (``False``), ensure the pin is externally
        driven high during operation to prevent false triggers.

        Returns:
            ``True`` for active-high, ``False`` for active-low.

        Raises:
            ~faultsmith.core.errors.DeviceError: If setting the hardware
                trigger polarity fails readback verification.
        """
        return bool(self._require_client().hwtrig_mode)

    @hwtrig_mode.setter
    @recoverable
    @requires_connection
    def hwtrig_mode(self, value: bool) -> None:
        desired = bool(value)
        client = self._require_client()
        client.hwtrig_mode = desired
        if bool(client.hwtrig_mode) != desired:
            raise DeviceError(self, f"Failed to set hwtrig_mode to {desired!r}.")
        self._state["hwtrig_mode"] = desired

    @property
    @recoverable
    @requires_connection
    def hwtrig_term(self) -> bool:
        """Hardware trigger input termination on the SMB connector.

        ``True`` connects a 50 Ohm resistor from the trigger input to ground;
        ``False`` leaves the input high-impedance (~1.8 kOhm). NewAE recommends
        ``True`` when the hardware trigger is unused, because it reduces noise
        on the trigger input that may cause unintended glitches. Keep
        ``False`` (the default) when the trigger is driven by a source that
        cannot drive a 50 Ohm load, such as a microcontroller GPIO pin.

        Returns:
            ``True`` for 50 Ohm termination, ``False`` for high impedance
            (~1.8 kOhm).

        Raises:
            ~faultsmith.core.errors.DeviceError: If setting the hardware
                trigger termination fails readback verification.
        """
        return bool(self._require_client().hwtrig_term)

    @hwtrig_term.setter
    @recoverable
    @requires_connection
    def hwtrig_term(self, value: bool) -> None:
        desired = bool(value)
        client = self._require_client()
        client.hwtrig_term = desired
        if bool(client.hwtrig_term) != desired:
            raise DeviceError(self, f"Failed to set hwtrig_term to {desired!r}.")
        self._state["hwtrig_term"] = desired

    @property
    @recoverable
    @requires_connection
    def mute(self) -> bool:
        """Current mute state of the internal buzzer.

        Returns:
            ``True`` if muted, ``False`` otherwise.
        """
        return bool(self._require_client().mute)

    @mute.setter
    @recoverable
    @requires_connection
    def mute(self, value: bool) -> None:
        desired = bool(value)
        self._require_client().mute = desired
        self._state["mute"] = desired

    @property
    @recoverable
    @requires_connection
    def has_faults(self) -> bool:
        """Whether the ChipSHOUTER currently reports active faults (read-only)."""
        client = self._require_client()
        return bool(client.faults_current) or client.state == "fault"

    @property
    @recoverable
    @requires_connection
    def temperatures(self) -> dict[str, float]:
        """Current internal sensor temperatures in degrees Celsius (read-only).

        Reads the three on-board thermal sensors monitored by the ChipSHOUTER
        firmware and checked by :meth:`is_overheated` for thermal overload.

        Returns:
            Mapping from sensor name to temperature in degrees Celsius:

            * ``"diode"``: Internal diode temperature.
            * ``"mosfet"``: Internal MOSFET temperature.
            * ``"xformer"``: Internal transformer temperature.
        """
        client = self._require_client()
        return {
            "diode": float(client.temperature_diode),
            "mosfet": float(client.temperature_mosfet),
            "xformer": float(client.temperature_xformer),
        }

    @requires_connection
    def is_overheated(self, threshold: float = DEFAULT_TEMPERATURE_THRESHOLD) -> bool:
        """Check whether any internal temperature exceeds ``threshold``.

        Args:
            threshold: Temperature limit in degrees Celsius. Defaults to
                :attr:`DEFAULT_TEMPERATURE_THRESHOLD` (65.0 °C).

        Returns:
            ``True`` if any sensor exceeds ``threshold``, ``False`` otherwise.
        """
        return any(temp > threshold for temp in self.temperatures.values())

    @requires_connection
    def clear_faults(
        self,
        timeout: float = 20.0,
        *,
        poll_interval: float = 1.0,
    ) -> None:
        """Attempt to clear active ChipSHOUTER faults.

        Waits for internal temperatures to drop below
        :attr:`DEFAULT_TEMPERATURE_THRESHOLD` before clearing faults.

        Args:
            timeout: Maximum wait time in seconds. Defaults to ``20.0``.
            poll_interval: Delay between polling iterations in seconds.
                Defaults to ``1.0``.

        Raises:
            ValueError: If ``timeout`` or ``poll_interval`` is not finite and
                positive.
            TimeoutError: If faults cannot be cleared within ``timeout``.
        """
        validated_timeout = _validate_positive_finite("timeout", timeout)
        validated_poll = _validate_positive_finite("poll_interval", poll_interval)
        client = self._require_client()

        self._logger.info(
            "Clearing ChipSHOUTER faults (state=%r, current=%r, latched=%r)",
            client.state,
            client.faults_current,
            client.faults_latched,
        )

        deadline = time.monotonic() + validated_timeout
        while time.monotonic() < deadline:
            if self.is_overheated():
                self._logger.warning(
                    fmt.Safety(
                        f"ChipSHOUTER temperature too high ({self.temperatures}), "
                        "waiting to cool"
                    )
                )
            elif not self.has_faults:
                self._logger.info("ChipSHOUTER faults cleared.")
                return
            else:
                client.faults_current = 0
            time.sleep(validated_poll)

        if not self.is_overheated() and not self.has_faults:
            self._logger.info("ChipSHOUTER faults cleared.")
            return

        raise TimeoutError(
            f"Failed to clear ChipSHOUTER faults within {validated_timeout}s "
            f"(state={client.state!r}, "
            f"faults_current={client.faults_current!r}, "
            f"faults_latched={client.faults_latched!r})."
        )

    @requires_connection
    def wait_for_safe(
        self,
        timeout: float = 1.0,
        *,
        poll_interval: float = 0.1,
    ) -> bool:
        """Wait until the ChipSHOUTER reports trigger-safe, or ``timeout`` expires.

        Args:
            timeout: Maximum wait time in seconds. Defaults to ``1.0``.
            poll_interval: Delay between checks in seconds. Defaults to
                ``0.1``.

        Returns:
            ``True`` if trigger-safe, ``False`` if ``timeout`` elapsed first.

        Raises:
            ValueError: If ``timeout`` or ``poll_interval`` is not finite and
                positive.
        """
        validated_timeout = _validate_positive_finite("timeout", timeout)
        validated_poll = _validate_positive_finite("poll_interval", poll_interval)
        client = self._require_client()

        deadline = time.monotonic() + validated_timeout
        while not client.trigger_safe and time.monotonic() < deadline:
            time.sleep(validated_poll)
        return bool(client.trigger_safe)

    # ---------------------------------------------------------------------------- #
    #                               Private Helpers                                #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def _apply_state(self, state_dict: dict[str, Any]) -> None:
        """Apply a saved configuration dictionary to the hardware.

        Args:
            state_dict: Configuration mapping to apply.
        """
        self._state.update(state_dict)
        client = self._require_client()

        for key in ("absent_temp", "emode", "arm_timeout", "pat_enable"):
            if key in state_dict:
                setattr(client, key, state_dict[key])

        if state_dict.get("voltage") is not None:
            self.voltage = float(state_dict["voltage"])

        if state_dict.get("mute") is not None:
            self.mute = bool(state_dict["mute"])

        if state_dict.get("hwtrig_mode") is not None:
            self.hwtrig_mode = bool(state_dict["hwtrig_mode"])

        if state_dict.get("hwtrig_term") is not None:
            self.hwtrig_term = bool(state_dict["hwtrig_term"])

        if state_dict.get("armed"):
            self.arm(tolerance=self._arm_tolerance)
        else:
            self.disarm()

    @requires_connection
    def _wait_armed(
        self,
        timeout: float = 3.0,
        *,
        poll_interval: float = 0.1,
    ) -> None:
        """Poll until the ChipSHOUTER reports ``state == "armed"``.

        Args:
            timeout: Maximum wait time in seconds. Defaults to ``3.0``.
            poll_interval: Delay between checks in seconds. Defaults to
                ``0.1``.

        Raises:
            TimeoutError: If the device does not report ``"armed"`` before
                ``timeout`` expires.
        """
        client = self._require_client()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if client.state == "armed":
                return
            time.sleep(poll_interval)
        if client.state == "armed":
            return
        raise TimeoutError(
            f"ChipSHOUTER failed to arm within {timeout}s (state={client.state!r})."
        )

    @requires_connection
    def _wait_voltage_stabilized(
        self,
        timeout: float = 10.0,
        tolerance: float | tuple[float, float] = 10.0,
        poll_rate: float = 0.1,
        consecutive_measurements_target: int = 3,
        target_voltage: float | None = None,
    ) -> None:
        """Wait until measured HV capacitor voltage stabilizes at the setpoint.

        Args:
            timeout: Timeout in seconds. Defaults to ``10.0``.
            tolerance: Allowed deviation in volts, either symmetric
                (``float``) or ``(low_tolerance, high_tolerance)``. Defaults to
                ``10.0``.
            poll_rate: Polling interval in seconds. Defaults to ``0.1``.
            consecutive_measurements_target: Consecutive in-tolerance samples
                required before returning. Defaults to ``3``.
            target_voltage: Expected voltage setpoint in volts, or ``None`` to
                query :attr:`voltage`. Defaults to ``None``.

        Raises:
            ~faultsmith.core.errors.DeviceError: If faults are active or the
                device is not armed.
            TimeoutError: If the voltage does not stabilize within ``timeout``.
        """
        if self.has_faults:
            raise DeviceError(
                self,
                "Voltage will not stabilize because ChipSHOUTER has active faults.",
            )
        if not self.is_armed:
            raise DeviceError(
                self,
                "Voltage will not stabilize because ChipSHOUTER is not armed.",
            )

        if isinstance(tolerance, tuple):
            tol_low, tol_high = tolerance
        else:
            tol_low = tol_high = tolerance

        expected = float(target_voltage) if target_voltage is not None else self.voltage

        client = self._require_client()
        deadline = time.monotonic() + timeout
        consecutive = 0
        while time.monotonic() < deadline:
            measured = float(client.voltage.measured)
            if (expected - tol_low) <= measured <= (expected + tol_high):
                consecutive += 1
                if consecutive >= consecutive_measurements_target:
                    return
            else:
                consecutive = 0
            time.sleep(poll_rate)

        raise TimeoutError(
            f"Set voltage {expected} V did not stabilize within {timeout}s."
        )

    # ---------------------------------------------------------------------------- #
    #                                   Recovery                                   #
    # ---------------------------------------------------------------------------- #
    @override
    def _begin_recovery(self, error: Exception) -> None:
        """Snapshot the pre-fault configuration once per recovery sequence.

        Every :meth:`_recover` attempt of the sequence restores this snapshot.
        Taking it per attempt would be wrong: a failed attempt disarms the
        device and resets :attr:`_state` to the defaults during
        :meth:`connect`, so the next attempt would restore the defaults
        instead of the configuration before the fault.

        Args:
            error: Recoverable exception that started the recovery sequence.
        """
        self._recovery_target = self._state.copy()

    @override
    def _recover(self, error: Exception, attempt: int) -> None:
        """Recover from a transient hardware fault and restore pre-fault state.

        Waits for thermal cooldown if the device is overheated, closes any
        stale serial handle, reconnects and resets the ChipSHOUTER (escalating
        to :meth:`power.power_cycle` if reconnecting fails on a frozen device),
        and re-applies the pre-fault configuration snapshot taken by
        :meth:`_begin_recovery` (including voltage, trigger settings, and armed
        state).

        Args:
            error: Recoverable exception that triggered recovery.
            attempt: Number of this recovery attempt, counted from 1 up to
                :attr:`max_recovery_attempts`.
        """
        snapshot = (
            self._recovery_target if self._recovery_target is not None else self._state
        )
        target_state = snapshot.copy()

        try:
            if self.is_connected and self.is_overheated():
                self._logger.warning(
                    fmt.Safety(
                        f"ChipSHOUTER overheated ({self.temperatures}); "
                        f"waiting up to {self._cooldown_timeout:.0f}s to cool down"
                    )
                )
                deadline = time.monotonic() + self._cooldown_timeout
                while self.is_overheated() and time.monotonic() < deadline:
                    time.sleep(self._cooldown_poll)
        except Exception as err:
            self._logger.debug(
                "Skipping thermal cooldown check during recovery: %s", err
            )

        self._logger.warning(
            "Resetting ChipSHOUTER and restoring pre-fault state after %s: %s",
            type(error).__name__,
            error,
        )
        self._prepare_for_power_off()
        try:
            self.connect()
        except Exception as connect_err:
            if self.power is None:
                raise
            self._logger.warning(
                "Soft reconnect failed (%s: %s); escalating to power cycle.",
                type(connect_err).__name__,
                connect_err,
            )
            try:
                self.power.power_cycle(delay=self._power_cycle_delay)
            except PowerControlError as power_err:
                self._logger.warning(
                    "Power cycle unavailable during recovery (%s); "
                    "re-raising reconnect failure.",
                    power_err,
                )
                raise connect_err from power_err
            self._usb_port.tty(timeout=self._reenum_timeout)
            self.connect()
        self._apply_state(target_state)


__all__ = ["ChipShouter"]
