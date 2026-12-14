# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Raw TCP / LXI socket transport for SCPI instruments.

Most modern Ethernet-equipped lab instruments expose a raw SCPI TCP socket
(commonly on port ``5025``). :class:`SCPISocketTransport` uses Python's
standard-library :mod:`socket` with ``TCP_NODELAY``, an internal receive
buffer, and monotonic deadlines so multi-chunk replies, binary blocks, peer
disconnects, and timeouts are handled deterministically.
"""

from __future__ import annotations

__doc_title__ = "SCPI Socket Transport"

import socket
import time
from typing import override

from faultsmith.core import (
    requires_connection,
    tag_errors,
    validate_int,
    validate_positive_finite,
    validate_positive_int,
)
from faultsmith.log import fmt

from .errors import SCPIError
from .transport import SCPITransport, SCPITransportKind

#: Default raw SCPI TCP port (LXI / Keysight / Rigol / Siglent / R&S).
DEFAULT_SCPI_PORT: int = 5025

#: Default socket receive chunk size in bytes.
_DEFAULT_CHUNK_SIZE: int = 65536


class SCPISocketTransport(SCPITransport):
    """Raw TCP socket transport for SCPI-over-LAN (LXI) instruments."""

    #: Target hostname or IP address.
    _host: str

    #: Target TCP port (1–65535).
    _port: int

    #: Timeout used when establishing the TCP connection, in seconds.
    _connect_timeout: float

    #: Receive chunk size in bytes for ``socket.recv``.
    _chunk_size: int

    #: Active TCP socket, or ``None`` when disconnected.
    _socket: socket.socket | None

    #: Buffered unread bytes received from the TCP stream.
    _rx_buf: bytearray

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_SCPI_PORT,
        *,
        timeout: float = 5.0,
        connect_timeout: float | None = None,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
        label: str | None = None,
    ) -> None:
        """Initialize a raw TCP SCPI transport without opening the socket.

        Args:
            host: Instrument hostname or IP address (must be non-empty).
            port: Target TCP port in ``1..65535``. Defaults to ``5025``.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            connect_timeout: Optional TCP connect timeout in seconds. Defaults
                to ``timeout`` when ``None``.
            chunk_size: Maximum bytes requested per ``recv()`` call. Defaults
                to ``65536``.
            label: Optional custom structured-log label. Defaults to None.

        Raises:
            ValueError: If ``host`` is blank, ``port`` is outside ``1..65535``,
                or any timeout/chunk size is invalid.
        """
        if not isinstance(host, str) or not host.strip():
            raise ValueError("host must be a non-empty string.")
        self._host = host.strip()
        self._port = validate_int(port, "port", min_value=1, max_value=65535)
        self._connect_timeout = (
            validate_positive_finite(connect_timeout, "connect_timeout")
            if connect_timeout is not None
            else validate_positive_finite(timeout, "timeout")
        )
        self._chunk_size = validate_positive_int(chunk_size, "chunk_size")
        self._socket = None
        self._rx_buf = bytearray()
        super().__init__(
            timeout=timeout,
            instance_id=f"{self._host}:{self._port}",
            label=label,
        )

    @property
    def host(self) -> str:
        """Target hostname or IP address."""
        return self._host

    @property
    def port(self) -> int:
        """Target TCP port number."""
        return self._port

    @property
    @override
    def is_connected(self) -> bool:
        return self._socket is not None

    @property
    @override
    def endpoint(self) -> str:
        return f"{self._host}:{self._port}"

    @property
    @override
    def transport_kind(self) -> SCPITransportKind:
        return "tcp"

    @override
    def _apply_timeout(self, timeout: float) -> None:
        if self._socket is not None:
            self._socket.settimeout(timeout)

    @tag_errors
    @override
    def connect(self) -> None:
        if self._socket is not None:
            return
        self._logger.debug(
            "Connecting SCPI TCP socket to %s:%d", self._host, self._port
        )
        sock = socket.create_connection(
            (self._host, self._port), timeout=self._connect_timeout
        )
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(self._timeout)
        except OSError:
            sock.close()
            raise
        self._rx_buf.clear()
        self._socket = sock
        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        sock = self._socket
        self._socket = None
        self._rx_buf.clear()
        if sock is None:
            return
        try:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        finally:
            sock.close()
        self._logger.info(fmt.State("connected", "disconnected"))

    @requires_connection
    @override
    def write_raw(self, data: bytes) -> None:
        if not data:
            raise ValueError("data must not be empty.")
        assert self._socket is not None
        self._socket.settimeout(self._timeout)
        self._logger.debug(fmt.Tx(data))
        self._socket.sendall(data)

    def _recv_into_buffer(self, deadline: float, timeout_s: float) -> None:
        """Receive one chunk from the socket into :attr:`_rx_buf`.

        Args:
            deadline: Monotonic deadline timestamp in seconds.
            timeout_s: Original timeout duration for error messages.

        Raises:
            TimeoutError: If the deadline expires before data arrives.
            SCPIError: If the remote instrument closes the TCP connection.
        """
        assert self._socket is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"Timed out waiting for SCPI response after {timeout_s}s."
            )
        self._socket.settimeout(remaining)
        try:
            chunk = self._socket.recv(self._chunk_size)
        except TimeoutError as err:
            raise TimeoutError(
                f"Timed out waiting for SCPI response after {timeout_s}s."
            ) from err
        if not chunk:
            raise SCPIError(f"SCPI connection closed by {self.endpoint}.")
        self._rx_buf.extend(chunk)

    @requires_connection
    @override
    def read_line(
        self,
        *,
        terminator: bytes = b"\n",
        timeout: float | None = None,
    ) -> bytes:
        if not terminator:
            raise ValueError("terminator must not be empty.")
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout
        while True:
            idx = self._rx_buf.find(terminator)
            if idx != -1:
                line = bytes(self._rx_buf[:idx])
                del self._rx_buf[: idx + len(terminator)]
                self._logger.debug(fmt.Rx(line))
                return line
            self._recv_into_buffer(deadline, effective_timeout)

    @requires_connection
    @override
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        validate_int(size, "size", min_value=0)
        if size == 0:
            return b""
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout
        while len(self._rx_buf) < size:
            self._recv_into_buffer(deadline, effective_timeout)
        data = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        self._logger.debug(fmt.Rx(data))
        return data

    @requires_connection
    @override
    def clear(self) -> None:
        assert self._socket is not None
        self._rx_buf.clear()
        prev_timeout = self._socket.gettimeout()
        try:
            self._socket.setblocking(False)
            while True:
                try:
                    discarded = self._socket.recv(self._chunk_size)
                except BlockingIOError:
                    break
                if not discarded:
                    break
        finally:
            self._socket.settimeout(prev_timeout)


__all__ = [
    "DEFAULT_SCPI_PORT",
    "SCPISocketTransport",
]
