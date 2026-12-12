# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :mod:`faultsmith.devices.langer_bps204`."""

from __future__ import annotations

import ctypes
import logging
import math
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override

import pytest

import faultsmith.devices.langer_bps204 as bps_mod
from faultsmith.core import DeviceError, NotConnectedError, SDKError
from faultsmith.devices.langer_bps204 import (
    BPS204DeviceInfo,
    BPS204ProbeInfo,
    BPS204PulseGenerator,
    BPS204State,
    BPSDoubleTrigger,
    LangerBPS204,
    ProbeTriggerDual,
    ProbeTriggerSingle,
    _BPS204Library,
    _configure_library,
    _default_library_candidates,
    _delta_delay_ns_to_steps,
    _delta_delay_steps_to_ns,
    _load_bps204_library,
    _main_delay_ns_to_steps,
    _main_delay_steps_to_ns,
    _ProcessState,
    _unbind_ftdi_sio,
    _validate_positive_finite,
)
from faultsmith.drivers.fault_injectors import EMFIInjectorCapabilities
from faultsmith.drivers.misc.usb_utils import USBDeviceNotFoundError, USBPort
from faultsmith.drivers.power import GuardedPowerSwitch, PowerSwitch
from faultsmith.drivers.signal_generation import (
    Continuous,
    EdgeTrigger,
    RisingEdgeTrigger,
    TriggerMode,
)
from faultsmith.log.testing import LogCapture
from tests.contracts.emfi_contract import (
    EMFIInjectorContractTests,
    PulsePolarityContractTests,
)
from tests.contracts.pulse_generator_contract import (
    MultiplePulsesContractTests,
    PulseGeneratorContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
)


def _write_out_param(ptr: Any, value: Any) -> None:
    """Write ``value`` into a ``ctypes.byref(...)`` output argument.

    Args:
        ptr: Pointer-like object created by ``ctypes.byref``.
        value: Scalar value to assign to the pointed ctypes instance.
    """
    ptr._obj.value = value


class FakePowerSwitch(PowerSwitch):
    """Minimal in-memory :class:`PowerSwitch` for testing guarded power-off."""

    #: Current simulated power state.
    _powered: bool

    #: Number of times ``power_off`` was called.
    power_off_calls: int

    def __init__(self) -> None:
        """Initialize the fake switch in the powered-on state."""
        self._powered = True
        self.power_off_calls = 0

    @override
    def power_on(self) -> None:
        self._powered = True

    @override
    def power_off(self) -> None:
        self._powered = False
        self.power_off_calls += 1

    @property
    @override
    def is_powered(self) -> bool:
        return self._powered


class FakeBPS204Library(_BPS204Library):
    """In-memory fake implementing :class:`_BPS204Library` for unit testing.

    The device list behaves like the one in ``bps204.so``: ``bps_init`` and
    ``bps_destroy`` close and forget every unit, and ``bps_open`` accepts only
    units that ``bps_search`` has found. Settings are shared by all units.
    """

    def __init__(self, *, serials: tuple[int, ...] = (123456,)) -> None:
        """Initialize simulated BPS 204 hardware state.

        Args:
            serials: Serial numbers of the attached units. Defaults to
                ``(123456,)``.
        """
        self.attached_serials = serials
        self.found_serials: list[int] = []
        self.open_serials: set[int] = set()
        self.initialized = False
        self.init_calls = 0
        self.destroy_calls = 0
        self.connect_single_calls = 0
        self.reset_calls = 0
        self.control_history: list[int] = []

        self.lost_connection = 0
        self.device_id = 204
        self.firmware_id = 105
        self.hardware_id = 3
        self.probe_device_id = 150
        self.probe_firmware_id = 21
        self.probe_serial = 98765

        self.state = BPS204State.IDLE.value
        self.hv_state = 0
        self.hv_on = False
        self.hv_stabilize_after_polls = 0
        self._hv_poll_count = 0

        self.min_voltage = 50.0
        self.max_voltage = 1000.0
        self.voltage = 50.0
        self.polarity = 0

        self.main_delay_min = 0
        self.main_delay_max = 490
        self.main_delay = 0
        self.delta_delay_min = 65  # (65 - 29) * 0.7 = 25.2 ns
        self.delta_delay_max = 509  # (509 - 29) * 0.7 = 336.0 ns
        self.delta_delay = 65

        self.min_frequency = 0.1
        self.max_frequency = 1000.0
        self.frequency = 10.0

        self.pulse_mode = 0
        self.trigger_mode = 1

        #: Optional per-function error code overrides (``func_name -> rc``).
        self.error_codes: dict[str, int] = {}

    def _rc(self, name: str) -> int:
        """Return the configured error code for ``name`` (default ``0``).

        Args:
            name: C function name.

        Returns:
            Return code integer.
        """
        return self.error_codes.get(name, 0)

    def _forget_units(self) -> None:
        """Close every unit and empty the device list."""
        self.found_serials.clear()
        self.open_serials.clear()

    @override
    def bps_init(self) -> int:
        self.init_calls += 1
        self._forget_units()
        self.initialized = True
        return self._rc("bps_init")

    @override
    def bps_destroy(self) -> int:
        self.destroy_calls += 1
        self._forget_units()
        self.initialized = False
        return self._rc("bps_destroy")

    @override
    def bps_search(self, new_units_out: Any) -> int:
        rc = self._rc("bps_search") if self.initialized else 1
        if rc == 0:
            new = [s for s in self.attached_serials if s not in self.found_serials]
            self.found_serials.extend(new)
            _write_out_param(new_units_out, len(new))
        return rc

    @override
    def bps_connect_single(self, serial_out: Any) -> int:
        self.connect_single_calls += 1
        rc = self._rc("bps_connect_single")
        if rc == 0:
            self.bps_init()
            self.bps_search(ctypes.byref(ctypes.c_uint8()))
            first = self.found_serials[0] if self.found_serials else 0
            _write_out_param(serial_out, first)
        return rc

    @override
    def bps_open(self, serial: int) -> int:
        rc = self._rc("bps_open")
        if rc == 0 and serial not in self.found_serials:
            rc = 4
        if rc == 0:
            self.open_serials.add(serial)
        return rc

    @override
    def bps_close(self, serial: int) -> int:
        self.open_serials.discard(serial)
        return self._rc("bps_close")

    @override
    def bps_lost_connection(self, serial: int, lost_out: Any) -> int:
        rc = self._rc("bps_lost_connection")
        if rc == 0 and serial not in self.found_serials:
            rc = 4
        if rc == 0:
            _write_out_param(lost_out, self.lost_connection)
        return rc

    @override
    def bps_set_reset(self, serial: int) -> int:
        self.reset_calls += 1
        rc = self._rc("bps_set_reset")
        if rc == 0:
            self.hv_state = 0
            self.hv_on = False
            self.voltage = self.min_voltage
            self.polarity = 0
            self.pulse_mode = 0
            self.trigger_mode = 1
            self.main_delay = 0
            self.delta_delay = self.delta_delay_min
        return rc

    @override
    def bps_control(self, serial: int, state: int) -> int:
        self.control_history.append(state)
        rc = self._rc("bps_control")
        if rc == 0:
            self.hv_on = state == 1
            if state == 1:
                self._start_hv_ramp()
            else:
                self.hv_state = 0
        return rc

    def _start_hv_ramp(self) -> None:
        """Make HV unstable for ``hv_stabilize_after_polls`` state polls."""
        self._hv_poll_count = 0
        self.hv_state = 1 if self.hv_stabilize_after_polls == 0 else 0

    @override
    def bps_get_device_id(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_device_id")
        if rc == 0:
            _write_out_param(out, self.device_id)
        return rc

    @override
    def bps_get_firmware_id(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_firmware_id")
        if rc == 0:
            _write_out_param(out, self.firmware_id)
        return rc

    @override
    def bps_get_hardware_id(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_hardware_id")
        if rc == 0:
            _write_out_param(out, self.hardware_id)
        return rc

    @override
    def bps_get_state(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_state")
        if rc == 0:
            _write_out_param(out, self.state)
        return rc

    @override
    def bps_get_hv_state(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_hv_state")
        if rc == 0:
            if self.hv_on and self.hv_state == 0 and self.hv_stabilize_after_polls > 0:
                self._hv_poll_count += 1
                if self._hv_poll_count > self.hv_stabilize_after_polls:
                    self.hv_state = 1
            _write_out_param(out, self.hv_state)
        return rc

    @override
    def bps_get_probe_device_id(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_probe_device_id")
        if rc == 0:
            _write_out_param(out, self.probe_device_id)
        return rc

    @override
    def bps_get_probe_firmware_id(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_probe_firmware_id")
        if rc == 0:
            _write_out_param(out, self.probe_firmware_id)
        return rc

    @override
    def bps_get_probe_serial(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_probe_serial")
        if rc == 0:
            _write_out_param(out, self.probe_serial)
        return rc

    @override
    def bps_get_pulse_level(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_level")
        if rc == 0:
            _write_out_param(out, self.voltage)
        return rc

    @override
    def bps_set_pulse_level(self, serial: int, level: float) -> int:
        rc = self._rc("bps_set_pulse_level")
        if rc == 0:
            self.voltage = float(level)
            if self.hv_on:
                self._start_hv_ramp()
        return rc

    @override
    def bps_get_pulse_level_minimum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_level_minimum")
        if rc == 0:
            _write_out_param(out, self.min_voltage)
        return rc

    @override
    def bps_get_pulse_level_maximum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_level_maximum")
        if rc == 0:
            _write_out_param(out, self.max_voltage)
        return rc

    @override
    def bps_get_pulse_polarity(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_polarity")
        if rc == 0:
            _write_out_param(out, self.polarity)
        return rc

    @override
    def bps_set_pulse_polarity(self, serial: int, polarity: int) -> int:
        rc = self._rc("bps_set_pulse_polarity")
        if rc == 0:
            self.polarity = int(polarity)
        return rc

    @override
    def bps_get_trigger_delay(self, serial: int, channel: int, out: Any) -> int:
        rc = self._rc("bps_get_trigger_delay")
        if rc == 0:
            val = self.main_delay if channel == 0 else self.delta_delay
            _write_out_param(out, val)
        return rc

    @override
    def bps_set_trigger_delay(self, serial: int, channel: int, delay: int) -> int:
        rc = self._rc("bps_set_trigger_delay")
        if rc == 0 and channel == 0:
            if not self.main_delay_min <= delay <= self.main_delay_max:
                return 36
        if rc == 0:
            if channel == 0:
                self.main_delay = int(delay)
            else:
                self.delta_delay = int(delay)
        return rc

    @override
    def bps_get_main_trigger_delay_minimum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_main_trigger_delay_minimum")
        if rc == 0:
            _write_out_param(out, self.main_delay_min)
        return rc

    @override
    def bps_get_main_trigger_delay_maximum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_main_trigger_delay_maximum")
        if rc == 0:
            _write_out_param(out, self.main_delay_max)
        return rc

    @override
    def bps_get_delta_trigger_delay_minimum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_delta_trigger_delay_minimum")
        if rc == 0:
            _write_out_param(out, self.delta_delay_min)
        return rc

    @override
    def bps_get_delta_trigger_delay_maximum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_delta_trigger_delay_maximum")
        if rc == 0:
            _write_out_param(out, self.delta_delay_max)
        return rc

    @override
    def bps_get_pulse_frequency(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_frequency")
        if rc == 0:
            _write_out_param(out, self.frequency)
        return rc

    @override
    def bps_set_pulse_frequency(self, serial: int, frequency: float) -> int:
        rc = self._rc("bps_set_pulse_frequency")
        if rc == 0:
            self.frequency = float(frequency)
        return rc

    @override
    def bps_get_pulse_frequency_minimum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_frequency_minimum")
        if rc == 0:
            _write_out_param(out, self.min_frequency)
        return rc

    @override
    def bps_get_pulse_frequency_maximum(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_frequency_maximum")
        if rc == 0:
            _write_out_param(out, self.max_frequency)
        return rc

    @override
    def bps_get_pulse_mode(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_pulse_mode")
        if rc == 0:
            _write_out_param(out, self.pulse_mode)
        return rc

    @override
    def bps_set_pulse_mode(self, serial: int, mode: int) -> int:
        rc = self._rc("bps_set_pulse_mode")
        if rc == 0:
            self.pulse_mode = int(mode)
        return rc

    @override
    def bps_get_trigger_mode(self, serial: int, out: Any) -> int:
        rc = self._rc("bps_get_trigger_mode")
        if rc == 0:
            _write_out_param(out, self.trigger_mode)
        return rc

    @override
    def bps_set_trigger_mode(self, serial: int, mode: int) -> int:
        rc = self._rc("bps_set_trigger_mode")
        if rc == 0:
            self.trigger_mode = int(mode)
        return rc


def _make_fake_sysfs_bps(
    tmp_path: Path,
    port_name: str = "3-1.4",
    *,
    driver: str | None = "ftdi_sio",
) -> Path:
    """Create a minimal fake sysfs tree containing a Langer BPS 204 device.

    Args:
        tmp_path: Temporary pytest directory.
        port_name: USB port topology name. Defaults to ``"3-1.4"``.
        driver: Kernel driver bound to the interface, or ``None`` for none.
            Defaults to ``"ftdi_sio"``.

    Returns:
        Path to the fake sysfs root.
    """
    sys_root = tmp_path / "sys"
    dev_dir = sys_root / "bus" / "usb" / "devices" / port_name
    dev_dir.mkdir(parents=True)
    (dev_dir / "busnum").write_text("3\n", encoding="utf-8")
    (dev_dir / "devnum").write_text("7\n", encoding="utf-8")
    (dev_dir / "idVendor").write_text("0403\n", encoding="utf-8")
    (dev_dir / "idProduct").write_text("6001\n", encoding="utf-8")
    (dev_dir / "manufacturer").write_text(
        f"{LangerBPS204.USB_MANUFACTURER}\n", encoding="utf-8"
    )
    (dev_dir / "product").write_text(f"{LangerBPS204.USB_PRODUCT}\n", encoding="utf-8")

    iface_dir = dev_dir / f"{port_name}:1.0"
    iface_dir.mkdir()
    if driver is not None:
        driver_dir = sys_root / "bus" / "usb" / "drivers" / driver
        driver_dir.mkdir(parents=True)
        (driver_dir / "unbind").write_text("", encoding="utf-8")
        (iface_dir / "driver").symlink_to(driver_dir)
    return sys_root


@pytest.fixture(autouse=True)
def exit_hooks(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Give each test a fresh process state and capture ``atexit`` handlers.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        list[Any]: Handlers the module registered for interpreter exit.
    """
    hooks: list[Any] = []
    monkeypatch.setattr(bps_mod, "atexit", SimpleNamespace(register=hooks.append))
    _ProcessState.library = None
    _ProcessState.owner = None
    yield hooks
    _ProcessState.library = None
    _ProcessState.owner = None


@pytest.fixture
def fake_lib() -> FakeBPS204Library:
    """Provide a fresh :class:`FakeBPS204Library` instance.

    Returns:
        Fresh :class:`FakeBPS204Library`.
    """
    return FakeBPS204Library()


@pytest.fixture
def connected_bps(
    monkeypatch: pytest.MonkeyPatch, fake_lib: FakeBPS204Library
) -> Iterator[LangerBPS204]:
    """Provide a connected :class:`LangerBPS204` backed by ``fake_lib``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_lib: Fake C library fixture.

    Yields:
        LangerBPS204: Connected instance with zero settle delays.
    """
    monkeypatch.setattr(bps_mod, "_load_bps204_library", lambda _path=None: fake_lib)
    monkeypatch.setattr(
        bps_mod, "_unbind_ftdi_sio", lambda _port, *, logger, sys_root=None: None
    )

    device = LangerBPS204()
    device._disarm_settle_delay = 0.0
    device._rearm_settle_delay = 0.0
    device._hv_poll_interval = 0.0
    device.connect()
    try:
        yield device
    finally:
        device.disconnect()


# ---------------------------------------------------------------------------- #
#                               Contract Suites                                #
# ---------------------------------------------------------------------------- #


class TestLangerBPS204EMFIContract(
    EMFIInjectorContractTests, PulsePolarityContractTests
):
    """Verify :class:`LangerBPS204` satisfies EMFI and polarity contracts."""

    @pytest.fixture
    def emfi_injector(self, connected_bps: LangerBPS204) -> LangerBPS204:
        """Bind the connected BPS 204 to the EMFI contract suites.

        Args:
            connected_bps: Connected BPS 204 fixture.

        Returns:
            Connected :class:`LangerBPS204`.
        """
        return connected_bps


class TestBPS204PulseGeneratorContract(
    PulseGeneratorContractTests,
    MultiplePulsesContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
):
    """Verify :class:`BPS204PulseGenerator` satisfies pulse generator contracts."""

    @pytest.fixture
    def pulse_generator(self, connected_bps: LangerBPS204) -> BPS204PulseGenerator:
        """Bind ``connected_bps.pulsegen`` to the pulse generator contract suites.

        Args:
            connected_bps: Connected BPS 204 fixture.

        Returns:
            Connected :class:`BPS204PulseGenerator`.
        """
        return connected_bps.pulsegen


# ---------------------------------------------------------------------------- #
#                            Pure Helper Unit Tests                            #
# ---------------------------------------------------------------------------- #


class TestPureHelpers:
    """Unit tests for delay math, validation, ctypes config, and library loading."""

    def test_main_delay_round_trip_and_clamping(self) -> None:
        """Verify main trigger delay step <-> ns conversion and clamping."""
        assert _main_delay_steps_to_ns(0) == pytest.approx(105.0)
        assert _main_delay_steps_to_ns(490) == pytest.approx(448.0)

        steps = _main_delay_ns_to_steps(200.0, min_steps=0, max_steps=490)
        assert _main_delay_steps_to_ns(steps) == pytest.approx(200.0, abs=0.35)
        assert _main_delay_ns_to_steps(0.0, min_steps=0, max_steps=490) == 0
        assert _main_delay_ns_to_steps(999.0, min_steps=0, max_steps=490) == 490

    def test_delta_delay_round_trip_and_clamping(self) -> None:
        """Verify delta trigger delay step <-> ns conversion and clamping."""
        assert _delta_delay_steps_to_ns(65) == pytest.approx(25.2)
        assert _delta_delay_steps_to_ns(509) == pytest.approx(336.0)

        steps = _delta_delay_ns_to_steps(100.0, min_steps=65, max_steps=509)
        assert _delta_delay_steps_to_ns(steps) == pytest.approx(100.0, abs=0.35)
        assert _delta_delay_ns_to_steps(0.0, min_steps=65, max_steps=509) == 65
        assert _delta_delay_ns_to_steps(999.0, min_steps=65, max_steps=509) == 509

    @pytest.mark.parametrize("bad", [True, False, "5", None])
    def test_validate_positive_finite_type_errors(self, bad: Any) -> None:
        """Verify non-numeric or bool values raise ``TypeError``."""
        with pytest.raises(TypeError, match="must be a real number"):
            _validate_positive_finite("timeout", bad)

    @pytest.mark.parametrize("bad", [0, -1.0, math.nan, math.inf, -math.inf])
    def test_validate_positive_finite_value_errors(self, bad: float) -> None:
        """Verify non-positive or non-finite values raise ``ValueError``."""
        with pytest.raises(ValueError, match="finite positive"):
            _validate_positive_finite("timeout", bad)

    def test_configure_library_sets_argtypes_and_restype(self) -> None:
        """Verify ``_configure_library`` sets explicit ``argtypes`` and ``restype``."""

        class _DummyFunc:
            argtypes: Any = None
            restype: Any = None

        class _DummyCDLL:
            def __init__(self) -> None:
                for name in bps_mod._LIBRARY_ARGTYPES:
                    setattr(self, name, _DummyFunc())

        dummy: Any = _DummyCDLL()
        configured = _configure_library(dummy)
        assert configured is dummy
        for name, expected_args in bps_mod._LIBRARY_ARGTYPES.items():
            fn = getattr(dummy, name)
            assert fn.argtypes == expected_args
            assert fn.restype is ctypes.c_int

    def test_load_library_explicit_and_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify ``_load_bps204_library`` checks explicit path and fallbacks."""
        missing = tmp_path / "missing.so"
        with pytest.raises(FileNotFoundError, match="Specified BPS 204 library"):
            _load_bps204_library(missing)

        with pytest.raises(FileNotFoundError, match="Cannot find 'bps204.so'"):
            _load_bps204_library(search_paths=(missing,))

        fake_so = tmp_path / "bps204.so"
        fake_so.write_bytes(b"")
        loaded_paths: list[str] = []
        sentinel = object()

        monkeypatch.setattr(
            ctypes.cdll,
            "LoadLibrary",
            lambda path: loaded_paths.append(path) or sentinel,
        )
        monkeypatch.setattr(bps_mod, "_configure_library", lambda lib: lib)

        assert _load_bps204_library(fake_so) is sentinel
        assert loaded_paths == [str(fake_so)]

        assert _load_bps204_library(search_paths=(missing, fake_so)) is sentinel
        assert loaded_paths == [str(fake_so), str(fake_so)]

        candidates = _default_library_candidates()
        assert len(candidates) == 4
        assert candidates[0] == Path("/usr/lib/bps204.so")


# ---------------------------------------------------------------------------- #
#                           USB Driver Unbinding Tests                         #
# ---------------------------------------------------------------------------- #


class TestUnbindFtdiSio:
    """Unit tests for sysfs ``ftdi_sio`` driver unbinding."""

    def test_unbind_auto_discovers_and_writes_interface_id(
        self, tmp_path: Path
    ) -> None:
        """Verify auto-discovery unbinds ``ftdi_sio`` on matching BPS 204."""
        sys_root = _make_fake_sysfs_bps(tmp_path, "3-1.4")
        bps = LangerBPS204()
        _unbind_ftdi_sio(None, logger=bps._logger, sys_root=sys_root)

        unbind = (
            sys_root
            / "bus"
            / "usb"
            / "devices"
            / "3-1.4"
            / "3-1.4:1.0"
            / "driver"
            / "unbind"
        )
        assert unbind.read_text(encoding="utf-8") == "3-1.4:1.0"

    def test_unbind_explicit_usb_port_and_already_unbound(self, tmp_path: Path) -> None:
        """Verify explicit ``USBPort`` skips interfaces with no bound driver."""
        sys_root = _make_fake_sysfs_bps(tmp_path, "3-2", driver=None)
        port = USBPort("3-2", sys_root=sys_root)
        bps = LangerBPS204(usb_port=port)
        _unbind_ftdi_sio(port, logger=bps._logger, sys_root=sys_root)

    def test_unbind_leaves_other_drivers_alone(self, tmp_path: Path) -> None:
        """Verify an interface claimed through ``usbfs`` is not unbound."""
        sys_root = _make_fake_sysfs_bps(tmp_path, "3-1.4", driver="usbfs")
        bps = LangerBPS204()
        _unbind_ftdi_sio(None, logger=bps._logger, sys_root=sys_root)

        unbind = sys_root / "bus" / "usb" / "drivers" / "usbfs" / "unbind"
        assert unbind.read_text(encoding="utf-8") == ""

    def test_unbind_missing_device_raises(self, tmp_path: Path) -> None:
        """Verify missing USB device raises :class:`USBDeviceNotFoundError`."""
        sys_root = tmp_path / "sys"
        (sys_root / "bus" / "usb" / "devices").mkdir(parents=True)
        bps = LangerBPS204()

        with pytest.raises(USBDeviceNotFoundError, match="No connected Langer BPS 204"):
            _unbind_ftdi_sio(None, logger=bps._logger, sys_root=sys_root)

        port = USBPort("3-9", sys_root=sys_root)
        with pytest.raises(USBDeviceNotFoundError, match="port 3-9"):
            _unbind_ftdi_sio(port, logger=bps._logger, sys_root=sys_root)

    def test_unbind_permission_error_adds_udev_hint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify ``PermissionError`` includes udev rule guidance."""
        sys_root = _make_fake_sysfs_bps(tmp_path, "3-1.4")
        bps = LangerBPS204()

        def _deny_write(self: Path, *args: Any, **kwargs: Any) -> int:
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "write_text", _deny_write)

        with pytest.raises(PermissionError, match="udev rules"):
            _unbind_ftdi_sio(None, logger=bps._logger, sys_root=sys_root)


# ---------------------------------------------------------------------------- #
#                       LangerBPS204 Lifecycle & API Tests                     #
# ---------------------------------------------------------------------------- #


class TestLangerBPS204Unit:
    """Unit tests for :class:`LangerBPS204` lifecycle, errors, and status."""

    def test_init_validation_and_side_effect_free(self) -> None:
        """Verify constructor validates arguments and performs no hardware I/O."""
        bps = LangerBPS204(serial=42, usb_port="3-1.4", label="BPS(bench)")
        assert bps.id == "42"
        assert bps.label == "BPS(bench)"
        assert bps.usb_port == USBPort("3-1.4")
        assert bps.power is None
        assert bps.is_connected is False
        assert isinstance(bps.pulsegen, BPS204PulseGenerator)
        assert bps.pulsegen._logger.source == "BPS(bench) > BPS204PulseGenerator"

        bps_port_id = LangerBPS204(usb_port="3-2")
        assert bps_port_id.id == "3-2"

        with pytest.raises(TypeError, match="serial must be an int"):
            LangerBPS204(serial=True)
        bad_serial: Any = "123"
        with pytest.raises(TypeError, match="serial must be an int"):
            LangerBPS204(serial=bad_serial)
        with pytest.raises(ValueError, match="positive int"):
            LangerBPS204(serial=0)
        with pytest.raises(ValueError, match="finite positive"):
            LangerBPS204(hv_stability_timeout=-1.0)

    def test_connect_with_explicit_serial_and_context_manager(
        self, monkeypatch: pytest.MonkeyPatch, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify explicit serial path opens that unit and context manager closes."""
        fake_lib.attached_serials = (555, 777)
        monkeypatch.setattr(bps_mod, "_load_bps204_library", lambda _p=None: fake_lib)
        monkeypatch.setattr(
            bps_mod, "_unbind_ftdi_sio", lambda _p, *, logger, sys_root=None: None
        )

        bps = LangerBPS204(serial=777)
        bps._disarm_settle_delay = 0.0
        with bps as dev:
            assert dev.is_connected is True
            assert dev.id == "777"
            assert fake_lib.init_calls == 1
            assert fake_lib.connect_single_calls == 0
            assert fake_lib.open_serials == {777}

        assert bps.is_connected is False
        assert fake_lib.destroy_calls == 0
        assert 777 not in fake_lib.open_serials

    def test_reconnect_and_idempotent_disconnect(
        self,
        connected_bps: LangerBPS204,
        fake_lib: FakeBPS204Library,
        exit_hooks: list[Any],
    ) -> None:
        """Verify reconnecting works and never destroys the library before exit."""
        connected_bps.connect()
        assert connected_bps.is_connected is True

        connected_bps.disconnect()
        connected_bps.disconnect()  # safe no-op
        connected_bps.connect()
        connected_bps.disconnect()

        assert fake_lib.destroy_calls == 0
        assert exit_hooks == [fake_lib.bps_destroy]

    def test_second_instance_is_refused_until_first_disconnects(
        self,
        connected_bps: LangerBPS204,
        fake_lib: FakeBPS204Library,
        exit_hooks: list[Any],
    ) -> None:
        """Verify a second instance cannot take over the open unit."""
        second = LangerBPS204()
        second._disarm_settle_delay = 0.0

        with pytest.raises(DeviceError, match="Only one BPS 204 per process"):
            second.connect()
        assert connected_bps.is_connected is True
        assert fake_lib.init_calls == 1

        connected_bps.disconnect()
        second.connect()
        assert second.is_connected is True
        second.disconnect()
        assert len(exit_hooks) == 1

    def test_connect_failure_paths_release_resources(
        self, monkeypatch: pytest.MonkeyPatch, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify failed ``connect`` stages raise ``SDKError`` and clean up."""
        monkeypatch.setattr(bps_mod, "_load_bps204_library", lambda _p=None: fake_lib)
        monkeypatch.setattr(
            bps_mod, "_unbind_ftdi_sio", lambda _p, *, logger, sys_root=None: None
        )

        # bps_connect_single returns non-zero
        fake_lib.error_codes["bps_connect_single"] = 7
        bps = LangerBPS204()
        with pytest.raises(SDKError, match="bps_connect_single"):
            bps.connect()
        assert bps.is_connected is False

        # No unit attached -> bps_connect_single reports serial 0
        fake_lib.error_codes.clear()
        fake_lib.attached_serials = ()
        with pytest.raises(SDKError, match="serial=0"):
            bps.connect()
        fake_lib.attached_serials = (123456,)

        # Explicit serial path: init, search, and open can each fail
        explicit = LangerBPS204(serial=123456)
        for name in ("bps_init", "bps_search", "bps_open"):
            fake_lib.error_codes.clear()
            fake_lib.error_codes[name] = 9
            with pytest.raises(SDKError, match=name):
                explicit.connect()
            assert explicit.is_connected is False

        # Post-open setup failure -> disconnects and destroys cleanly
        fake_lib.error_codes.clear()
        fake_lib.error_codes["bps_set_reset"] = 12
        bps._disarm_settle_delay = 0.0
        with pytest.raises(SDKError, match="bps_set_reset"):
            bps.connect()
        assert bps.is_connected is False

        # A failing cleanup does not replace the original error
        fake_lib.error_codes["bps_close"] = 13
        with pytest.raises(SDKError, match="bps_set_reset"):
            bps.connect()
        assert bps.is_connected is False

        # No failure destroys the library or blocks the next attempt
        fake_lib.error_codes.clear()
        bps.connect()
        assert bps.is_connected is True
        bps.disconnect()
        assert fake_lib.destroy_calls == 0

    def test_disconnected_operations_raise_not_connected(self) -> None:
        """Verify hardware properties and methods raise ``NotConnectedError``."""
        bps = LangerBPS204()
        with pytest.raises(NotConnectedError):
            _ = bps.capabilities
        with pytest.raises(NotConnectedError):
            _ = bps.voltage
        with pytest.raises(NotConnectedError):
            _ = bps.pulsegen.capabilities
        with pytest.raises(NotConnectedError):
            _ = bps.pulsegen.pulse_width
        with pytest.raises(DeviceError, match="not initialized"):
            bps._require_handle()

    def test_is_connected_reports_lost_connection(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify ``is_connected`` reflects ``bps_lost_connection``."""
        assert connected_bps.is_connected is True
        fake_lib.lost_connection = 1
        assert connected_bps.is_connected is False

    def test_failed_connection_query_counts_as_disconnected(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify a failing ``bps_lost_connection`` reads as disconnected."""
        fake_lib.error_codes["bps_lost_connection"] = 4
        assert connected_bps.is_connected is False
        with pytest.raises(NotConnectedError):
            connected_bps.arm()
        # disconnect() skips disarm and still releases the process-wide owner
        connected_bps.disconnect()
        assert bps_mod._ProcessState.owner is None

    def test_arm_hv_polling_and_timeout(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify ``arm`` polls until HV stabilizes and raises on timeout."""
        fake_lib.hv_stabilize_after_polls = 2
        connected_bps.arm(timeout=2.0)
        assert connected_bps.is_armed is True

        connected_bps.disarm()
        fake_lib.hv_stabilize_after_polls = 10**9
        with pytest.raises(TimeoutError, match="High voltage did not stabilize"):
            connected_bps.arm(timeout=1e-6)
        # A failed arm switches HV off again
        assert fake_lib.control_history[-2:] == [1, 0]

        with pytest.raises(ValueError, match="finite positive"):
            connected_bps.arm(timeout=0.0)

    def test_failed_arm_keeps_error_when_hv_off_fails(
        self,
        connected_bps: LangerBPS204,
        fake_lib: FakeBPS204Library,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify a failing HV-off after a failed arm keeps the original error."""
        original_control = fake_lib.bps_control

        def control_off_fails(serial: int, state: int) -> int:
            rc = original_control(serial, state)
            return 5 if state == 0 else rc

        monkeypatch.setattr(fake_lib, "bps_control", control_off_fails)
        fake_lib.hv_stabilize_after_polls = 10**9
        with pytest.raises(TimeoutError, match="High voltage did not stabilize"):
            connected_bps.arm(timeout=1e-6)
        assert fake_lib.control_history[-2:] == [1, 0]
        # Let the fixture teardown disarm normally
        monkeypatch.setattr(fake_lib, "bps_control", original_control)

    def test_voltage_while_armed_and_error_codes(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify voltage change while armed waits for HV and error 35 raises."""
        connected_bps.arm()
        connected_bps.voltage = 250.0
        assert connected_bps.voltage == pytest.approx(250.0)

        fake_lib.error_codes["bps_set_pulse_level"] = 35
        with pytest.raises(ValueError, match="outside valid range"):
            connected_bps.voltage = 300.0

        fake_lib.error_codes["bps_set_pulse_level"] = 99
        with pytest.raises(SDKError, match="bps_set_pulse_level"):
            connected_bps.voltage = 300.0

    def test_voltage_change_while_armed_waits_until_hv_stable(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify a voltage change while armed polls until HV is stable again."""
        connected_bps.arm()
        fake_lib.hv_stabilize_after_polls = 3
        connected_bps.voltage = 800.0
        assert fake_lib.hv_state == 1
        assert connected_bps.is_armed is True

    def test_voltage_change_timeout_keeps_hv_on(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify a voltage change that does not settle raises and leaves HV on."""
        connected_bps.arm()
        fake_lib.hv_stabilize_after_polls = 10**9
        connected_bps._hv_stability_timeout = 1e-6
        with pytest.raises(TimeoutError, match="High voltage did not stabilize"):
            connected_bps.voltage = 800.0
        assert fake_lib.control_history[-1] == 1
        assert fake_lib.hv_on is True

    def test_connect_switches_off_hv_left_on(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify ``connect`` switches off HV that was already on beforehand."""
        connected_bps.disconnect()
        fake_lib.hv_on = True
        fake_lib.hv_state = 1
        fake_lib.control_history.clear()

        connected_bps.connect()
        assert fake_lib.control_history == [0]
        assert fake_lib.hv_on is False
        assert connected_bps.is_armed is False

        # The flag matches the hardware: a voltage change does not wait or re-arm
        connected_bps.voltage = 300.0
        assert fake_lib.control_history == [0]

    def test_reset_disarms_before_hardware_reset(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify ``reset`` switches HV off and leaves the device disarmed."""
        connected_bps.arm()
        fake_lib.control_history.clear()
        connected_bps.reset()
        assert fake_lib.control_history == [0]
        assert connected_bps.is_armed is False

    def test_metadata_and_status_properties(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify ``device_info``, ``probe_info``, ``state``, and unknown codes."""
        assert connected_bps.device_info == BPS204DeviceInfo(
            serial=123456, device_id=204, firmware_id=105, hardware_id=3
        )
        assert connected_bps.probe_info == BPS204ProbeInfo(
            device_id=150, firmware_id=21, serial=98765
        )
        assert connected_bps.state is BPS204State.IDLE
        assert connected_bps._get_main_trigger_delay_step_bounds() == (0, 490)

        fake_lib.state = 99
        with pytest.raises(DeviceError, match="unknown state code"):
            _ = connected_bps.state

        fake_lib.polarity = 42
        with pytest.raises(DeviceError, match="unknown pulse polarity"):
            _ = connected_bps.pulse_polarity

        # Re-query capabilities if cache was cleared
        connected_bps._capabilities = None
        assert isinstance(connected_bps.capabilities, EMFIInjectorCapabilities)

    def test_guarded_power_switch_disarms_and_handles_failure(
        self, monkeypatch: pytest.MonkeyPatch, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify optional ``power`` is guarded and survives disconnect failure."""
        monkeypatch.setattr(bps_mod, "_load_bps204_library", lambda _p=None: fake_lib)
        monkeypatch.setattr(
            bps_mod, "_unbind_ftdi_sio", lambda _p, *, logger, sys_root=None: None
        )

        switch = FakePowerSwitch()
        bps = LangerBPS204(power=switch)
        bps._disarm_settle_delay = 0.0
        assert isinstance(bps.power, GuardedPowerSwitch)

        # Powering off while already disconnected is safe.
        bps.power.power_off()
        assert switch.power_off_calls == 1

        # Powering off while connected disarms and disconnects first.
        bps.power.power_on()
        bps.connect()
        bps.arm()
        bps.power.power_off()
        assert bps.is_connected is False
        assert switch.power_off_calls == 2

        # If disconnect fails during power-off, log warning and still cut power.
        bps.power.power_on()
        bps.connect()
        fake_lib.error_codes["bps_close"] = 5
        with LogCapture(
            logger_name="faultsmith.devices.langer_bps204", level=logging.WARNING
        ) as logs:
            bps.power.power_off()
        assert switch.power_off_calls == 3
        assert bps.is_connected is False
        assert any("proceeding with power-off" in r.getMessage() for r in logs.records)
        assert _ProcessState.owner is None


# ---------------------------------------------------------------------------- #
#                       BPS204PulseGenerator Unit Tests                        #
# ---------------------------------------------------------------------------- #


class TestBPS204PulseGeneratorUnit:
    """Unit tests for :class:`BPS204PulseGenerator` modes, delays, and errors."""

    def test_pulse_width_is_fixed_and_read_only(
        self, connected_bps: LangerBPS204
    ) -> None:
        """Verify ``pulse_width`` returns 10.0 ns and cannot be assigned."""
        pg = connected_bps.pulsegen
        assert pg.pulse_width == pytest.approx(10.0)
        target: Any = pg
        with pytest.raises(AttributeError):
            target.pulse_width = 20.0

    def test_all_trigger_modes_and_validation(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify all 5 supported trigger modes, warnings, and rejections."""
        pg = connected_bps.pulsegen

        pg.trigger_mode = Continuous(frequency=25.0)
        assert pg.trigger_mode == Continuous(frequency=25.0)

        with pytest.raises(ValueError, match="not supported"):
            pg.trigger_mode = Continuous(frequency=5000.0)

        pg.trigger_mode = EdgeTrigger(slope="rising")
        assert pg.trigger_mode == EdgeTrigger(slope="rising")

        pg.trigger_mode = RisingEdgeTrigger()
        assert pg.trigger_mode == EdgeTrigger(slope="rising")

        with pytest.raises(ValueError, match="not supported"):
            pg.trigger_mode = EdgeTrigger(slope="falling")
        with pytest.raises(ValueError, match="not supported"):
            pg.trigger_mode = EdgeTrigger(slope="rising", level=1.5)

        with LogCapture(
            logger_name="faultsmith.devices.langer_bps204", level=logging.WARNING
        ) as logs:
            pg.trigger_mode = BPSDoubleTrigger()
            assert pg.trigger_mode == BPSDoubleTrigger()
            pg.num_pulses = 2
            pg.trigger_mode = BPSDoubleTrigger()
            pg.trigger_mode = ProbeTriggerSingle()
            assert pg.trigger_mode == ProbeTriggerSingle()
            pg.trigger_mode = ProbeTriggerDual()
            assert pg.trigger_mode == ProbeTriggerDual()

        messages = [r.getMessage() for r in logs.records]
        assert any("single-pulse mode" in m for m in messages)
        assert any("ProbeTriggerSingle" in m for m in messages)
        assert any("ProbeTriggerDual" in m for m in messages)

    def test_trigger_delay_limits_come_from_hardware(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify trigger delay limits use the unit's queried step bounds."""
        pg = connected_bps.pulsegen
        fake_lib.main_delay_min = 2
        fake_lib.main_delay_max = 483
        pg._refresh_limits()

        caps = pg.capabilities
        assert caps.min_trigger_delay == pytest.approx(105.0 + 2 * 0.7)
        assert caps.max_trigger_delay == pytest.approx(105.0 + 483 * 0.7)

        # 448 ns (490 steps) is beyond this unit and rejected before any write
        with pytest.raises(ValueError, match="trigger delay"):
            pg.trigger_delay = 448.0

        pg.trigger_delay = caps.max_trigger_delay
        assert fake_lib.main_delay == 483
        pg.trigger_delay = caps.min_trigger_delay
        assert fake_lib.main_delay == 2

    def test_trigger_delay_warns_when_mode_ignores_it(
        self, connected_bps: LangerBPS204
    ) -> None:
        """Verify setting ``trigger_delay`` warns in modes that ignore it."""
        pg = connected_bps.pulsegen
        logger_name = "faultsmith.devices.langer_bps204"
        hint = "has no effect in the active trigger mode"

        pg.trigger_mode = EdgeTrigger(slope="rising")
        with LogCapture(logger_name=logger_name, level=logging.WARNING) as logs:
            pg.trigger_delay = 140.0
        assert not any(hint in r.getMessage() for r in logs.records)

        for mode in (
            Continuous(frequency=10.0),
            ProbeTriggerSingle(),
            ProbeTriggerDual(),
        ):
            pg.trigger_mode = mode
            with LogCapture(logger_name=logger_name, level=logging.WARNING) as logs:
                pg.trigger_delay = 140.0
            assert any(hint in r.getMessage() for r in logs.records), mode

    def test_trigger_mode_switch_while_armed_rearms(
        self,
        connected_bps: LangerBPS204,
        fake_lib: FakeBPS204Library,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify switching trigger mode while armed disarms and re-arms."""
        sleeps: list[float] = []
        monkeypatch.setattr(bps_mod.time, "sleep", sleeps.append)
        connected_bps._disarm_settle_delay = 0.05
        connected_bps._rearm_settle_delay = 0.02
        connected_bps.arm()
        fake_lib.control_history.clear()

        connected_bps.pulsegen.trigger_mode = Continuous(frequency=10.0)
        assert fake_lib.control_history == [0, 1]
        assert connected_bps.is_armed is True
        assert sleeps == [0.05, 0.02]

        # Zero settle delays skip time.sleep while still disarming and re-arming.
        sleeps.clear()
        connected_bps._disarm_settle_delay = 0.0
        connected_bps._rearm_settle_delay = 0.0
        connected_bps.pulsegen.trigger_mode = EdgeTrigger(slope="rising")
        assert sleeps == []

    def test_trigger_mode_switch_while_hv_ramping_rearms(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify a trigger mode switch re-arms while HV is on but not stable."""
        connected_bps.arm()
        fake_lib.hv_state = 0  # HV switched on, still ramping
        assert connected_bps.is_armed is False
        fake_lib.control_history.clear()

        connected_bps.pulsegen.trigger_mode = Continuous(frequency=10.0)
        assert fake_lib.control_history == [0, 1]
        assert connected_bps.is_armed is True

    def test_unknown_hardware_modes_raise_device_error(
        self, connected_bps: LangerBPS204, fake_lib: FakeBPS204Library
    ) -> None:
        """Verify unknown hardware mode registers raise :class:`DeviceError`."""
        pg = connected_bps.pulsegen

        fake_lib.pulse_mode = 99
        with pytest.raises(DeviceError, match="unknown pulse mode"):
            _ = pg.num_pulses

        fake_lib.trigger_mode = 99
        with pytest.raises(DeviceError, match="unknown trigger mode"):
            _ = pg.trigger_mode

        class _WeirdMode(TriggerMode):
            pass

        with pytest.raises(ValueError, match="Unsupported trigger mode"):
            pg._set_trigger_mode(_WeirdMode())

    def test_cache_lazy_refresh_on_pulsegen(self, connected_bps: LangerBPS204) -> None:
        """Verify ``pulsegen`` refreshes limits if cache was cleared while connected."""
        pg = connected_bps.pulsegen
        pg._clear_cached_limits()
        assert pg.capabilities.max_num_pulses == 2

        pg._delta_min_steps = None
        pg._set_pulse_distance((50.0,))
        assert pg.pulse_distance == pytest.approx(50.0, abs=0.4)

        pg._main_max_steps = None
        pg._set_trigger_delay(140.0)
        assert pg.trigger_delay == pytest.approx(140.0, abs=0.4)
