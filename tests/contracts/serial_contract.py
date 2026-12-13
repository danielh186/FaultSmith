# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for :class:`SerialInterface` implementations."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import pytest

from faultsmith.core import NotConnectedError
from faultsmith.drivers.communication.serial.serial_base import SerialInterface


class SerialInterfaceContractTests:
    """Contract suite that every :class:`SerialInterface` implementation must pass.

    Subclasses must provide:

    * ``serial_interface``: A disconnected :class:`SerialInterface` fixture.
    * ``inject_rx``: A callable ``(data: bytes) -> None`` that stages inbound
      bytes in the backing fake hardware buffer.
    * ``read_tx``: A callable ``() -> bytes`` returning all bytes written to the
      backing fake hardware so far.
    """

    def test_disconnected_operations_raise_not_connected(
        self, serial_interface: SerialInterface
    ) -> None:
        """Verify I/O and buffer properties reject calls before ``connect()``.

        Args:
            serial_interface: Disconnected serial interface under test.
        """
        assert serial_interface.is_connected is False
        with pytest.raises(NotConnectedError):
            serial_interface.write(b"AT")
        with pytest.raises(NotConnectedError):
            serial_interface.read_bytes(1, timeout=0.01)
        with pytest.raises(NotConnectedError):
            serial_interface.peek_bytes(1, timeout=0.01)
        with pytest.raises(NotConnectedError):
            serial_interface.read_until(b"\n", timeout=0.01)
        with pytest.raises(NotConnectedError):
            serial_interface.flush_input()
        with pytest.raises(NotConnectedError):
            serial_interface.flush_output()
        with pytest.raises(NotConnectedError):
            _ = serial_interface.in_waiting
        with pytest.raises(NotConnectedError):
            _ = serial_interface.out_waiting
        with pytest.raises(NotConnectedError):
            _ = serial_interface.rx_queue_waiting

    def test_is_connected_is_read_only(self, serial_interface: SerialInterface) -> None:
        """Verify ``is_connected`` cannot be assigned directly.

        Args:
            serial_interface: Serial interface under test.
        """
        target: Any = serial_interface
        with pytest.raises(AttributeError):
            target.is_connected = True

    def test_context_manager_connects_and_disconnects(
        self, serial_interface: SerialInterface
    ) -> None:
        """Verify ``with`` enters connected and disconnects cleanly on exit.

        Args:
            serial_interface: Disconnected serial interface under test.
        """
        with serial_interface as iface:
            assert iface is serial_interface
            assert iface.is_connected is True
        assert serial_interface.is_connected is False

    def test_connect_and_disconnect_are_idempotent(
        self, serial_interface: SerialInterface
    ) -> None:
        """Verify repeated ``connect()`` and ``disconnect()`` calls are safe.

        Args:
            serial_interface: Disconnected serial interface under test.
        """
        serial_interface.connect()
        serial_interface.connect()
        assert serial_interface.is_connected is True
        serial_interface.disconnect()
        serial_interface.disconnect()
        assert serial_interface.is_connected is False

    def test_write_and_read_roundtrip(
        self,
        serial_interface: SerialInterface,
        inject_rx: Callable[[bytes], None],
        read_tx: Callable[[], bytes],
    ) -> None:
        """Verify writing and reading bytes over an active connection.

        Args:
            serial_interface: Disconnected serial interface under test.
            inject_rx: Callback pushing inbound bytes into the fake hardware.
            read_tx: Callback returning bytes transmitted to fake hardware.
        """
        with serial_interface as iface:
            written = iface.write("PING")
            assert written == 4
            assert read_tx() == b"PING"

            inject_rx(b"PONG\n")
            assert iface.read_line(timeout=0.5) == b"PONG\n"

    def test_peek_does_not_consume_bytes(
        self,
        serial_interface: SerialInterface,
        inject_rx: Callable[[bytes], None],
    ) -> None:
        """Verify ``peek_bytes`` leaves bytes available for ``read_bytes``.

        Args:
            serial_interface: Disconnected serial interface under test.
            inject_rx: Callback pushing inbound bytes into the fake hardware.
        """
        with serial_interface as iface:
            inject_rx(b"ABCD")
            assert iface.peek_bytes(2, timeout=0.5) == b"AB"
            assert iface.peek(timeout=0.5).startswith("AB")
            assert iface.read_bytes(4, timeout=0.5) == b"ABCD"

    def test_flush_input_discards_buffered_bytes(
        self,
        serial_interface: SerialInterface,
        inject_rx: Callable[[bytes], None],
    ) -> None:
        """Verify ``flush_input`` clears both software and hardware RX data.

        Args:
            serial_interface: Disconnected serial interface under test.
            inject_rx: Callback pushing inbound bytes into the fake hardware.
        """
        with serial_interface as iface:
            inject_rx(b"STALE")
            assert iface.peek_bytes(5, timeout=0.5) == b"STALE"
            iface.flush_input()
            assert iface.read_bytes(timeout=0.02) == b""

    @pytest.mark.parametrize("bad_timeout", [-0.1, math.nan, math.inf, -math.inf])
    def test_invalid_timeouts_raise_value_error(
        self, serial_interface: SerialInterface, bad_timeout: float
    ) -> None:
        """Verify negative or non-finite timeouts raise ``ValueError``.

        Args:
            serial_interface: Disconnected serial interface under test.
            bad_timeout: Invalid timeout value to test.
        """
        with serial_interface as iface:
            with pytest.raises(ValueError, match="timeout"):
                iface.read_bytes(1, timeout=bad_timeout)
            with pytest.raises(ValueError, match="timeout"):
                iface.peek_bytes(1, timeout=bad_timeout)
            with pytest.raises(ValueError, match="timeout"):
                iface.write(b"x", timeout=bad_timeout)
            with pytest.raises(ValueError, match="timeout"):
                iface.read_until(b"\n", timeout=bad_timeout)

    def test_boolean_timeout_raises_type_error(
        self, serial_interface: SerialInterface
    ) -> None:
        """Verify boolean timeouts are rejected with ``TypeError``.

        Args:
            serial_interface: Disconnected serial interface under test.
        """
        bad_timeout: Any = True
        with serial_interface as iface:
            with pytest.raises(TypeError, match="timeout"):
                iface.read_bytes(1, timeout=bad_timeout)
            with pytest.raises(TypeError, match="timeout"):
                iface.peek_bytes(1, timeout=bad_timeout)
            with pytest.raises(TypeError, match="timeout"):
                iface.write(b"x", timeout=bad_timeout)
            with pytest.raises(TypeError, match="timeout"):
                iface.read_until(b"\n", timeout=bad_timeout)
