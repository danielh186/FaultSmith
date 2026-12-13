# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.serial.cwlite`."""

from __future__ import annotations

import logging
import threading
import types
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from faultsmith.core import NotConnectedError
from faultsmith.drivers.communication.serial import CWLiteSerial, SerialError
from faultsmith.log.testing import LogCapture
from tests.contracts.serial_contract import SerialInterfaceContractTests


class _FakeUsb:
    """Fake ChipWhisperer USB feature probe."""

    def __init__(self, *, has_200_buf: bool = True) -> None:
        self.has_200_buf = has_200_buf

    def check_feature(self, feature: str) -> bool:
        """Return whether ``feature`` is enabled in fake firmware."""
        return feature == "SERIAL_200_BUFFER" and self.has_200_buf


class _FakeCWUsart:
    """In-memory fake matching ChipWhisperer's ``USART`` interface."""

    def __init__(self, *, has_200_buf: bool = True) -> None:
        self._usb = _FakeUsb(has_200_buf=has_200_buf)
        self.init_calls: list[dict[str, Any]] = []
        self.rx_buf = bytearray()
        self.tx_buf = bytearray()
        self.lock = threading.Lock()
        self.pending_tx = 0
        self._xonxoff = False
        self._currently_xoff = False
        self.fail_on_op: Exception | None = None

    @property
    def xonxoff(self) -> bool:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        return self._xonxoff

    @xonxoff.setter
    def xonxoff(self, value: bool) -> None:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        self._xonxoff = value

    @property
    def currently_xoff(self) -> bool:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        return self._currently_xoff

    def init(
        self, baud: int = 38400, stopbits: int | float = 1, parity: str = "none"
    ) -> None:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        self.init_calls.append({"baud": baud, "stopbits": stopbits, "parity": parity})

    def inWaiting(self) -> int:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        with self.lock:
            return len(self.rx_buf)

    def in_waiting_tx(self) -> int | None:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        return self.pending_tx

    def read(self, num: int, timeout: int = 250) -> list[int]:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        with self.lock:
            chunk = list(self.rx_buf[:num])
            del self.rx_buf[:num]
            return chunk

    def write(self, data: bytes | str) -> None:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        raw = data.encode("latin-1") if isinstance(data, str) else data
        with self.lock:
            self.tx_buf.extend(raw)

    def flush(self) -> None:
        if self.fail_on_op is not None:
            raise self.fail_on_op
        with self.lock:
            self.rx_buf.clear()


class _FakeCWScope:
    """Fake ChipWhisperer scope exposing ``_get_usart()`` and ``dis()``."""

    def __init__(self, *, has_200_buf: bool = True) -> None:
        self.usart = _FakeCWUsart(has_200_buf=has_200_buf)
        self.disconnected = False
        self.fail_on_dis: Exception | None = None

    def _get_usart(self) -> _FakeCWUsart:
        return self.usart

    def dis(self) -> None:
        if self.fail_on_dis is not None:
            raise self.fail_on_dis
        self.disconnected = True


class TestCWLiteSerialContract(SerialInterfaceContractTests):
    """Run :class:`SerialInterfaceContractTests` against :class:`CWLiteSerial`."""

    @pytest.fixture(params=[True, False], ids=["rx_thread", "polling"])
    def serial_interface(
        self, request: pytest.FixtureRequest
    ) -> Iterator[CWLiteSerial]:
        """Yield a ``CWLiteSerial`` instance backed by a fake scope."""
        scope = _FakeCWScope()
        iface = CWLiteSerial(scope, use_rx_thread=bool(request.param), read_timeout=0.5)
        yield iface
        if iface.is_connected:
            iface.disconnect()

    @pytest.fixture
    def inject_rx(self, serial_interface: CWLiteSerial) -> Callable[[bytes], None]:
        """Return callback pushing inbound bytes into the fake USART RX buffer."""
        scope = serial_interface.port
        assert isinstance(scope, _FakeCWScope)

        def _push(data: bytes) -> None:
            with scope.usart.lock:
                scope.usart.rx_buf.extend(data)

        return _push

    @pytest.fixture
    def read_tx(self, serial_interface: CWLiteSerial) -> Callable[[], bytes]:
        """Return callback returning bytes written to the fake USART TX buffer."""
        scope = serial_interface.port
        assert isinstance(scope, _FakeCWScope)
        return lambda: bytes(scope.usart.tx_buf)


class TestCWLiteSerialSpecifics:
    """Unit tests for ChipWhisperer-specific options, errors, and lazy import."""

    def test_constructor_validation(self) -> None:
        """Verify parity, bytesize, and buffer-size validation."""
        scope = _FakeCWScope()
        with pytest.raises(ValueError, match="parity"):
            CWLiteSerial(scope, parity="M")
        with pytest.raises(ValueError, match="8 data bits"):
            CWLiteSerial(scope, bytesize=7)
        with pytest.raises(ValueError, match="limited to 200"):
            CWLiteSerial(scope, buf_size=201)

    def test_init_configures_usart_and_checks_firmware_buffer_feature(self) -> None:
        """Verify ``connect()`` configures USART, auto-detects, and rejects >128."""
        scope = _FakeCWScope(has_200_buf=True)
        iface = CWLiteSerial(
            scope, baudrate=115200, parity="E", stopbits=2, use_rx_thread=False
        )
        # Before connect, default buf_size=None reports conservative legacy size (128).
        assert iface.hardware_rx_buffer_size == 128
        with iface:
            assert iface.hardware_rx_buffer_size == 200
            assert scope.usart.init_calls == [
                {"baud": 115200, "stopbits": 2, "parity": "even"}
            ]
        assert iface.hardware_rx_buffer_size == 128
        assert scope.disconnected is False

        legacy_scope = _FakeCWScope(has_200_buf=False)
        # Default buf_size=None auto-detects 128 on legacy firmware without failing.
        auto_legacy = CWLiteSerial(legacy_scope, use_rx_thread=False)
        with auto_legacy:
            assert auto_legacy.is_connected is True
            assert auto_legacy.hardware_rx_buffer_size == 128

        legacy_set = CWLiteSerial(legacy_scope, buf_size=200, use_rx_thread=False)
        with pytest.raises(ValueError, match="SERIAL_200_BUFFER"):
            legacy_set.connect()

        ok_legacy = CWLiteSerial(legacy_scope, buf_size=128, use_rx_thread=False)
        assert ok_legacy.hardware_rx_buffer_size == 128
        with ok_legacy:
            assert ok_legacy.is_connected is True

    def test_lazy_scope_import_missing_and_owned_cleanup(self) -> None:
        """Verify ``scope=None`` lazily imports ``chipwhisperer`` and closes on exit."""
        iface = CWLiteSerial(use_rx_thread=False)
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            side_effect=ImportError("No module named 'chipwhisperer'"),
        ):
            with pytest.raises(ImportError, match="faultsmith\\[chipwhisperer\\]"):
                iface.connect()

        fake_scope = _FakeCWScope()
        fake_cw = types.SimpleNamespace(scope=lambda: fake_scope)
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            return_value=fake_cw,
        ):
            with iface:
                assert iface.is_connected is True
        assert fake_scope.disconnected is True

    def test_overrun_warning_and_flow_control_properties(
        self, fs_logs: LogCapture
    ) -> None:
        """Verify SAM3U buffer overrun warning and ``xonxoff``/``currently_xoff``."""
        scope = _FakeCWScope()
        iface = CWLiteSerial(scope, buf_size=10, use_rx_thread=False)
        with pytest.raises(NotConnectedError):
            _ = iface.xonxoff
        with pytest.raises(NotConnectedError):
            _ = iface.currently_xoff

        with iface:
            scope.usart.rx_buf.extend(b"123456789")
            assert iface.in_waiting == 9
            assert iface.in_waiting == 9  # repeated poll must not re-warn
            assert iface.xonxoff is False
            iface.xonxoff = True
            assert iface.xonxoff is True
            scope.usart._currently_xoff = True
            assert iface.currently_xoff is True

            # Flushing resets the edge trigger so a new episode warns again.
            iface.flush_input()
            scope.usart.rx_buf.extend(b"123456789")
            assert iface.in_waiting == 9

        overrun_warnings = [
            rec
            for rec in fs_logs.records
            if rec.levelno == logging.WARNING and "overrun" in str(rec.msg).lower()
        ]
        assert len(overrun_warnings) == 2

    def test_backend_exceptions_wrap_into_serial_error(self) -> None:
        """Verify USART/scope errors translate cleanly into ``SerialError``."""
        scope = _FakeCWScope()
        iface = CWLiteSerial(scope, use_rx_thread=False)
        with iface:
            scope.usart.fail_on_op = RuntimeError("usb stall")
            with pytest.raises(SerialError):
                _ = iface.in_waiting
            with pytest.raises(SerialError):
                _ = iface.out_waiting
            with pytest.raises(SerialError):
                iface.write(b"abc")
            with pytest.raises(SerialError):
                iface.flush_input()
            with pytest.raises(SerialError):
                _ = iface.xonxoff
            with pytest.raises(SerialError):
                iface.xonxoff = True
            with pytest.raises(SerialError):
                _ = iface.currently_xoff
            scope.usart.fail_on_op = None

        scope.usart.fail_on_op = RuntimeError("init fail")
        with pytest.raises(SerialError, match="Failed to initialize"):
            iface.connect()

        # Verify disconnected require_usart and owned-scope error/cleanup paths
        with pytest.raises(SerialError, match="not connected"):
            iface._require_usart()

        owned_set = CWLiteSerial(use_rx_thread=False)
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            return_value=types.SimpleNamespace(
                scope=lambda: (_ for _ in ()).throw(RuntimeError("no usb"))
            ),
        ):
            with pytest.raises(SerialError, match="Failed to open ChipWhisperer scope"):
                owned_set.connect()

        bad_fw_scope = _FakeCWScope(has_200_buf=False)
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            return_value=types.SimpleNamespace(scope=lambda: bad_fw_scope),
        ):
            with pytest.raises(ValueError, match="SERIAL_200_BUFFER"):
                CWLiteSerial(buf_size=200, use_rx_thread=False).connect()
        assert bad_fw_scope.disconnected is True

        init_fail_scope = _FakeCWScope()
        init_fail_scope.usart.fail_on_op = RuntimeError("boom")
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            return_value=types.SimpleNamespace(scope=lambda: init_fail_scope),
        ):
            with pytest.raises(SerialError, match="Failed to initialize"):
                CWLiteSerial(use_rx_thread=False).connect()
        assert init_fail_scope.disconnected is True

        dis_fail_scope = _FakeCWScope()
        with patch(
            "faultsmith.drivers.communication.serial.cwlite.importlib.import_module",
            return_value=types.SimpleNamespace(scope=lambda: dis_fail_scope),
        ):
            owned_set.connect()
            dis_fail_scope.fail_on_dis = RuntimeError("dis fail")
            with pytest.raises(SerialError, match="Failed to disconnect"):
                owned_set.disconnect()

        # Verify empty _hardware_read, read error, and flush_output connected check
        with CWLiteSerial(_FakeCWScope(), use_rx_thread=False) as ok_set:
            assert ok_set._hardware_read() == b""
            ok_set.flush_output()
            fake_scope = ok_set.port
            assert isinstance(fake_scope, _FakeCWScope)
            with patch.object(
                fake_scope.usart,
                "read",
                side_effect=RuntimeError("read boom"),
            ):
                fake_scope.usart.rx_buf.extend(b"12")
                with pytest.raises(SerialError, match="USART read failed"):
                    ok_set._hardware_read(2, timeout=0.05)
