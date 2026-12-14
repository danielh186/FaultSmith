# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :class:`SCPISocketTransport`."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Generator

import pytest

from faultsmith.drivers.communication.scpi import (
    DEFAULT_SCPI_PORT,
    SCPIError,
    SCPISocketTransport,
)
from faultsmith.log import fmt
from faultsmith.log.testing import LogCapture
from tests.contracts.scpi_transport_contract import SCPITransportContractTests


class _LoopbackServer:
    """Minimal loopback TCP server for deterministic socket transport tests."""

    def __init__(self) -> None:
        """Bind an ephemeral ``127.0.0.1`` TCP listener."""
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self._srv.settimeout(0.05)
        self.port: int = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._client: socket.socket | None = None
        self._connected = threading.Event()
        self._received = bytearray()
        self._pending_send = bytearray()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        """Accept client connections and relay staged bytes."""
        while not self._stop.is_set():
            if self._client is None:
                try:
                    conn, _ = self._srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                conn.settimeout(0.02)
                with self._lock:
                    self._client = conn
                    if self._pending_send:
                        conn.sendall(bytes(self._pending_send))
                        self._pending_send.clear()
                self._connected.set()
            else:
                with self._lock:
                    conn = self._client
                    if conn is not None and self._pending_send:
                        conn.sendall(bytes(self._pending_send))
                        self._pending_send.clear()
                if conn is None:
                    continue
                try:
                    data = conn.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    self._drop_client()
                    continue
                if not data:
                    self._drop_client()
                else:
                    with self._lock:
                        self._received.extend(data)

    def _drop_client(self) -> None:
        """Close the currently accepted client socket, if any."""
        with self._lock:
            conn = self._client
            self._client = None
            self._connected.clear()
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def stage_rx(self, data: bytes) -> None:
        """Send ``data`` to the connected client (or queue until accepted).

        Args:
            data: Raw bytes to transmit from the simulated instrument.
        """
        self._connected.wait(timeout=1.0)
        with self._lock:
            if self._client is not None:
                self._client.sendall(data)
            else:
                self._pending_send.extend(data)
        # Allow the loopback TCP stack a moment to deliver bytes before clear().
        time.sleep(0.01)

    def drain_tx(self) -> bytes:
        """Return and clear all bytes received from the client.

        Returns:
            Accumulated client bytes.
        """
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            with self._lock:
                if self._received:
                    data = bytes(self._received)
                    self._received.clear()
                    return data
            time.sleep(0.005)
        return b""

    def close_peer(self) -> None:
        """Forcibly close the server-side client socket to simulate EOF."""
        self._connected.wait(timeout=1.0)
        self._drop_client()

    def stop(self) -> None:
        """Shut down the server thread and sockets."""
        self._stop.set()
        self._drop_client()
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


@pytest.fixture
def loopback_server() -> Generator[_LoopbackServer, None, None]:
    """Yield a running loopback TCP server and stop it after the test.

    Yields:
        _LoopbackServer: Active loopback server instance.
    """
    server = _LoopbackServer()
    try:
        yield server
    finally:
        server.stop()


class TestSCPISocketTransportContract(SCPITransportContractTests):
    """Contract tests executed against :class:`SCPISocketTransport`."""

    @pytest.fixture
    def scpi_transport(
        self, loopback_server: _LoopbackServer
    ) -> Generator[SCPISocketTransport, None, None]:
        """Yield a disconnected :class:`SCPISocketTransport` pointing at loopback.

        Args:
            loopback_server: Running loopback TCP server fixture.

        Yields:
            SCPISocketTransport: Disconnected socket transport.
        """
        transport = SCPISocketTransport("127.0.0.1", loopback_server.port, timeout=1.0)
        try:
            yield transport
        finally:
            transport.disconnect()

    @pytest.fixture
    def stage_rx(self, loopback_server: _LoopbackServer) -> Callable[[bytes], None]:
        """Return the loopback server's ``stage_rx`` helper.

        Args:
            loopback_server: Running loopback TCP server fixture.

        Returns:
            Callable staging inbound bytes.
        """
        return loopback_server.stage_rx

    @pytest.fixture
    def drain_tx(self, loopback_server: _LoopbackServer) -> Callable[[], bytes]:
        """Return the loopback server's ``drain_tx`` helper.

        Args:
            loopback_server: Running loopback TCP server fixture.

        Returns:
            Callable returning bytes received by the server.
        """
        return loopback_server.drain_tx


class TestSCPISocketTransportSpecifics:
    """Socket-specific validation, timeout, chunking, and EOF tests."""

    def test_constructor_validation_and_properties(self) -> None:
        """Verify constructor validation and read-only endpoint metadata."""
        t = SCPISocketTransport(" 192.168.2.157 ")
        assert t.host == "192.168.2.157"
        assert t.port == DEFAULT_SCPI_PORT
        assert t.endpoint == "192.168.2.157:5025"
        assert t.transport_kind == "tcp"

        with pytest.raises(ValueError, match="host"):
            SCPISocketTransport("   ")
        with pytest.raises(ValueError, match="port"):
            SCPISocketTransport("127.0.0.1", 0)
        with pytest.raises(ValueError, match="port"):
            SCPISocketTransport("127.0.0.1", 70000)

    def test_read_timeout_raises_timeout_error(
        self, loopback_server: _LoopbackServer
    ) -> None:
        """Verify ``read_line`` and ``read_exact`` raise :class:`TimeoutError`.

        Args:
            loopback_server: Running loopback TCP server fixture.
        """
        with SCPISocketTransport("127.0.0.1", loopback_server.port, timeout=0.05) as t:
            with pytest.raises(TimeoutError):
                t.read_line()
            with pytest.raises(TimeoutError):
                t.read_exact(4, timeout=0.05)

    def test_peer_eof_raises_scpi_error(self, loopback_server: _LoopbackServer) -> None:
        """Verify remote socket close raises :class:`SCPIError`.

        Args:
            loopback_server: Running loopback TCP server fixture.
        """
        with SCPISocketTransport("127.0.0.1", loopback_server.port, timeout=1.0) as t:
            loopback_server.close_peer()
            with pytest.raises(SCPIError, match="closed"):
                t.read_line()

    def test_small_chunk_size_reassembles_lines_and_binary(
        self, loopback_server: _LoopbackServer
    ) -> None:
        """Verify tiny ``chunk_size`` still reassembles lines across recv calls.

        Args:
            loopback_server: Running loopback TCP server fixture.
        """
        with SCPISocketTransport(
            "127.0.0.1", loopback_server.port, timeout=1.0, chunk_size=3
        ) as t:
            loopback_server.stage_rx(b"FIRST\nSECOND\n")
            assert t.read_line() == b"FIRST"
            assert t.read_line() == b"SECOND"
            t.timeout = 2.0
            assert t.timeout == 2.0

    def test_state_transition_logging(
        self, loopback_server: _LoopbackServer, fs_logs: LogCapture
    ) -> None:
        """Verify ``connect()`` and ``disconnect()`` emit valid ``fmt.State`` events.

        Args:
            loopback_server: Running loopback TCP server fixture.
            fs_logs: FaultSmith structured log capture fixture.
        """
        with SCPISocketTransport("127.0.0.1", loopback_server.port, timeout=1.0):
            pass

        states = [r.msg for r in fs_logs.find(message_type=fmt.State)]
        assert states == [
            fmt.State("disconnected", "connected"),
            fmt.State("connected", "disconnected"),
        ]
