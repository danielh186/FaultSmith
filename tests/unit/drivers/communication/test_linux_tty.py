# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.serial.linux_tty`."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import serial

from faultsmith.core import error_origin
from faultsmith.drivers.communication.serial import LinuxTTY, SerialError
from faultsmith.drivers.misc.usb_utils import USBPort
from tests.contracts.serial_contract import SerialInterfaceContractTests


class _FakePySerial:
    """In-memory fake matching the ``serial.Serial`` surface used by ``LinuxTTY``."""

    last_instance: _FakePySerial | None = None
    open_calls: list[dict[str, Any]] = []
    error_on_open: Exception | None = None

    def __init__(self, **kwargs: Any) -> None:
        type(self).open_calls.append(kwargs)
        if (open_err := type(self).error_on_open) is not None:
            raise open_err
        self.kwargs = kwargs
        self.port = kwargs["port"]
        self.write_timeout = kwargs.get("write_timeout", 1.0)
        self.is_open = True
        self.rx_buf = bytearray()
        self.tx_buf = bytearray()
        self.lock = threading.Lock()
        self.dtr = False
        self.dtr_history: list[bool] = []
        self.fail_on_read: Exception | None = None
        self.fail_on_write: Exception | None = None
        self.fail_on_close: Exception | None = None
        self.fail_on_flush: Exception | None = None
        self.fail_on_dtr: Exception | None = None
        self.pending_tx = 0
        type(self).last_instance = self

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "dtr" and hasattr(self, "dtr_history"):
            if self.fail_on_dtr is not None:
                raise self.fail_on_dtr
            self.dtr_history.append(bool(value))
        super().__setattr__(name, value)

    @property
    def in_waiting(self) -> int:
        if self.fail_on_read is not None:
            raise self.fail_on_read
        with self.lock:
            return len(self.rx_buf)

    @property
    def out_waiting(self) -> int:
        if self.fail_on_write is not None:
            raise self.fail_on_write
        return self.pending_tx

    def read(self, size: int = 1) -> bytes:
        if self.fail_on_read is not None:
            raise self.fail_on_read
        with self.lock:
            chunk = bytes(self.rx_buf[:size])
            del self.rx_buf[:size]
            return chunk

    def write(self, data: bytes) -> int:
        if self.fail_on_write is not None:
            raise self.fail_on_write
        with self.lock:
            self.tx_buf.extend(data)
        return len(data)

    def reset_input_buffer(self) -> None:
        if self.fail_on_flush is not None:
            raise self.fail_on_flush
        with self.lock:
            self.rx_buf.clear()

    def reset_output_buffer(self) -> None:
        if self.fail_on_flush is not None:
            raise self.fail_on_flush
        with self.lock:
            self.tx_buf.clear()
            self.pending_tx = 0

    def close(self) -> None:
        if self.fail_on_close is not None:
            raise self.fail_on_close
        self.is_open = False


@pytest.fixture
def fake_pyserial(monkeypatch: pytest.MonkeyPatch) -> type[_FakePySerial]:
    """Patch ``serial.Serial`` with :class:`_FakePySerial` and reset state.

    Args:
        monkeypatch: Built-in pytest monkeypatch fixture.

    Returns:
        Patched ``_FakePySerial`` class.
    """
    _FakePySerial.last_instance = None
    _FakePySerial.open_calls = []
    _FakePySerial.error_on_open = None
    monkeypatch.setattr(
        "faultsmith.drivers.communication.serial.linux_tty.serial.Serial",
        _FakePySerial,
    )
    return _FakePySerial


class TestLinuxTTYContract(SerialInterfaceContractTests):
    """Run :class:`SerialInterfaceContractTests` against :class:`LinuxTTY`."""

    @pytest.fixture(params=[True, False], ids=["rx_thread", "polling"])
    def serial_interface(
        self, request: pytest.FixtureRequest, fake_pyserial: type[_FakePySerial]
    ) -> Iterator[LinuxTTY]:
        """Yield a ``LinuxTTY`` instance backed by fake ``pyserial``."""
        tty = LinuxTTY(
            "/dev/ttyUSB0", use_rx_thread=bool(request.param), read_timeout=0.5
        )
        yield tty
        if tty.is_connected:
            tty.disconnect()

    @pytest.fixture
    def inject_rx(self, fake_pyserial: type[_FakePySerial]) -> Callable[[bytes], None]:
        """Return callback injecting inbound bytes into active fake serial."""

        def _push(data: bytes) -> None:
            inst = fake_pyserial.last_instance
            assert inst is not None
            with inst.lock:
                inst.rx_buf.extend(data)

        return _push

    @pytest.fixture
    def read_tx(self, fake_pyserial: type[_FakePySerial]) -> Callable[[], bytes]:
        """Return callback returning transmitted bytes from active fake serial."""

        def _read() -> bytes:
            inst = fake_pyserial.last_instance
            assert inst is not None
            return bytes(inst.tx_buf)

        return _read


class TestLinuxTTYSpecifics:
    """Unit tests specific to ``LinuxTTY`` port resolution and error mapping."""

    def test_usb_port_requeries_tty_on_connect(
        self, fake_pyserial: type[_FakePySerial], tmp_path: Path
    ) -> None:
        """Verify ``USBPort`` resolves live ``tty`` on each ``connect()``.

        Args:
            fake_pyserial: Fake ``serial.Serial`` class fixture.
            tmp_path: Temporary directory for fake sysfs tree.
        """
        sys_root = tmp_path / "sys"
        usb_dev = sys_root / "bus/usb/devices/3-1.4"
        tty_dir = usb_dev / "3-1.4:1.0" / "tty" / "ttyACM0"
        tty_dir.mkdir(parents=True)

        port = USBPort("3-1.4", sys_root=sys_root)
        tty = LinuxTTY(port, baudrate=9600, parity="E", stopbits=2, bytesize=7)
        assert tty.usb_port is port
        assert tty.tty is None

        with tty:
            assert tty.tty == "/dev/ttyACM0"
            assert fake_pyserial.open_calls[-1]["port"] == "/dev/ttyACM0"
            assert fake_pyserial.open_calls[-1]["baudrate"] == 9600
            assert fake_pyserial.open_calls[-1]["parity"] == serial.PARITY_EVEN
            assert fake_pyserial.open_calls[-1]["stopbits"] == serial.STOPBITS_TWO
            assert fake_pyserial.open_calls[-1]["bytesize"] == serial.SEVENBITS
            assert fake_pyserial.open_calls[-1]["timeout"] == 0.0
        assert tty.tty is None

    def test_bare_tty_name_uses_resolve_tty_path(
        self, fake_pyserial: type[_FakePySerial]
    ) -> None:
        """Verify bare names without slashes resolve via ``resolve_tty_path``."""
        tty = LinuxTTY("ttyUSB0", use_rx_thread=False)
        with patch(
            "faultsmith.drivers.communication.serial.linux_tty.resolve_tty_path",
            return_value="/dev/ttyUSB0",
        ) as mock_resolve:
            with tty:
                assert tty.tty == "/dev/ttyUSB0"
        mock_resolve.assert_called_once_with("ttyUSB0")

    def test_blank_port_raises_value_error(self) -> None:
        """Verify blank port strings are rejected in ``__init__``."""
        with pytest.raises(ValueError, match="empty"):
            LinuxTTY("   ")

    def test_permission_error_maps_to_serial_error_with_dialout_hint(
        self, fake_pyserial: type[_FakePySerial]
    ) -> None:
        """Verify permission failures raise ``SerialError`` with Linux hint."""
        fake_pyserial.error_on_open = PermissionError("Permission denied")
        tty = LinuxTTY("/dev/ttyUSB0", use_rx_thread=False)
        with pytest.raises(SerialError, match="dialout") as exc_info:
            tty.connect()
        assert error_origin(exc_info.value) is tty
        assert tty.is_connected is False

    def test_serial_exception_on_open_maps_to_serial_error(
        self, fake_pyserial: type[_FakePySerial]
    ) -> None:
        """Verify generic ``SerialException`` on open wraps into ``SerialError``."""
        fake_pyserial.error_on_open = serial.SerialException("No such device")
        tty = LinuxTTY("/dev/ttyUSB0", use_rx_thread=False)
        with pytest.raises(SerialError, match="No such device"):
            tty.connect()

    def test_write_timeout_and_hardware_errors_are_translated(
        self, fake_pyserial: type[_FakePySerial]
    ) -> None:
        """Verify write timeouts and serial exceptions raise standard types."""
        with LinuxTTY("/dev/ttyUSB0", use_rx_thread=False) as tty:
            inst = fake_pyserial.last_instance
            assert inst is not None

            inst.fail_on_write = serial.SerialTimeoutException("write timed out")
            with pytest.raises(TimeoutError):
                tty.write(b"abc")

            inst.fail_on_write = serial.SerialException("tx broken")
            with pytest.raises(SerialError, match="Serial write failed"):
                tty.write(b"abc")
            inst.fail_on_write = None

            inst.fail_on_read = serial.SerialException("rx broken")
            with pytest.raises(SerialError):
                _ = tty.in_waiting
            with pytest.raises(SerialError):
                tty._hardware_read(1)
            inst.fail_on_read = None

            assert tty._hardware_read() == b""

            inst.fail_on_write = serial.SerialException("out broken")
            with pytest.raises(SerialError):
                _ = tty.out_waiting
            inst.fail_on_write = None

            inst.fail_on_flush = serial.SerialException("flush broken")
            with pytest.raises(SerialError):
                tty.flush_input()
            with pytest.raises(SerialError):
                tty.flush_output()
            inst.fail_on_flush = None

            inst.fail_on_close = serial.SerialException("close broken")
            with pytest.raises(SerialError, match="Failed to close"):
                tty.disconnect()
        with pytest.raises(SerialError, match="not open"):
            tty._require_serial()
        assert tty.is_connected is False

    def test_reset_dtr_toggles_line_and_flushes_without_deadlock(
        self, fake_pyserial: type[_FakePySerial]
    ) -> None:
        """Verify ``reset_dtr`` pulses DTR and flushes RX without deadlocking."""
        with LinuxTTY("/dev/ttyUSB0", use_rx_thread=False) as tty:
            inst = fake_pyserial.last_instance
            assert inst is not None
            inst.rx_buf.extend(b"boot noise")
            tty.reset_dtr(duration=0.0, flush_input=True)
            assert inst.dtr_history == [True, False]
            assert inst.rx_buf == bytearray()

            tty.reset_dtr(duration=0.001, flush_input=False)
            assert inst.dtr_history == [True, False, True, False]

            with pytest.raises(ValueError, match="duration"):
                tty.reset_dtr(duration=-0.1)
            with pytest.raises(ValueError, match="duration"):
                tty.reset_dtr(duration=math.nan)

            inst.fail_on_dtr = serial.SerialException("ioctl failed")
            with pytest.raises(SerialError, match="Failed to pulse DTR"):
                tty.reset_dtr(duration=0.0)
