# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :class:`~faultsmith.devices.chipshouter.ChipShouter`."""

from __future__ import annotations

import builtins
import itertools
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

import pytest

from faultsmith.core import DeviceError, NotConnectedError, SDKError, error_origin
from faultsmith.devices.chipshouter import ChipShouter, _load_chipshouter_class
from faultsmith.drivers.fault_injectors import PulsePolarity
from faultsmith.drivers.misc.usb_utils import USBDeviceNotFoundError, USBPort
from faultsmith.drivers.power import (
    GuardedPowerSwitch,
    PowerControlError,
    PowerSwitch,
    USBPower,
)
from faultsmith.log.testing import LogCapture
from tests.contracts.emfi_contract import EMFIInjectorContractTests


@dataclass
class _FakeVoltage:
    """Mimics ``chipshouter.ChipSHOUTER.voltage`` with ``set`` and ``measured``."""

    set: int = 160
    measured: float = 160.0


class _FakePowerSwitch(PowerSwitch):
    """Minimal in-memory :class:`PowerSwitch` for testing power guards."""

    def __init__(self, *, powered: bool = True) -> None:
        self._powered = powered
        self.events: list[str] = []

    @override
    def power_on(self) -> None:
        self._powered = True
        self.events.append("power_on")

    @override
    def power_off(self) -> None:
        self._powered = False
        self.events.append("power_off")

    @property
    @override
    def is_powered(self) -> bool | None:
        return self._powered


class FakeChipSHOUTERBackend:
    """In-memory stand-in for the third-party ``chipshouter.ChipSHOUTER`` class."""

    def __init__(self, tty: str) -> None:
        """Initialize fake ChipSHOUTER backend state.

        Args:
            tty: Serial device path passed by :class:`ChipShouter`.
        """
        self.tty = tty
        self._connected = True
        self.id = "FAKE-CS-001"
        self.state = "disarmed"
        self.faults_current: list[str] = []
        self.faults_latched: list[str] = []
        self.absent_temp = 60
        self.emode = False
        self._hwtrig_mode = True
        self._hwtrig_term = False
        self.mute = True
        self.arm_timeout = 3
        self.pat_enable = False
        self.pulse = False
        self.reset = False
        self.trigger_safe = True
        self.temperature_diode = 25.0
        self.temperature_mosfet = 25.0
        self.temperature_xformer = 25.0
        self._armed = False
        self._voltage = _FakeVoltage()
        self.voltage_history: list[int] = []
        self.arm_calls = 0
        self.disconnect_calls = 0

        # Failure injection knobs
        self.fail_voltage_readback = False
        self.fail_hwtrig_mode_readback = False
        self.fail_hwtrig_term_readback = False
        self.stick_disarmed = False
        self.freeze_measured_voltage: float | None = None
        self.fail_disarm_once = False
        self.fail_disarm_always = False

    @property
    def armed(self) -> bool:
        """Whether the fake backend is armed."""
        return self._armed

    @armed.setter
    def armed(self, value: bool) -> None:
        desired = bool(value)
        if not desired and (self.fail_disarm_once or self.fail_disarm_always):
            self.fail_disarm_once = False
            raise TimeoutError("ChipSHOUTER did not answer the disarm command")
        if desired:
            self.arm_calls += 1
        if desired and self.stick_disarmed:
            self._armed = False
            self.state = "disarmed"
            return
        self._armed = desired
        self.state = "armed" if self._armed else "disarmed"

    @property
    def voltage(self) -> _FakeVoltage:
        """Current fake voltage setpoint and measured reading."""
        return self._voltage

    @voltage.setter
    def voltage(self, value: int) -> None:
        v = int(value)
        self.voltage_history.append(v)
        measured = (
            self.freeze_measured_voltage
            if self.freeze_measured_voltage is not None
            else float(v)
        )
        set_val = v - 1 if self.fail_voltage_readback else v
        self._voltage = _FakeVoltage(set=set_val, measured=measured)

    @property
    def hwtrig_mode(self) -> bool:
        """Hardware trigger polarity."""
        return self._hwtrig_mode

    @hwtrig_mode.setter
    def hwtrig_mode(self, value: bool) -> None:
        if not self.fail_hwtrig_mode_readback:
            self._hwtrig_mode = bool(value)

    @property
    def hwtrig_term(self) -> bool:
        """Hardware trigger termination."""
        return self._hwtrig_term

    @hwtrig_term.setter
    def hwtrig_term(self, value: bool) -> None:
        if not self.fail_hwtrig_term_readback:
            self._hwtrig_term = bool(value)

    def status(self) -> bool:
        """Return whether the fake backend considers itself connected."""
        return self._connected

    def disconnect(self) -> None:
        """Record a disconnect call on the fake backend."""
        self.disconnect_calls += 1
        self._connected = False


def _raw_backend(cs: ChipShouter) -> FakeChipSHOUTERBackend:
    """Unwrap the underlying :class:`FakeChipSHOUTERBackend` from ``cs._client``.

    Args:
        cs: Connected :class:`ChipShouter` test instance.

    Returns:
        Underlying :class:`FakeChipSHOUTERBackend` inside the SDK proxy.
    """
    proxy = cs._client
    assert proxy is not None
    raw = object.__getattribute__(proxy, "_target")
    assert isinstance(raw, FakeChipSHOUTERBackend)
    return raw


def _install_backend_factory(
    monkeypatch: pytest.MonkeyPatch,
    configure: Callable[[int, FakeChipSHOUTERBackend], None] | None = None,
) -> list[FakeChipSHOUTERBackend]:
    """Make every :meth:`ChipShouter.connect` create a new recorded fake backend.

    Also disables real sleeping in the ChipSHOUTER module.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        configure: Optional callback receiving the 0-based index and the new
            backend, to inject failures into specific connections. Defaults
            to ``None``.

    Returns:
        List that collects every created backend in creation order.
    """
    backends: list[FakeChipSHOUTERBackend] = []

    def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
        backend = FakeChipSHOUTERBackend(tty)
        if configure is not None:
            configure(len(backends), backend)
        backends.append(backend)
        return backend

    monkeypatch.setattr(
        "faultsmith.devices.chipshouter._load_chipshouter_class",
        lambda: _make_backend,
    )
    monkeypatch.setattr("faultsmith.devices.chipshouter.time.sleep", lambda _s: None)
    return backends


@pytest.fixture
def fake_usb_port(monkeypatch: pytest.MonkeyPatch) -> USBPort:
    """Provide a :class:`USBPort` whose ``tty()`` returns ``/dev/ttyUSB0``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        Configured :class:`USBPort` instance.
    """
    port = USBPort("3-1.4")
    monkeypatch.setattr(USBPort, "tty", lambda self, **_kw: "/dev/ttyUSB0")
    return port


@pytest.fixture
def mocked_chipshouter(
    monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
) -> ChipShouter:
    """Create a connected :class:`ChipShouter` backed by ``FakeChipSHOUTERBackend``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fake_usb_port: Fake :class:`USBPort` fixture.

    Returns:
        Connected :class:`ChipShouter` instance.
    """
    monkeypatch.setattr(
        "faultsmith.devices.chipshouter._load_chipshouter_class",
        lambda: FakeChipSHOUTERBackend,
    )
    monkeypatch.setattr("faultsmith.devices.chipshouter.time.sleep", lambda _s: None)

    cs = ChipShouter(fake_usb_port)
    cs.connect()
    return cs


class TestChipShouterContract(EMFIInjectorContractTests):
    """Verify :class:`ChipShouter` satisfies :class:`EMFIInjectorContractTests`."""

    @pytest.fixture
    def emfi_injector(self, mocked_chipshouter: ChipShouter) -> ChipShouter:
        """Bind mocked :class:`ChipShouter` to the EMFI contract suite.

        Args:
            mocked_chipshouter: Mocked connected :class:`ChipShouter` fixture.

        Returns:
            Connected :class:`ChipShouter` instance.
        """
        return mocked_chipshouter

    def test_fixed_positive_polarity_is_read_only(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ChipShouter reports fixed positive polarity and rejects writes."""
        assert mocked_chipshouter.pulse_polarity is PulsePolarity.POSITIVE
        assert mocked_chipshouter.capabilities.supported_polarities == (
            PulsePolarity.POSITIVE,
        )
        assert mocked_chipshouter.capabilities.voltage_step == 1.0
        target: Any = mocked_chipshouter
        with pytest.raises(AttributeError):
            target.pulse_polarity = PulsePolarity.NEGATIVE


class TestChipShouterConstruction:
    """Constructor tests for :class:`ChipShouter`."""

    def test_init_with_usb_port_instance_and_string(self) -> None:
        """Verify ``usb_port`` accepts both :class:`USBPort` and topology strings."""
        cs_port = ChipShouter(USBPort("3-1.4"))
        assert cs_port.usb_port == USBPort("3-1.4")
        assert cs_port.id == "3-1.4"
        assert cs_port.tty is None
        assert isinstance(cs_port.power, GuardedPowerSwitch)
        assert isinstance(cs_port.power.wrapped, USBPower)

        cs_str = ChipShouter("3-1.4", label="CS(left)")
        assert cs_str.usb_port == USBPort("3-1.4")
        assert cs_str.label == "CS(left)"

    def test_init_auto_discovery_uses_serial_hint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify zero-arg and ``serial=`` init resolve via ``resolve_tty_path``."""
        seen_hints: list[str] = []

        def _fake_resolve(hint: str) -> str:
            seen_hints.append(hint)
            return "/dev/ttyUSB2"

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.resolve_tty_path", _fake_resolve
        )
        monkeypatch.setattr(
            USBPort,
            "from_devnode",
            classmethod(lambda _cls, _p: USBPort("2-1")),
        )

        cs_default = ChipShouter()
        cs_custom = ChipShouter(serial="MY_SERIAL_42")

        assert seen_hints == [ChipShouter.DEFAULT_SERIAL_HINT, "MY_SERIAL_42"]
        assert cs_default.usb_port == USBPort("2-1")
        assert cs_custom.usb_port == USBPort("2-1")

    def test_init_mutually_exclusive_arguments_raise(self) -> None:
        """Verify conflicting ``usb_port`` and ``serial`` raise ``ValueError``."""
        with pytest.raises(ValueError, match="only be used"):
            ChipShouter("3-1.4", serial="ABC")

    def test_init_custom_power_switch_is_wrapped_in_guard(self) -> None:
        """Verify caller-supplied ``power`` is wrapped in ``GuardedPowerSwitch``."""
        switch = _FakePowerSwitch()
        cs = ChipShouter("3-1.4", power=switch)
        assert isinstance(cs.power, GuardedPowerSwitch)
        assert cs.power.wrapped is switch


class TestChipShouterLifecycleAndPower:
    """Connection lifecycle, lazy import, and guarded power-off tests."""

    def test_lazy_import_missing_package_raises_install_hint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify missing ``chipshouter`` extra raises clear ``ImportError``."""
        real_import = builtins.__import__

        def _block_chipshouter(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "chipshouter":
                raise ModuleNotFoundError("No module named 'chipshouter'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _block_chipshouter)
        with pytest.raises(ImportError, match=r"faultsmith\[chipshouter\]"):
            _load_chipshouter_class()

    def test_connect_disconnect_and_context_manager(
        self,
        monkeypatch: pytest.MonkeyPatch,
        fake_usb_port: USBPort,
        fs_logs: LogCapture,
    ) -> None:
        """Verify connect sets ID, resets hardware, and context manager disconnects."""
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        assert not cs.is_connected
        cs.disconnect()  # idempotent when never connected

        with cs:
            assert cs.is_connected
            assert cs.id == "FAKE-CS-001"
            assert cs.tty == "/dev/ttyUSB0"
            assert cs.voltage == ChipShouter.DEFAULT_VOLTAGE
            assert cs.is_armed is False
            assert cs.mute is True
            assert cs.hwtrig_mode is True
            assert cs.hwtrig_term is False

        assert not cs.is_connected
        assert cs.tty is None
        fs_logs.assert_logged(message_contains="disconnected → connected")
        fs_logs.assert_logged(message_contains="connected → disconnected")

    def test_connect_failure_sdk_constructor_raises_sdk_error(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify an SDK handshake failure during ``connect()`` raises ``SDKError``."""

        class _HandshakeError(Exception):
            pass

        def _failing_backend(_tty: str) -> FakeChipSHOUTERBackend:
            raise _HandshakeError("ChipSHOUTER handshake failed")

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _failing_backend,
        )

        cs = ChipShouter(fake_usb_port)
        with pytest.raises(SDKError, match="handshake failed") as exc_info:
            cs.connect()
        assert error_origin(exc_info.value) is cs
        assert not cs.is_connected
        assert cs.tty is None

    def test_is_connected_calls_sdk_status_method(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``is_connected`` calls ``client.status()`` as a method."""
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        assert not cs.is_connected
        cs.connect()
        assert cs.is_connected

        # Simulate the SDK reporting status() == False while _client is still set.
        _raw_backend(cs)._connected = False
        assert not cs.is_connected

        cs.disconnect()
        assert not cs.is_connected

    def test_guarded_power_off_disarms_and_disconnects_first(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``power.power_off()`` disarms and disconnects before cutting power."""
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs.connect()
        cs.arm()
        assert cs.is_armed is True

        assert cs.power is not None
        cs.power.power_off()
        assert not cs.is_connected
        assert switch.events == ["power_off"]

        # Calling power_off again while disconnected should not fail.
        cs.power.power_off()
        assert switch.events == ["power_off", "power_off"]

    def test_guarded_power_cycle_proceeds_when_device_is_unresponsive(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``power.power_cycle()`` still cuts power if ``disarm()`` fails."""
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs.connect()
        cs.arm()

        def _hung_disarm() -> None:
            raise TimeoutError("ChipSHOUTER unresponsive")

        monkeypatch.setattr(cs, "disarm", _hung_disarm)

        assert cs.power is not None
        cs.power.power_cycle(delay=0.0)
        assert not cs.is_connected
        assert cs.tty is None
        assert switch.events == ["power_off", "power_on"]

    def test_disconnected_operations_raise_not_connected(
        self, fake_usb_port: USBPort
    ) -> None:
        """Verify hardware calls raise :class:`NotConnectedError` before connect."""
        cs = ChipShouter(fake_usb_port)
        with pytest.raises(NotConnectedError):
            _ = cs.voltage
        with pytest.raises(NotConnectedError):
            cs.voltage = 200.0
        with pytest.raises(NotConnectedError):
            cs.arm()
        with pytest.raises(NotConnectedError):
            cs.disarm()
        with pytest.raises(NotConnectedError):
            _ = cs.is_armed
        with pytest.raises(NotConnectedError):
            cs.reset()
        with pytest.raises(NotConnectedError):
            _ = cs.hwtrig_mode
        with pytest.raises(NotConnectedError):
            cs.hwtrig_mode = False
        with pytest.raises(NotConnectedError):
            _ = cs.hwtrig_term
        with pytest.raises(NotConnectedError):
            cs.hwtrig_term = True
        with pytest.raises(NotConnectedError):
            _ = cs.mute
        with pytest.raises(NotConnectedError):
            cs.mute = False
        with pytest.raises(NotConnectedError):
            cs.clear_faults()
        with pytest.raises(NotConnectedError):
            cs.wait_for_safe()


class TestChipShouterVoltageAndArming:
    """Voltage rounding, arming sequence, and stabilization tests."""

    def test_voltage_rounds_to_integer_and_reads_measured(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify fractional volts round to int and ``measured_voltage`` works."""
        mocked_chipshouter.voltage = 200.6
        assert mocked_chipshouter.voltage == 201.0
        assert mocked_chipshouter.measured_voltage == 201.0

    def test_arm_ramps_from_min_voltage_and_is_idempotent(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``arm()`` arms at MIN_VOLTAGE first, ramps, and skips re-arming."""
        backend = _raw_backend(mocked_chipshouter)

        mocked_chipshouter.voltage = 320.0
        backend.voltage_history.clear()

        mocked_chipshouter.arm()
        assert mocked_chipshouter.is_armed is True
        assert mocked_chipshouter.voltage == 320.0
        assert backend.voltage_history == [ChipShouter.MIN_VOLTAGE, 320]
        assert backend.arm_calls == 1

        # Second arm() call must be a no-op (prevents fault_trigger_glitch).
        mocked_chipshouter.arm()
        assert backend.arm_calls == 1

    @pytest.mark.parametrize(
        ("bad_timeout", "match"),
        [
            (0, "positive"),
            (-1.0, "non-negative"),
            (math.nan, "finite"),
            (math.inf, "finite"),
        ],
    )
    def test_arm_rejects_invalid_timeout_values(
        self, mocked_chipshouter: ChipShouter, bad_timeout: float, match: str
    ) -> None:
        """Verify non-positive or non-finite timeouts raise ``ValueError``."""
        with pytest.raises(ValueError, match=match):
            mocked_chipshouter.arm(timeout=bad_timeout)

    @pytest.mark.parametrize("bad_timeout", [True, "10"])
    def test_arm_rejects_invalid_timeout_types(
        self, mocked_chipshouter: ChipShouter, bad_timeout: Any
    ) -> None:
        """Verify non-numeric or boolean timeouts raise ``TypeError``."""
        with pytest.raises(TypeError, match="real number"):
            mocked_chipshouter.arm(timeout=bad_timeout)

    @pytest.mark.parametrize("bad_tolerance", [math.nan, -1.0])
    def test_arm_rejects_invalid_tolerance_values(
        self, mocked_chipshouter: ChipShouter, bad_tolerance: float
    ) -> None:
        """Verify NaN or negative tolerances raise ``ValueError``."""
        with pytest.raises(ValueError, match="non-negative"):
            mocked_chipshouter.arm(tolerance=bad_tolerance)
        assert mocked_chipshouter.is_armed is False

    @pytest.mark.parametrize("bad_tolerance", [True, "10"])
    def test_arm_rejects_invalid_tolerance_types(
        self, mocked_chipshouter: ChipShouter, bad_tolerance: Any
    ) -> None:
        """Verify non-numeric or boolean tolerances raise ``TypeError``."""
        with pytest.raises(TypeError, match="real number"):
            mocked_chipshouter.arm(tolerance=bad_tolerance)

    def test_arm_with_infinite_tolerance_skips_stabilization(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``tolerance=math.inf`` arms without waiting for the voltage."""
        backend = _raw_backend(mocked_chipshouter)
        backend.freeze_measured_voltage = 0.0
        mocked_chipshouter.voltage = 300.0

        mocked_chipshouter.arm(tolerance=math.inf)

        assert mocked_chipshouter.is_armed is True
        assert mocked_chipshouter.voltage == 300.0

    def test_arm_tolerance_controls_stabilization(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify a 15 V offset fails the default tolerance but passes 20 V."""
        backend = _raw_backend(mocked_chipshouter)
        mocked_chipshouter.max_recovery_attempts = 0
        backend.freeze_measured_voltage = 315.0
        mocked_chipshouter.voltage = 300.0
        clock = itertools.count(0.0, 0.25)
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(clock)
        )

        with pytest.raises(TimeoutError, match="did not stabilize"):
            mocked_chipshouter.arm(timeout=1.0)

        mocked_chipshouter.disarm()
        mocked_chipshouter.arm(timeout=1.0, tolerance=20.0)
        assert mocked_chipshouter.is_armed is True

    def test_arm_with_active_faults_raises_device_error(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify arming fails with :class:`DeviceError` when faults are active."""
        backend = _raw_backend(mocked_chipshouter)
        mocked_chipshouter.max_recovery_attempts = 0
        backend.faults_current = ["fault_temp_sensor"]

        with pytest.raises(DeviceError, match="active ChipSHOUTER faults"):
            mocked_chipshouter.arm()

    def test_arm_timeout_when_device_never_arms(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``arm()`` raises ``TimeoutError`` when device stays disarmed."""
        backend = _raw_backend(mocked_chipshouter)
        mocked_chipshouter.max_recovery_attempts = 0
        backend.stick_disarmed = True

        ticks = iter([0.0, 0.5, 2.0])
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(ticks)
        )
        with pytest.raises(TimeoutError, match="failed to arm"):
            mocked_chipshouter.arm(timeout=1.0)

    def test_voltage_stabilization_guards_and_timeout(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify stabilization checks faults, armed state, tolerance, and timeout."""
        backend = _raw_backend(mocked_chipshouter)

        # Not armed -> DeviceError
        with pytest.raises(DeviceError, match="not armed"):
            mocked_chipshouter._wait_voltage_stabilized()

        # Faulted -> DeviceError
        backend.state = "fault"
        with pytest.raises(DeviceError, match="active faults"):
            mocked_chipshouter._wait_voltage_stabilized()
        backend.state = "disarmed"

        # Armed + asymmetric tolerance succeeds
        mocked_chipshouter.arm()
        mocked_chipshouter._wait_voltage_stabilized(
            tolerance=(5.0, 10.0), target_voltage=None
        )

        # Frozen far-off measured voltage -> TimeoutError
        backend.freeze_measured_voltage = 50.0
        backend.voltage = 300
        ticks = iter([0.0, 0.2, 2.0])
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(ticks)
        )
        with pytest.raises(TimeoutError, match="did not stabilize"):
            mocked_chipshouter._wait_voltage_stabilized(timeout=1.0)


class TestChipShouterPropertiesAndFaults:
    """Tests for trigger settings, mute, temperatures, faults, and trigger-safe."""

    def test_trigger_and_mute_properties_roundtrip(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``hwtrig_mode``, ``hwtrig_term``, and ``mute`` read and write."""
        mocked_chipshouter.hwtrig_mode = False
        assert mocked_chipshouter.hwtrig_mode is False

        mocked_chipshouter.hwtrig_term = True
        assert mocked_chipshouter.hwtrig_term is True

        mocked_chipshouter.mute = False
        assert mocked_chipshouter.mute is False

    def test_readback_mismatch_raises_device_error(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify voltage and trigger setters catch readback mismatches."""
        backend = _raw_backend(mocked_chipshouter)
        mocked_chipshouter.max_recovery_attempts = 0

        backend.fail_voltage_readback = True
        with pytest.raises(DeviceError, match="Failed to set voltage"):
            mocked_chipshouter.voltage = 250.0
        backend.fail_voltage_readback = False

        backend.fail_hwtrig_mode_readback = True
        with pytest.raises(DeviceError, match="hwtrig_mode"):
            mocked_chipshouter.hwtrig_mode = False
        backend.fail_hwtrig_mode_readback = False

        backend.fail_hwtrig_term_readback = True
        with pytest.raises(DeviceError, match="hwtrig_term"):
            mocked_chipshouter.hwtrig_term = True

    def test_temperatures_and_overheat_detection(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``temperatures`` mapping and ``is_overheated`` threshold logic."""
        backend = _raw_backend(mocked_chipshouter)

        assert mocked_chipshouter.temperatures == {
            "diode": 25.0,
            "mosfet": 25.0,
            "xformer": 25.0,
        }
        assert mocked_chipshouter.is_overheated() is False

        backend.temperature_mosfet = 70.0
        assert mocked_chipshouter.is_overheated() is True
        assert mocked_chipshouter.is_overheated(threshold=75.0) is False

    def test_clear_faults_waits_for_cooldown_then_clears(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``clear_faults()`` waits while overheated and then clears faults."""
        backend = _raw_backend(mocked_chipshouter)
        backend.temperature_diode = 75.0
        backend.faults_current = ["fault_overtemp"]
        backend.state = "fault"

        step = 0

        def _advance_sleep(_s: float) -> None:
            nonlocal step
            step += 1
            if step == 1:
                backend.temperature_diode = 40.0
            elif step == 2:
                # Clearing faults sets faults_current = 0; backend becomes healthy.
                backend.state = "disarmed"

        monkeypatch.setattr("faultsmith.devices.chipshouter.time.sleep", _advance_sleep)
        mocked_chipshouter.clear_faults(timeout=10.0, poll_interval=0.1)
        assert mocked_chipshouter.has_faults is False

    def test_clear_faults_timeout_raises(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``clear_faults()`` raises ``TimeoutError`` if faults persist."""
        backend = _raw_backend(mocked_chipshouter)
        backend.state = "fault"

        ticks = iter([0.0, 0.5, 2.0])
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(ticks)
        )
        with pytest.raises(TimeoutError, match="Failed to clear ChipSHOUTER faults"):
            mocked_chipshouter.clear_faults(timeout=1.0, poll_interval=0.1)

    def test_wait_for_safe_returns_status(
        self, monkeypatch: pytest.MonkeyPatch, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify ``wait_for_safe()`` polls until safe or returns ``False``."""
        backend = _raw_backend(mocked_chipshouter)
        assert mocked_chipshouter.wait_for_safe(timeout=1.0) is True

        backend.trigger_safe = False
        ticks = iter([0.0, 0.5, 2.0])
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(ticks)
        )
        assert mocked_chipshouter.wait_for_safe(timeout=1.0, poll_interval=0.1) is False


class TestChipShouterRecovery:
    """Tests for :class:`Recoverable` fault recovery and state restoration."""

    def test_recovery_reconnects_restores_state_and_retries(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify transient :class:`DeviceError` triggers reset and restores state."""
        backends: list[FakeChipSHOUTERBackend] = []

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            backend = FakeChipSHOUTERBackend(tty)
            backends.append(backend)
            return backend

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.hwtrig_mode = False
        cs.hwtrig_term = True
        cs.mute = False
        cs.voltage = 250.0
        cs.arm()

        # Inject a transient readback failure on the active backend.
        first_backend = backends[0]
        first_backend.fail_voltage_readback = True

        # Setting voltage fails on first_backend, triggers _recover() -> new backend,
        # restores pre-fault state (including armed=True), and succeeds on retry.
        cs.voltage = 300.0

        assert len(backends) == 2
        assert cs.voltage == 300.0
        assert cs.hwtrig_mode is False
        assert cs.hwtrig_term is True
        assert cs.mute is False
        assert cs.is_armed is True

    def test_recovery_waits_for_thermal_cooldown(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``_recover()`` cools down an overheated device before reconnecting."""
        backends: list[FakeChipSHOUTERBackend] = []

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            backend = FakeChipSHOUTERBackend(tty)
            backends.append(backend)
            return backend

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )

        cs = ChipShouter(fake_usb_port)
        cs._reset_delay = 0.0
        cs._cooldown_poll = 0.01
        cs.connect()

        first = backends[0]
        first.temperature_xformer = 80.0
        first.fail_voltage_readback = True
        cooldown_sleeps = 0

        def _cool_on_sleep(_s: float) -> None:
            nonlocal cooldown_sleeps
            if first.temperature_xformer > 65.0:
                cooldown_sleeps += 1
                first.temperature_xformer = 40.0

        monkeypatch.setattr("faultsmith.devices.chipshouter.time.sleep", _cool_on_sleep)

        cs.voltage = 220.0
        assert cooldown_sleeps == 1
        assert len(backends) == 2
        assert cs.voltage == 220.0

    def test_recovery_exhaustion_reraises_with_note(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify persistent errors stop after ``max_recovery_attempts`` with a note."""

        def _always_bad(tty: str) -> FakeChipSHOUTERBackend:
            backend = FakeChipSHOUTERBackend(tty)
            backend.fail_hwtrig_mode_readback = True
            return backend

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _always_bad,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.max_recovery_attempts = 2
        cs.connect()  # default hwtrig_mode=True matches backend default True

        with pytest.raises(DeviceError) as exc_info:
            cs.hwtrig_mode = False
        assert any(
            "gave up after 2 recovery attempts" in note
            for note in getattr(exc_info.value, "__notes__", ())
        )

    def test_recovery_triggers_on_hardware_getter_failure(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify hardware-backed property getters trigger recovery on ``OSError``."""
        backends: list[FakeChipSHOUTERBackend] = []

        class _FrozenReadBackend(FakeChipSHOUTERBackend):
            fail_read: bool = False

            @property
            def temperature_diode(self) -> float:
                if self.fail_read:
                    raise TimeoutError("serial read timed out")
                return 31.5

            @temperature_diode.setter
            def temperature_diode(self, value: float) -> None:
                pass

        def _make_backend(tty: str) -> _FrozenReadBackend:
            backend = _FrozenReadBackend(tty)
            backends.append(backend)
            return backend

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.voltage = 240.0

        first = backends[0]
        assert isinstance(first, _FrozenReadBackend)
        first.fail_read = True

        temps = cs.temperatures
        assert len(backends) == 2
        assert temps["diode"] == 31.5
        assert cs.voltage == 240.0

    def test_recovery_escalates_to_power_cycle_when_soft_reconnect_fails(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``_recover()`` power-cycles the switch if soft ``connect()`` fails."""
        attempts = 0

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            # 1st connect succeeds; 2nd (soft reconnect) fails until power-cycled;
            # 3rd (post-power-cycle connect) succeeds.
            if attempts == 2:
                raise RuntimeError("firmware unresponsive")
            return FakeChipSHOUTERBackend(tty)

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs._power_cycle_delay = 0.0
        cs.connect()
        cs.voltage = 275.0

        # Force a transient readback failure to enter _recover().
        client = _raw_backend(cs)
        client.fail_voltage_readback = True

        cs.voltage = 310.0

        assert attempts == 3
        assert switch.events == ["power_off", "power_on"]
        assert cs.voltage == 310.0

    def test_recovery_waits_for_usb_reenumeration_after_power_cycle(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``_recover()`` passes ``_reenum_timeout`` to ``usb_port.tty()``."""
        attempts = 0
        tty_timeouts: list[float] = []

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise RuntimeError("firmware unresponsive")
            return FakeChipSHOUTERBackend(tty)

        def _recording_tty(_self: USBPort, *, timeout: float = 0.0) -> str:
            tty_timeouts.append(timeout)
            return "/dev/ttyACM1" if len(tty_timeouts) >= 3 else "/dev/ttyACM0"

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )
        monkeypatch.setattr(USBPort, "tty", _recording_tty)

        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs._power_cycle_delay = 0.0
        cs._reenum_timeout = 7.5
        cs.connect()
        cs.voltage = 275.0

        _raw_backend(cs).fail_voltage_readback = True
        cs.voltage = 310.0

        assert attempts == 3
        # Initial connect (0.0), soft reconnect (0.0), post-power-cycle wait (7.5),
        # then post-power-cycle connect (0.0).
        assert tty_timeouts == [0.0, 0.0, 7.5, 0.0]
        assert cs.tty == "/dev/ttyACM1"
        assert cs.voltage == 310.0

    def test_recovery_aborts_if_usb_never_reenumerates_after_power_cycle(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``USBDeviceNotFoundError`` after power-cycle aborts recovery."""
        attempts = 0
        tty_calls = 0

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            if attempts >= 2:
                raise RuntimeError("firmware unresponsive")
            return FakeChipSHOUTERBackend(tty)

        def _missing_after_power_cycle(_self: USBPort, *, timeout: float = 0.0) -> str:
            nonlocal tty_calls
            tty_calls += 1
            if tty_calls >= 3:
                assert timeout == 2.0
                raise USBDeviceNotFoundError("device never came back")
            return "/dev/ttyACM0"

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )
        monkeypatch.setattr(USBPort, "tty", _missing_after_power_cycle)

        cs = ChipShouter(fake_usb_port, power=_FakePowerSwitch())
        cs._power_cycle_delay = 0.0
        cs._reenum_timeout = 2.0
        cs.connect()

        _raw_backend(cs).fail_voltage_readback = True
        with pytest.raises(USBDeviceNotFoundError, match="never came back"):
            cs.voltage = 310.0
        # Must abort on attempt 1 rather than retrying 3 times.
        assert attempts == 2

    def test_recovery_reraises_connect_error_when_power_cycle_unavailable(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify unavailable power-cycle surfaces the reconnect failure cleanly."""
        attempts = 0

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            if attempts >= 2:
                raise RuntimeError("firmware unresponsive")
            return FakeChipSHOUTERBackend(tty)

        class _UnavailablePowerSwitch(_FakePowerSwitch):
            @override
            def power_off(self) -> None:
                raise PowerControlError("hub does not support PPPS")

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port, power=_UnavailablePowerSwitch())
        cs.max_recovery_attempts = 1
        cs.connect()

        client = _raw_backend(cs)
        client.fail_voltage_readback = True

        with pytest.raises(SDKError, match="firmware unresponsive") as exc_info:
            cs.voltage = 300.0
        assert isinstance(exc_info.value.__cause__, PowerControlError)

    def test_recovery_handles_custom_sdk_exception_on_read_and_write(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify custom SDK exceptions translate to ``DeviceError`` and recover."""

        class _CustomSDKTimeout(Exception):
            """Mimics ``chipshouter.com_tools.Timeout_Exception``."""

        backends: list[FakeChipSHOUTERBackend] = []

        class _FlakyVoltage(_FakeVoltage):
            fail_measured: bool = False

            @property
            def measured(self) -> float:
                if self.fail_measured:
                    raise _CustomSDKTimeout("SDK serial timeout")
                return 240.0

            @measured.setter
            def measured(self, value: float) -> None:
                pass

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            backend = FakeChipSHOUTERBackend(tty)
            backends.append(backend)
            return backend

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.voltage = 240.0

        flaky_voltage = _FlakyVoltage(set=240, measured=240.0)
        flaky_voltage.fail_measured = True
        backends[0]._voltage = flaky_voltage

        # Custom SDK exception inside client.voltage.measured is translated
        # into SDKError by _SDKErrorProxy, triggering recovery automatically.
        assert cs.measured_voltage == 240.0
        assert len(backends) == 2

    def test_persistent_custom_sdk_exception_surfaces_as_sdk_error(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify exhausted recovery on a custom SDK error raises :class:`SDKError`."""

        class _CustomSDKError(Exception):
            """Mimics a third-party vendor SDK exception."""

        def _failing_connect(tty: str) -> FakeChipSHOUTERBackend:
            raise _CustomSDKError("firmware frozen")

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _failing_connect,
        )

        cs = ChipShouter(fake_usb_port)
        with pytest.raises(SDKError, match="firmware frozen") as exc_info:
            cs.connect()
        assert isinstance(exc_info.value, DeviceError)
        assert isinstance(exc_info.value.__cause__, _CustomSDKError)

    def test_recovery_escalates_on_custom_sdk_exception_during_connect(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify custom SDK exception during ``connect()`` escalates to power-cycle."""

        class _CustomSDKResetError(Exception):
            """Mimics ``chipshouter.com_tools.Reset_Exception``."""

        attempts = 0

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise _CustomSDKResetError("firmware hung on init")
            return FakeChipSHOUTERBackend(tty)

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs._power_cycle_delay = 0.0
        cs.connect()

        client = _raw_backend(cs)
        client.fail_voltage_readback = True

        cs.voltage = 280.0
        assert attempts == 3
        assert switch.events == ["power_off", "power_on"]
        assert cs.voltage == 280.0

    def test_validation_value_error_still_bypasses_recovery(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify FaultSmith's own ``ValueError`` is not wrapped or retried."""
        attempts = 0

        def _make_backend(tty: str) -> FakeChipSHOUTERBackend:
            nonlocal attempts
            attempts += 1
            return FakeChipSHOUTERBackend(tty)

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.connect()
        assert attempts == 1

        with pytest.raises(ValueError, match="non-negative"):
            cs.arm(timeout=-1.0)
        assert attempts == 1

    def test_recovery_escalates_when_usb_device_disappears_and_returns(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify ``USBDeviceNotFoundError`` on reconnect escalates to power-cycle."""
        tty_calls = 0

        def _flaky_tty(self: USBPort, **_kw: Any) -> str:
            nonlocal tty_calls
            tty_calls += 1
            # 1st connect OK; 2nd (soft reconnect) vanished; 3rd (post power-cycle) OK.
            if tty_calls == 2:
                raise USBDeviceNotFoundError("no tty on 3-1.4")
            return "/dev/ttyUSB0"

        monkeypatch.setattr(USBPort, "tty", _flaky_tty)
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(USBPort("3-1.4"), power=switch)
        cs._power_cycle_delay = 0.0
        cs._reenum_timeout = 0.0
        cs.connect()

        _raw_backend(cs).fail_voltage_readback = True
        cs.voltage = 260.0

        assert tty_calls == 4
        assert switch.events == ["power_off", "power_on"]
        assert cs.voltage == 260.0

    def test_recovery_aborts_if_usb_remains_missing_after_power_cycle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify persistent ``USBDeviceNotFoundError`` aborts after power-cycle."""
        tty_calls = 0

        def _vanished_tty(self: USBPort, **_kw: Any) -> str:
            nonlocal tty_calls
            tty_calls += 1
            if tty_calls >= 2:
                raise USBDeviceNotFoundError("cable unplugged")
            return "/dev/ttyUSB0"

        monkeypatch.setattr(USBPort, "tty", _vanished_tty)
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: FakeChipSHOUTERBackend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        switch = _FakePowerSwitch()
        cs = ChipShouter(USBPort("3-1.4"), power=switch)
        cs._power_cycle_delay = 0.0
        cs._reenum_timeout = 0.0
        cs.connect()

        _raw_backend(cs).fail_voltage_readback = True
        with pytest.raises(USBDeviceNotFoundError, match="cable unplugged"):
            cs.voltage = 260.0

        # Escalated once, then aborted immediately without burning attempts 2 and 3.
        assert tty_calls == 3
        assert switch.events == ["power_off", "power_on"]

    def test_recovery_restores_pre_fault_snapshot_after_failed_attempt(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify a failed attempt cannot replace the pre-fault state with defaults.

        Attempt 1 disarms the old client and then fails inside ``reset()``
        (soft reconnect and post-power-cycle connect), after the defaults were
        already tracked. Attempt 2 must still restore the configuration from
        before the fault, not the defaults.
        """

        def _fail_reset_of_attempt_one(index: int, backend: Any) -> None:
            if index in (1, 2):
                backend.fail_voltage_readback = True

        backends = _install_backend_factory(monkeypatch, _fail_reset_of_attempt_one)
        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs._power_cycle_delay = 0.0
        cs.connect()
        cs.hwtrig_mode = False
        cs.hwtrig_term = True
        cs.mute = False
        cs.voltage = 300.0
        cs.arm(tolerance=25.0)

        backends[0].fail_voltage_readback = True
        cs.voltage = 320.0

        assert len(backends) == 4
        assert switch.events == ["power_off", "power_on"]
        assert cs.voltage == 320.0
        assert cs.hwtrig_mode is False
        assert cs.hwtrig_term is True
        assert cs.mute is False
        assert cs.is_armed is True
        assert cs._arm_tolerance == 25.0

    def test_recovery_re_arms_with_remembered_tolerance(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify recovery re-arms with the tolerance passed to ``arm()``."""

        def _never_stable(_index: int, backend: Any) -> None:
            backend.freeze_measured_voltage = 0.0

        backends = _install_backend_factory(monkeypatch, _never_stable)
        cs = ChipShouter(fake_usb_port)
        cs.max_recovery_attempts = 1
        cs.connect()
        cs.voltage = 300.0
        cs.arm(tolerance=math.inf)

        backends[0].fail_voltage_readback = True
        cs.voltage = 310.0

        assert len(backends) == 2
        assert cs.is_armed is True
        assert cs.voltage == 310.0

    def test_disarm_recovers_from_transient_error(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify a transient error in ``disarm()`` recovers and ends disarmed."""
        backends = _install_backend_factory(monkeypatch)
        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.voltage = 250.0
        cs.arm()

        backends[0].fail_disarm_once = True
        cs.disarm()

        assert len(backends) == 2
        assert cs.is_armed is False
        assert cs._state["armed"] is False
        assert cs.voltage == 250.0

    def test_disconnect_closes_client_replaced_by_disarm_recovery(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify ``disconnect()`` closes the client that recovery created."""
        backends = _install_backend_factory(monkeypatch)
        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.arm()

        backends[0].fail_disarm_once = True
        cs.disconnect()

        assert len(backends) == 2
        assert backends[1].disconnect_calls == 1
        assert backends[1].armed is False
        assert cs._client is None
        assert cs.is_connected is False

    def test_power_off_with_hung_disarm_does_not_start_recovery(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify power-off proceeds at once if ``disarm()`` keeps failing."""
        backends = _install_backend_factory(monkeypatch)
        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)
        cs.connect()
        cs.arm()

        backends[0].fail_disarm_always = True
        assert cs.power is not None
        cs.power.power_off()

        assert len(backends) == 1
        assert switch.events == ["power_off"]
        assert cs._client is None

    def test_failed_arm_leaves_state_disarmed_across_later_recovery(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify failed ``arm()`` never leaves ``_state['armed']`` True."""

        def _configure(index: int, backend: FakeChipSHOUTERBackend) -> None:
            # First two backends (initial + 1 recovery attempt) report active faults.
            if index < 2:
                backend.faults_current = ["fault_temp_sensor"]

        backends = _install_backend_factory(monkeypatch, _configure)
        cs = ChipShouter(fake_usb_port)
        cs.max_recovery_attempts = 1
        cs.connect()

        with pytest.raises(DeviceError, match="active ChipSHOUTER faults"):
            cs.arm()

        assert cs._state["armed"] is False
        assert cs.is_armed is False

        # Trigger a later unrelated recovery: device must remain disarmed.
        backends[-1].fail_voltage_readback = True
        cs.voltage = 250.0
        assert cs.is_armed is False
        assert cs._state["armed"] is False

    def test_failed_setters_preserve_previous_tracked_state(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify failed voltage/trigger writes do not corrupt ``_state``."""
        backends = _install_backend_factory(monkeypatch)
        cs = ChipShouter(fake_usb_port)
        cs.max_recovery_attempts = 0
        cs.connect()
        cs.voltage = 250.0
        cs.hwtrig_mode = False
        cs.hwtrig_term = True

        backends[0].fail_voltage_readback = True
        backends[0].fail_hwtrig_mode_readback = True
        backends[0].fail_hwtrig_term_readback = True

        with pytest.raises(DeviceError, match="Failed to set voltage"):
            cs.voltage = 400.0
        with pytest.raises(DeviceError, match="Failed to set hwtrig_mode"):
            cs.hwtrig_mode = True
        with pytest.raises(DeviceError, match="Failed to set hwtrig_term"):
            cs.hwtrig_term = False

        assert cs._state["voltage"] == 250
        assert cs._state["hwtrig_mode"] is False
        assert cs._state["hwtrig_term"] is True

    def test_arm_ramps_to_tracked_voltage_after_interrupted_arm(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify a second ``arm()`` ramps to ``_state['voltage']``, not 150 V."""
        backends = _install_backend_factory(monkeypatch)
        clock = itertools.count(start=0.0, step=1.0)
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.monotonic", lambda: next(clock)
        )

        cs = ChipShouter(fake_usb_port)
        cs.max_recovery_attempts = 0
        cs.connect()
        cs.voltage = 400.0

        # Interrupt arm() after it writes MIN_VOLTAGE (150 V) to the hardware.
        backends[0].stick_disarmed = True
        with pytest.raises(TimeoutError, match="failed to arm"):
            cs.arm(timeout=1.0)

        assert backends[0].voltage.set == ChipShouter.MIN_VOLTAGE
        assert cs._state["voltage"] == 400

        # Next arm() must still ramp back to the tracked 400 V setpoint.
        backends[0].stick_disarmed = False
        cs.arm(timeout=10.0)
        assert cs.is_armed is True
        assert cs.voltage == 400.0
        assert backends[0].voltage.set == 400

    @pytest.mark.parametrize("exc_type", [AttributeError, TypeError, ValueError])
    def test_sdk_proxy_does_not_wrap_programming_errors(
        self,
        monkeypatch: pytest.MonkeyPatch,
        fake_usb_port: USBPort,
        exc_type: type[Exception],
    ) -> None:
        """Verify programming/validation bugs propagate without recovery."""

        class _BuggyBackend(FakeChipSHOUTERBackend):
            @property
            def temperature_diode(self) -> float:
                raise exc_type("programming bug")

            @temperature_diode.setter
            def temperature_diode(self, _value: float) -> None:
                pass

        created = 0

        def _make_backend(tty: str) -> _BuggyBackend:
            nonlocal created
            created += 1
            return _BuggyBackend(tty)

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter._load_chipshouter_class",
            lambda: _make_backend,
        )
        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.time.sleep", lambda _s: None
        )

        cs = ChipShouter(fake_usb_port)
        cs.connect()
        assert created == 1

        with pytest.raises(exc_type, match="programming bug"):
            _ = cs.temperatures
        # Must propagate directly without triggering _recover().
        assert created == 1

    def test_connect_and_reset_do_not_trigger_recovery(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify failures inside ``connect()`` and ``reset()`` never run recovery."""

        def _fail_first_reset(index: int, backend: FakeChipSHOUTERBackend) -> None:
            if index == 0:
                backend.fail_voltage_readback = True

        backends = _install_backend_factory(monkeypatch, _fail_first_reset)
        switch = _FakePowerSwitch()
        cs = ChipShouter(fake_usb_port, power=switch)

        with pytest.raises(DeviceError, match="Failed to set voltage"):
            cs.connect()
        assert len(backends) == 1
        assert switch.events == []

        # Also verify direct reset() on an already-connected device does not recover.
        backends_ok = _install_backend_factory(monkeypatch)
        cs2 = ChipShouter(fake_usb_port, power=switch)
        cs2.connect()
        backends_ok[0].fail_voltage_readback = True

        with pytest.raises(DeviceError, match="Failed to set voltage"):
            cs2.reset()
        assert len(backends_ok) == 1
        assert switch.events == []

    def test_connect_twice_disconnects_previous_client(
        self, monkeypatch: pytest.MonkeyPatch, fake_usb_port: USBPort
    ) -> None:
        """Verify calling ``connect()`` while connected closes the old client."""
        backends = _install_backend_factory(monkeypatch)
        cs = ChipShouter(fake_usb_port)
        cs.connect()
        cs.connect()

        assert len(backends) == 2
        assert backends[0].disconnect_calls == 1
        assert backends[1].disconnect_calls == 0
        assert cs.is_connected is True
