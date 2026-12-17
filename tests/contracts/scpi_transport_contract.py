# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for :class:`SCPITransport` implementations."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import pytest

from faultsmith.core import NotConnectedError
from faultsmith.drivers.communication.scpi import (
    SCPIError,
    SCPITransport,
    encode_binary_block,
)


class SCPITransportContractTests:
    """Contract suite that every :class:`SCPITransport` implementation must pass.

    Subclasses must provide three fixtures:

    * ``scpi_transport``: A disconnected :class:`SCPITransport` instance.
    * ``stage_rx``: Callable ``(data: bytes) -> None`` that makes bytes
      available from the simulated instrument.
    * ``drain_tx``: Callable ``() -> bytes`` returning all bytes transmitted to
      the simulated instrument so far.
    """

    def test_disconnected_operations_raise_not_connected(
        self, scpi_transport: SCPITransport
    ) -> None:
        """Verify I/O methods reject calls before ``connect()``.

        Args:
            scpi_transport: Disconnected transport under test.
        """
        assert scpi_transport.is_connected is False
        with pytest.raises(NotConnectedError):
            scpi_transport.write_raw(b"*IDN?\n")
        with pytest.raises(NotConnectedError):
            scpi_transport.read_line(timeout=0.05)
        with pytest.raises(NotConnectedError):
            scpi_transport.read_exact(1, timeout=0.05)
        with pytest.raises(NotConnectedError):
            scpi_transport.read_binary_block(timeout=0.05)
        with pytest.raises(NotConnectedError):
            scpi_transport.clear()

    def test_is_connected_is_read_only(self, scpi_transport: SCPITransport) -> None:
        """Verify ``is_connected`` cannot be assigned directly.

        Args:
            scpi_transport: Transport under test.
        """
        target: Any = scpi_transport
        with pytest.raises(AttributeError):
            target.is_connected = True

    def test_context_manager_connects_and_disconnects(
        self, scpi_transport: SCPITransport
    ) -> None:
        """Verify ``with`` enters connected and disconnects cleanly on exit.

        Args:
            scpi_transport: Disconnected transport under test.
        """
        with scpi_transport as active:
            assert active is scpi_transport
            assert active.is_connected is True
        assert scpi_transport.is_connected is False

    def test_connect_and_disconnect_are_idempotent(
        self, scpi_transport: SCPITransport
    ) -> None:
        """Verify repeated ``connect()`` and ``disconnect()`` calls are safe.

        Args:
            scpi_transport: Disconnected transport under test.
        """
        scpi_transport.connect()
        scpi_transport.connect()
        assert scpi_transport.is_connected is True
        scpi_transport.disconnect()
        scpi_transport.disconnect()
        assert scpi_transport.is_connected is False

    @pytest.mark.parametrize("bad_timeout", [0.0, -1.0, math.nan, math.inf])
    def test_timeout_validation(
        self, scpi_transport: SCPITransport, bad_timeout: float
    ) -> None:
        """Verify invalid timeout values are rejected.

        Args:
            scpi_transport: Transport under test.
            bad_timeout: Invalid timeout value to test.
        """
        with pytest.raises(ValueError):
            scpi_transport.timeout = bad_timeout

    def test_write_and_read_line_roundtrip(
        self,
        scpi_transport: SCPITransport,
        stage_rx: Callable[[bytes], None],
        drain_tx: Callable[[], bytes],
    ) -> None:
        """Verify ``write_raw`` and ``read_line`` roundtrip cleanly.

        Args:
            scpi_transport: Disconnected transport under test.
            stage_rx: Helper to inject inbound instrument bytes.
            drain_tx: Helper to retrieve transmitted bytes.
        """
        with scpi_transport:
            stage_rx(b"RIGOL,DHO924,SN1,00.01\n")
            scpi_transport.write_raw(b"*IDN?\n")
            reply = scpi_transport.read_line(timeout=1.0)
            assert reply == b"RIGOL,DHO924,SN1,00.01"
            assert drain_tx() == b"*IDN?\n"

    def test_read_line_custom_terminator(
        self,
        scpi_transport: SCPITransport,
        stage_rx: Callable[[bytes], None],
    ) -> None:
        r"""Verify ``read_line`` respects custom terminators such as ``\r\n``.

        Args:
            scpi_transport: Disconnected transport under test.
            stage_rx: Helper to inject inbound instrument bytes.
        """
        with scpi_transport:
            stage_rx(b"OK\r\nNEXT\r\n")
            assert scpi_transport.read_line(terminator=b"\r\n", timeout=1.0) == b"OK"
            assert scpi_transport.read_line(terminator=b"\r\n", timeout=1.0) == b"NEXT"

    def test_input_validation_when_connected(
        self, scpi_transport: SCPITransport
    ) -> None:
        """Verify empty writes, empty terminators, and negative sizes raise ValueError.

        Args:
            scpi_transport: Disconnected transport under test.
        """
        with scpi_transport:
            with pytest.raises(ValueError):
                scpi_transport.write_raw(b"")
            with pytest.raises(ValueError):
                scpi_transport.read_line(terminator=b"")
            with pytest.raises(ValueError):
                scpi_transport.read_exact(-1)
            assert scpi_transport.read_exact(0) == b""

    def test_read_exact_and_binary_block_with_embedded_newlines(
        self,
        scpi_transport: SCPITransport,
        stage_rx: Callable[[bytes], None],
    ) -> None:
        """Verify binary blocks preserve embedded newlines and trailing bytes.

        Args:
            scpi_transport: Disconnected transport under test.
            stage_rx: Helper to inject inbound instrument bytes.
        """
        payload = b"\x00\n\r\n\xffhello\nworld"
        framed = encode_binary_block(payload) + b"\n"
        with scpi_transport:
            stage_rx(framed)
            assert scpi_transport.read_binary_block(timeout=1.0) == payload

    def test_read_binary_block_rejects_malformed_header(
        self,
        scpi_transport: SCPITransport,
        stage_rx: Callable[[bytes], None],
    ) -> None:
        """Verify malformed binary block headers raise :class:`SCPIError`.

        Args:
            scpi_transport: Disconnected transport under test.
            stage_rx: Helper to inject inbound instrument bytes.
        """
        with scpi_transport:
            stage_rx(b"NOTABLOCK\n")
            with pytest.raises(SCPIError):
                scpi_transport.read_binary_block(timeout=1.0)

    def test_clear_discards_buffered_input(
        self,
        scpi_transport: SCPITransport,
        stage_rx: Callable[[bytes], None],
    ) -> None:
        """Verify ``clear()`` flushes stale inbound bytes.

        Args:
            scpi_transport: Disconnected transport under test.
            stage_rx: Helper to inject inbound instrument bytes.
        """
        with scpi_transport:
            stage_rx(b"STALE\n")
            scpi_transport.clear()
            stage_rx(b"FRESH\n")
            assert scpi_transport.read_line(timeout=1.0) == b"FRESH"
