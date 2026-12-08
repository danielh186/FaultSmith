# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :class:`ChipShouter` using a mocked transport backend."""

from dataclasses import dataclass
from typing import Any

import pytest

from faultsmith.devices.abstract.device_base import DeviceError
from faultsmith.devices.chipshouter import ChipShouter
from tests.contracts.emfi_contract import EMFIInjectorContract


@dataclass
class _FakeVoltage:
    """Mimics ``chipshouter.ChipSHOUTER.voltage`` with ``set``/``measured``."""

    #: Target voltage setpoint.
    set: int = 160
    #: Simulated measured capacitor voltage.
    measured: int = 160


class FakeChipSHOUTERBackend:
    """In-memory stand-in for the third-party ``chipshouter.ChipSHOUTER`` class."""

    def __init__(self, tty: str) -> None:
        """Initialize fake backend state.

        Args:
            tty: Serial device path passed by :class:`ChipShouter`.
        """
        self.tty = tty
        self.status = True
        self.id = "FAKE-CS-001"
        self.state = "disarmed"
        self.faults_current: list[str] = []
        self.faults_latched: list[str] = []
        self.absent_temp = 60
        self.emode = False
        self.hwtrig_mode = True
        self.hwtrig_term = False
        self.mute = True
        self.arm_timeout = 3
        self.pat_enable = False
        self.pulse = False
        self.reset = False
        self.trigger_safe = True
        self.temperature_diode = 25
        self.temperature_mosfet = 25
        self.temperature_xformer = 25
        self._armed = False
        self._voltage = _FakeVoltage()

    @property
    def armed(self) -> bool:
        """Return whether the fake device is armed."""
        return self._armed

    @armed.setter
    def armed(self, value: bool) -> None:
        """Update armed state and state string.

        Args:
            value: Desired armed state.
        """
        self._armed = bool(value)
        self.state = "armed" if self._armed else "disarmed"

    @property
    def voltage(self) -> _FakeVoltage:
        """Return the fake voltage descriptor."""
        return self._voltage

    @voltage.setter
    def voltage(self, value: int) -> None:
        """Update voltage setpoint and measured voltage.

        Args:
            value: Desired voltage in volts.
        """
        self._voltage = _FakeVoltage(set=int(value), measured=int(value))

    def disconnect(self) -> None:
        """Mark the fake backend as disconnected."""
        self.status = False


@pytest.fixture
def mocked_chipshouter(monkeypatch: pytest.MonkeyPatch) -> ChipShouter:
    """Create a connected ChipShouter backed by FakeChipSHOUTERBackend.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        Connected :class:`ChipShouter` instance using mocked hardware.
    """
    monkeypatch.setattr(
        "faultsmith.devices.chipshouter.TTYDevice.resolve_tty_path",
        lambda self, tty_or_id: "/dev/ttyUSB0",
    )
    monkeypatch.setattr(
        "faultsmith.devices.chipshouter.USBPower.__init__",
        lambda self, *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "faultsmith.devices.chipshouter.ChipSHOUTER",
        FakeChipSHOUTERBackend,
    )
    monkeypatch.setattr("faultsmith.devices.chipshouter.time.sleep", lambda _s: None)

    cs = ChipShouter(tty_or_id="/dev/ttyUSB0")
    cs.connect()
    return cs


class TestChipShouterUnit(EMFIInjectorContract):
    """Unit tests verifying ChipShouter against EMFIInjectorContract."""

    @pytest.fixture
    def emfi_injector(self, mocked_chipshouter: ChipShouter) -> ChipShouter:
        """Bind mocked ChipShouter to the EMFI contract fixture.

        Args:
            mocked_chipshouter: Mocked connected ChipShouter fixture.

        Returns:
            Connected :class:`ChipShouter` instance.
        """
        return mocked_chipshouter

    def test_connect_and_disconnect_lifecycle(
        self, mocked_chipshouter: ChipShouter
    ) -> None:
        """Verify connect sets device ID and disconnect disarms cleanly.

        Args:
            mocked_chipshouter: Mocked connected ChipShouter fixture.
        """
        assert mocked_chipshouter.is_connected
        assert mocked_chipshouter._id == "FAKE-CS-001"

        mocked_chipshouter.disconnect()
        assert not mocked_chipshouter.is_connected

    def test_init_missing_device_raises_device_error_cleanly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify missing TTY during ``__init__`` does not fail with missing ``state``.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """

        def _missing(_self: Any, _tty_or_id: str) -> str:
            raise FileNotFoundError("no device")

        monkeypatch.setattr(
            "faultsmith.devices.chipshouter.TTYDevice.resolve_tty_path",
            _missing,
        )
        # No _handle_error patch: __init__ failures must skip recovery on their own

        with pytest.raises(DeviceError) as exc_info:
            ChipShouter(tty_or_id="NONEXISTENT")
        root: Exception = exc_info.value
        while isinstance(root, DeviceError):
            root = root.original_exception
        assert isinstance(root, FileNotFoundError)
