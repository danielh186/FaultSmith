# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.serial.serial_base`."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, override

import pytest

from faultsmith.core import error_origin
from faultsmith.drivers.communication.serial import SerialError, SerialInterface
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.log import fmt
from faultsmith.log.testing import LogCapture
from tests.contracts.serial_contract import SerialInterfaceContractTests


class _FakeSerial(SerialInterface):
    """In-memory fake :class:`SerialInterface` for deterministic unit tests."""

    def __init__(self, port: Any = "/dev/ttyFAKE0", **kwargs: Any) -> None:
        super().__init__(port, **kwargs)
        self.hw_open = False
        self.rx_buf = bytearray()
        self.tx_buf = bytearray()
        self.hw_lock = threading.Lock()
        self.pending_tx_bytes = 0
        self.fail_on_read: Exception | None = None
        self.fail_on_write: Exception | None = None
        self.rx_buffer_capacity = 64

    def push_rx(self, data: bytes) -> None:
        """Stage inbound bytes into the fake hardware RX buffer."""
        with self.hw_lock:
            self.rx_buf.extend(data)

    @override
    def _hardware_connect(self) -> None:
        self.hw_open = True

    @override
    def _hardware_disconnect(self) -> None:
        self.hw_open = False

    @override
    def _hardware_is_connected(self) -> bool:
        return self.hw_open

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        if self.fail_on_read is not None:
            raise self.fail_on_read
        with self.hw_lock:
            take = len(self.rx_buf) if num is None else min(num, len(self.rx_buf))
            chunk = bytes(self.rx_buf[:take])
            del self.rx_buf[:take]
            return chunk

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        if self.fail_on_write is not None:
            raise self.fail_on_write
        with self.hw_lock:
            self.tx_buf.extend(data)
        return len(data)

    @override
    def _hardware_in_waiting(self) -> int:
        if self.fail_on_read is not None:
            raise self.fail_on_read
        with self.hw_lock:
            return len(self.rx_buf)

    @override
    def _hardware_out_waiting(self) -> int:
        return self.pending_tx_bytes

    @property
    @override
    def hardware_rx_buffer_size(self) -> int:
        if self.rx_buffer_capacity < 0:
            return super().hardware_rx_buffer_size
        return self.rx_buffer_capacity

    @override
    def _hardware_flush_input(self) -> None:
        with self.hw_lock:
            self.rx_buf.clear()

    @override
    def _hardware_flush_output(self) -> None:
        with self.hw_lock:
            self.tx_buf.clear()
            self.pending_tx_bytes = 0


class TestSerialInterfaceContract(SerialInterfaceContractTests):
    """Run :class:`SerialInterfaceContractTests` against the fake transport."""

    @pytest.fixture(params=[True, False], ids=["rx_thread", "polling"])
    def serial_interface(self, request: pytest.FixtureRequest) -> Iterator[_FakeSerial]:
        """Yield a fake serial interface in both RX-thread and polling modes."""
        iface = _FakeSerial(use_rx_thread=bool(request.param), read_timeout=0.5)
        yield iface
        if iface.is_connected:
            iface.disconnect()

    @pytest.fixture
    def inject_rx(self, serial_interface: _FakeSerial) -> Callable[[bytes], None]:
        """Return callback pushing bytes into fake RX hardware buffer."""
        return serial_interface.push_rx

    @pytest.fixture
    def read_tx(self, serial_interface: _FakeSerial) -> Callable[[], bytes]:
        """Return callback reading transmitted bytes from fake TX hardware buffer."""
        return lambda: bytes(serial_interface.tx_buf)


class TestSerialInterfaceConfiguration:
    """Tests for constructor validation and configuration properties."""

    def test_properties_expose_configured_values(self) -> None:
        """Verify read-only configuration properties reflect constructor args."""
        iface = _FakeSerial(
            Path("/dev/ttyUSB0"),
            baudrate=9600,
            parity="E",
            stopbits=1.5,
            bytesize=7,
            read_timeout=0.25,
            write_timeout=0.5,
            use_rx_thread=False,
            rx_queue_size=128,
            overflow_strategy="wrap",
            encoding="ascii",
        )
        assert iface.port == Path("/dev/ttyUSB0")
        assert iface.baudrate == 9600
        assert iface.parity == "E"
        assert iface.stopbits == 1.5
        assert iface.bytesize == 7
        assert iface.read_timeout == 0.25
        assert iface.write_timeout == 0.5
        assert iface.use_rx_thread is False
        assert iface.rx_queue_size == 128
        assert iface.overflow_strategy == "wrap"
        assert iface.encoding == "ascii"
        assert iface.hardware_rx_buffer_size == 64

    def test_usb_port_sets_instance_id_and_default_rx_buffer_raises(self) -> None:
        """Verify USBPort sets logger source label and base buffer size raises."""
        port = USBPort("3-1.4")
        iface = _FakeSerial(port, use_rx_thread=False)
        iface.rx_buffer_capacity = -1
        assert iface._logger.source == "_FakeSerial(3-1.4)"
        with pytest.raises(NotImplementedError):
            _ = iface.hardware_rx_buffer_size

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"baudrate": 0},
            {"baudrate": -115200},
            {"parity": "X"},
            {"stopbits": 3},
            {"stopbits": True},
            {"bytesize": 9},
            {"bytesize": True},
            {"read_timeout": 0.0},
            {"read_timeout": -1.0},
            {"read_timeout": math.nan},
            {"write_timeout": math.inf},
            {"rx_queue_size": 0},
            {"overflow_strategy": "drop"},
            {"encoding": "not-a-real-encoding"},
        ],
    )
    def test_invalid_constructor_arguments_raise_value_error(
        self, kwargs: dict[str, Any]
    ) -> None:
        """Verify invalid configuration parameters fail fast with ``ValueError``.

        Args:
            kwargs: Invalid keyword overrides for :class:`_FakeSerial`.
        """
        with pytest.raises(ValueError):
            _FakeSerial(**kwargs)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"baudrate": True},
            {"read_timeout": True},
            {"write_timeout": True},
            {"rx_queue_size": True},
        ],
    )
    def test_boolean_numeric_constructor_arguments_raise_type_error(
        self, kwargs: dict[str, Any]
    ) -> None:
        """Verify boolean numeric configuration parameters raise ``TypeError``.

        Args:
            kwargs: Boolean keyword overrides for :class:`_FakeSerial`.
        """
        with pytest.raises(TypeError):
            _FakeSerial(**kwargs)


class TestSerialInterfaceIOAndThreading:
    """Tests for I/O paths, RX threading, overflow policies, and logging."""

    def test_disconnect_stops_rx_thread_quickly(self) -> None:
        """Verify ``disconnect`` wakes and joins the RX thread without hanging."""
        with _FakeSerial(use_rx_thread=True) as iface:
            assert iface._rx_thread is not None
            assert iface._rx_thread.is_alive()
            t0 = time.monotonic()
            iface.disconnect()
            elapsed = time.monotonic() - t0
            assert elapsed < 0.5
            assert iface._rx_thread is None

    def test_overflow_wrap_overwrites_oldest_bytes_and_logs_warning(
        self, fs_logs: LogCapture
    ) -> None:
        """Verify ``"wrap"`` keeps latest bytes and emits a warning on overflow.

        Args:
            fs_logs: Structured log capture fixture.
        """
        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=4, overflow_strategy="wrap"
        ) as iface:
            iface.push_rx(b"123456")
            assert iface._read_to_queue() == 6
            assert iface.read_bytes(4, timeout=0.1) == b"3456"
        assert any(
            rec.levelno == logging.WARNING and "overflow" in str(rec.msg)
            for rec in fs_logs.records
        )

    def test_overflow_block_leaves_excess_in_hardware_until_drained(self) -> None:
        """Verify ``"block"`` limits software queue reads to available capacity."""
        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=4, overflow_strategy="block"
        ) as iface:
            iface.push_rx(b"ABCDEF")
            assert iface.read_bytes(6, timeout=0.1) == b"ABCDEF"

    def test_overflow_error_raises_buffer_error(self) -> None:
        """Verify ``"error"`` raises ``BufferError`` once full and recovers."""
        with _FakeSerial(
            use_rx_thread=True, rx_queue_size=3, overflow_strategy="error"
        ) as iface:
            iface.push_rx(b"12345")
            deadline = time.monotonic() + 0.5
            while iface._rx_error is None and time.monotonic() < deadline:
                time.sleep(0.005)
            assert isinstance(iface._rx_error, BufferError)
            # Buffered bytes remain readable before the stored BufferError surfaces.
            assert iface.read_bytes(3, timeout=0.5) == b"123"
            with pytest.raises(BufferError) as exc_info:
                iface.read_bytes(1, timeout=0.5)
            assert error_origin(exc_info.value) is iface
            assert iface._rx_thread is not None
            assert iface._rx_thread.is_alive()

            # Recovery via flush_input(): RX thread resumes harvesting new bytes.
            iface.flush_input()
            iface.push_rx(b"OK")
            assert iface.read_bytes(2, timeout=0.5) == b"OK"

        # Recovery without flush_input(): draining frees space, popping error wakes RX.
        with _FakeSerial(
            use_rx_thread=True, rx_queue_size=4, overflow_strategy="error"
        ) as iface:
            iface.push_rx(b"ABCD")
            assert iface.peek_bytes(4, timeout=0.5) == b"ABCD"
            iface.push_rx(b"EFG")  # queue is full -> triggers BufferError
            deadline = time.monotonic() + 0.5
            while iface._rx_error is None and time.monotonic() < deadline:
                time.sleep(0.005)
            assert isinstance(iface._rx_error, BufferError)

            assert iface.read_bytes(4, timeout=0.5) == b"ABCD"
            with pytest.raises(BufferError):
                iface.read_bytes(1, timeout=0.5)
            # Queue now has 4 free slots, so RX thread harvests the pending 3 bytes.
            assert iface.read_bytes(3, timeout=0.5) == b"EFG"

    def test_background_rx_error_propagates_after_draining_queue(self) -> None:
        """Verify background hardware errors surface on subsequent reads."""
        with _FakeSerial(use_rx_thread=True) as iface:
            iface.push_rx(b"OK")
            assert iface.read_bytes(2, timeout=0.5) == b"OK"
            iface.fail_on_read = SerialError("USB disconnected")
            with pytest.raises(SerialError, match="USB disconnected") as exc_info:
                iface.read_bytes(1, timeout=0.5)
            assert error_origin(exc_info.value) is iface

        # Cover _rx_error surfacing in peek_bytes, read_until, and partial reads
        with _FakeSerial(use_rx_thread=False) as iface:
            iface._rx_error = SerialError("delayed error")
            with pytest.raises(SerialError, match="delayed error"):
                iface.peek_bytes(1, timeout=0.02)

            iface.push_rx(b"AB")
            iface._rx_error = SerialError("partial error")
            assert iface.read_bytes(5, timeout=0.02) == b"AB"
            with pytest.raises(SerialError, match="partial error"):
                iface.read_bytes(1, timeout=0.02)

            iface._rx_error = SerialError("until error")
            with pytest.raises(SerialError, match="until error"):
                iface.read_until(b"\n", timeout=0.02)

        # Cover __exit__ when already disconnected and polling error strategy
        dis_set = _FakeSerial(use_rx_thread=False)
        with dis_set:
            dis_set.disconnect()
        assert dis_set.is_connected is False

        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=2, overflow_strategy="error"
        ) as err_set:
            err_set.push_rx(b"1234")
            assert err_set._read_to_queue() == 2  # fills queue to capacity
            with pytest.raises(BufferError):
                err_set._read_to_queue()  # queue is now full with excess pending

    def test_polling_mode_large_backlog_and_wrap_peek(self) -> None:
        """Verify polling drains large ``error`` backlogs and wraps on ``peek``."""
        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=4, overflow_strategy="error"
        ) as iface:
            iface.push_rx(b"0123456789")
            assert iface.peek_bytes(2, timeout=0.05) == b"01"
            assert iface.read_bytes(timeout=0.05) == b"0123456789"

            iface.push_rx(b"ABCDEFGHI!")
            assert iface.read_until(b"!", timeout=0.05) == b"ABCDEFGHI!"

            # SerialError on a later polling pass preserves already-read bytes.
            orig_read = iface._hardware_read
            calls = 0

            def _read_then_fail(num: int | None = None, timeout: float = 0.0) -> bytes:
                nonlocal calls
                calls += 1
                if calls > 1:
                    raise SerialError("link lost")
                return orig_read(num=num, timeout=timeout)

            iface._hardware_read = _read_then_fail  # type: ignore[method-assign] - inject mid-read SerialError in test
            iface.push_rx(b"AB")
            timer = threading.Timer(0.01, iface.push_rx, args=(b"CD",))
            timer.start()
            try:
                assert iface.read_bytes(4, timeout=0.1) == b"AB"
            finally:
                timer.join()
            with pytest.raises(SerialError, match="link lost"):
                iface.read_bytes(1, timeout=0.05)

        # Under "wrap", polling peek_bytes on a full queue still wraps to newest bytes.
        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=4, overflow_strategy="wrap"
        ) as wrap_iface:
            wrap_iface.push_rx(b"1234")
            assert wrap_iface.peek_bytes(timeout=0.05) == b"1234"
            wrap_iface.push_rx(b"56")
            assert wrap_iface.peek_bytes(timeout=0.05) == b"3456"

    def test_write_and_read_emit_tx_rx_structured_logs(
        self, fs_logs: LogCapture, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Verify wire traffic logs ``fmt.Tx`` and ``fmt.Rx`` at ``DEBUG``.

        Args:
            fs_logs: Structured log capture fixture.
            caplog: Pytest log capture fixture for test-module logger level.
        """
        caplog.set_level(logging.DEBUG)
        with _FakeSerial(use_rx_thread=False) as iface:
            iface.write_line("IDN?")
            iface.push_rx(b"DEV1\n")
            assert iface.read(timeout=0.05) == "DEV1\n"

        tx_msgs = [r.msg for r in fs_logs.records if isinstance(r.msg, fmt.Tx)]
        rx_msgs = [r.msg for r in fs_logs.records if isinstance(r.msg, fmt.Rx)]
        assert len(tx_msgs) == 1
        assert tx_msgs[0].data == b"IDN?\n"
        assert len(rx_msgs) == 1
        assert rx_msgs[0].data == b"DEV1\n"

    def test_write_no_wait_and_tx_drain_timeout(self) -> None:
        """Verify ``wait=False``, drain timeout, zero timeout, and short writes."""
        with _FakeSerial(use_rx_thread=False) as iface:
            iface.pending_tx_bytes = 5
            assert iface.write(b"HELLO", wait=False) == 5
            with pytest.raises(TimeoutError, match="pending in TX buffer"):
                iface.write(b"HELLO", wait=True, timeout=0.02)
            assert iface.write(b"") == 0

            with pytest.raises(ValueError, match="timeout"):
                iface.write(b"HELLO", wait=False, timeout=0.0)

            iface._hardware_write = lambda data, timeout=0.0: len(data) - 1  # type: ignore[method-assign] - simulate short write in test
            with pytest.raises(TimeoutError, match="Short serial write"):
                iface.write(b"HELLO", wait=False, timeout=0.1)

    def test_read_until_supports_sequences_predicates_and_list(self) -> None:
        """Verify ``read_until`` stops cleanly at matching delimiter or predicate."""
        with _FakeSerial(use_rx_thread=False) as iface:
            iface.push_rx(b"HDR:PAYLOAD;TAIL")
            assert iface.read_until(b";", timeout=0.1) == b"HDR:PAYLOAD;"
            assert (
                iface.read_until([b"NOPE", lambda buf: len(buf) == 4], timeout=0.1)
                == b"TAIL"
            )

    def test_read_until_timeout_and_validation(self) -> None:
        """Verify ``read_until`` preserves unmatched bytes on timeout/error."""
        with _FakeSerial(use_rx_thread=False) as iface:
            iface.push_rx(b"PARTIAL")
            with pytest.raises(TimeoutError, match="PARTIAL"):
                iface.read_until(b"\n", timeout=0.02)
            # Unmatched bytes stay buffered so a follow-up read completes the frame.
            iface.push_rx(b"\n")
            assert iface.read_until(b"\n", timeout=0.05) == b"PARTIAL\n"

            # Background RX error also restores unmatched bytes.
            iface.push_rx(b"HEAD")
            iface._rx_error = SerialError("rx fault")
            with pytest.raises(SerialError, match="rx fault"):
                iface.read_until(b"\n", timeout=0.02)
            assert iface.read_bytes(timeout=0.0) == b"HEAD"

            with pytest.raises(ValueError):
                iface.read_until([], timeout=0.02)
            with pytest.raises(ValueError):
                iface.read_until(b"", timeout=0.02)

        # Under "wrap", restoring more bytes than rx_queue_size retains the newest.
        with _FakeSerial(
            use_rx_thread=False, rx_queue_size=4, overflow_strategy="wrap"
        ) as wrap_iface:
            wrap_iface.push_rx(b"ABC")
            timer = threading.Timer(0.01, wrap_iface.push_rx, args=(b"DEF",))
            timer.start()
            try:
                with pytest.raises(TimeoutError, match="ABCDEF"):
                    wrap_iface.read_until(b"\n", timeout=0.05)
            finally:
                timer.join()
            assert wrap_iface.read_bytes(timeout=0.0) == b"CDEF"

    def test_read_and_peek_edge_cases(self) -> None:
        """Verify zero-count reads/peeks, ``num=None``, and bad ``num`` validation."""
        with _FakeSerial(use_rx_thread=False) as iface:
            assert iface.read_bytes(0) == b""
            assert iface.peek_bytes(0) == b""
            iface.push_rx(b"XYZ")
            assert iface.peek_bytes(timeout=0.5) == b"XYZ"
            assert iface.read_bytes(timeout=0.0) == b"XYZ"
            assert iface.peek_bytes(timeout=0.01) == b""
            with pytest.raises(ValueError):
                iface.read_bytes(-1)
            with pytest.raises(ValueError):
                iface.peek_bytes(-1)
            with pytest.raises(TypeError):
                iface.read_bytes(True)
            with pytest.raises(TypeError):
                iface.peek_bytes(True)

    def test_buffer_counters_and_flush_output(self) -> None:
        """Verify ``in_waiting``, ``out_waiting``, ``rx_queue_waiting``, and flush."""
        with _FakeSerial(use_rx_thread=False) as iface:
            iface.push_rx(b"123")
            assert iface.in_waiting == 3
            assert iface.rx_queue_waiting == 0
            iface._read_to_queue(2)
            assert iface.rx_queue_waiting == 2
            assert iface.in_waiting == 3
            iface.pending_tx_bytes = 2
            assert iface.out_waiting == 2
            iface.flush_output()
            assert iface.out_waiting == 0

    def test_rx_thread_stops_when_hardware_disconnects(self) -> None:
        """Verify RX thread exits if hardware link drops unexpectedly."""
        with _FakeSerial(use_rx_thread=True) as iface:
            iface.hw_open = False
            assert iface._rx_thread is not None
            iface._rx_thread.join(timeout=0.5)
            assert not iface._rx_thread.is_alive()
            assert iface.is_connected is False
