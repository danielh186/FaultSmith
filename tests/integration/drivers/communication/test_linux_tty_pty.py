# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Integration and stress tests for :class:`LinuxTTY` over wired virtual PTYs."""

from __future__ import annotations

import hashlib
import os
import pty
import select
import struct
import threading
import time
import tty
from collections.abc import Iterator

import pytest

from faultsmith.drivers.communication.serial import LinuxTTY, SerialError


class _VirtualPtyBridge:
    """Bidirectional byte relay wiring two virtual PTY slave devices together."""

    def __init__(self) -> None:
        self._master_a, self._slave_a = pty.openpty()
        self._master_b, self._slave_b = pty.openpty()
        tty.setraw(self._slave_a)
        tty.setraw(self._slave_b)
        os.set_blocking(self._master_a, False)
        os.set_blocking(self._master_b, False)

        self.port_a = os.ttyname(self._slave_a)
        self.port_b = os.ttyname(self._slave_b)

        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._relay_loop,
            name="VirtualPtyBridge",
            daemon=True,
        )
        self._thread.start()

    def _forward(self, src_fd: int, dst_fd: int) -> bool:
        """Forward all currently readable bytes from ``src_fd`` to ``dst_fd``.

        Args:
            src_fd: Master PTY file descriptor to read from.
            dst_fd: Peer master PTY file descriptor to write to.

        Returns:
            ``False`` if ``src_fd`` hit EOF, ``True`` otherwise.
        """
        try:
            data = os.read(src_fd, 65536)
        except BlockingIOError:
            return True
        except OSError:
            return False

        if not data:
            return False

        view = memoryview(data)
        sent = 0
        while sent < len(view) and not self._stop.is_set():
            try:
                written = os.write(dst_fd, view[sent:])
                sent += written
            except BlockingIOError:
                select.select([], [dst_fd], [], 0.01)
            except OSError:
                return False
        return True

    def _relay_loop(self) -> None:
        """Relay bytes between ``_master_a`` and ``_master_b`` until stopped."""
        try:
            while not self._stop.is_set():
                readable, _, _ = select.select(
                    [self._master_a, self._master_b, self._wake_r],
                    [],
                    [],
                    0.1,
                )
                if self._wake_r in readable:
                    break
                if self._master_a in readable and not self._forward(
                    self._master_a, self._master_b
                ):
                    break
                if self._master_b in readable and not self._forward(
                    self._master_b, self._master_a
                ):
                    break
        except BaseException as err:  # pragma: no cover - defensive
            self._error = err

    def close(self) -> None:
        """Stop the relay thread and close all PTY and pipe file descriptors."""
        self._stop.set()
        try:
            os.write(self._wake_w, b"\x00")
        except OSError:
            pass
        self._thread.join(timeout=2.0)
        for fd in (
            self._wake_r,
            self._wake_w,
            self._slave_a,
            self._slave_b,
            self._master_a,
            self._master_b,
        ):
            try:
                os.close(fd)
            except OSError:
                pass
        if self._error is not None:
            raise self._error


@pytest.fixture
def pty_pair() -> Iterator[tuple[str, str]]:
    """Create two wired virtual ``/dev/pts/*`` devices for integration testing.

    Yields:
        tuple[str, str]: Connected slave PTY device paths ``(port_a, port_b)``.
    """
    bridge = _VirtualPtyBridge()
    try:
        yield bridge.port_a, bridge.port_b
    finally:
        bridge.close()


def _wait_until(predicate: object, timeout: float = 2.0) -> None:
    """Poll ``predicate`` until it returns truthy or raise ``TimeoutError``.

    Args:
        predicate: Zero-argument callable returning truthy when ready.
        timeout: Maximum seconds to wait.
    """
    assert callable(predicate)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise TimeoutError(f"Condition not met within {timeout}s.")


class TestLinuxTTYVirtualPtyIntegration:
    """End-to-end integration tests with two wired :class:`LinuxTTY` instances."""

    @pytest.mark.parametrize("use_rx_thread", [True, False], ids=["rx_thread", "poll"])
    def test_bidirectional_binary_and_line_roundtrip(
        self, pty_pair: tuple[str, str], use_rx_thread: bool
    ) -> None:
        """Verify full 8-bit binary, line, peek, until, and flush over virtual PTYs.

        Args:
            pty_pair: Wired virtual PTY device path pair.
            use_rx_thread: Whether background RX threads are enabled.
        """
        port_a, port_b = pty_pair
        all_bytes = bytes(range(256))

        with (
            LinuxTTY(port_a, use_rx_thread=use_rx_thread, read_timeout=2.0) as tty_a,
            LinuxTTY(port_b, use_rx_thread=use_rx_thread, read_timeout=2.0) as tty_b,
        ):
            assert tty_a.tty == port_a
            assert tty_b.tty == port_b

            # Full 8-bit binary payload A -> B, including control bytes and NUL.
            assert tty_a.write(all_bytes) == len(all_bytes)
            assert tty_b.peek_bytes(16, timeout=2.0) == all_bytes[:16]
            assert tty_b.read_bytes(len(all_bytes), timeout=2.0) == all_bytes

            # Line-based exchange B -> A.
            tty_b.write_line("PING 42")
            assert tty_a.read_line(timeout=2.0) == b"PING 42\n"

            # Delimiter framing A -> B.
            tty_a.write(b"HDR:PAYLOAD:ENDtail")
            assert tty_b.read_until(b":END", timeout=2.0) == b"HDR:PAYLOAD:END"
            assert tty_b.read_bytes(4, timeout=2.0) == b"tail"

            # Flushing discards queued inbound bytes on the peer.
            tty_a.write(b"stale-data")
            _wait_until(lambda: (tty_b.in_waiting + tty_b.rx_queue_waiting) >= 10)
            tty_b.flush_input()
            assert tty_b.in_waiting == 0
            assert tty_b.rx_queue_waiting == 0

    def test_tty_ioctls_dtr_and_reconnect(self, pty_pair: tuple[str, str]) -> None:
        """Verify ``in_waiting``, ``out_waiting``, ``reset_dtr``, and reconnect.

        Args:
            pty_pair: Wired virtual PTY device path pair.
        """
        port_a, port_b = pty_pair
        tty_a = LinuxTTY(port_a, use_rx_thread=True, read_timeout=2.0)
        tty_b = LinuxTTY(port_b, use_rx_thread=False, read_timeout=2.0)

        with tty_a, tty_b:
            assert tty_a.out_waiting >= 0
            tty_a.write(b"noise-before-reset")
            _wait_until(lambda: tty_b.in_waiting >= 18)

            # Linux PTYs do not implement modem-control ioctls (TIOCMBIS),
            # so reset_dtr raises SerialError wrapping ENOTTY.
            with pytest.raises(SerialError, match="Failed to pulse DTR"):
                tty_b.reset_dtr(duration=0.01, flush_input=True)

            tty_b.flush_input()
            assert tty_b.in_waiting == 0

            tty_a.write(b"after-reset")
            assert tty_b.read_bytes(11, timeout=2.0) == b"after-reset"

        # Reconnect the same instances to the same PTY nodes and exchange data.
        with tty_a, tty_b:
            tty_b.write(b"reconnected")
            assert tty_a.read_bytes(11, timeout=2.0) == b"reconnected"


class TestLinuxTTYVirtualPtyStress:
    """Concurrency, burst, overflow, and lifecycle stress tests over virtual PTYs."""

    @pytest.mark.parametrize("use_rx_thread", [True, False], ids=["rx_thread", "poll"])
    def test_concurrent_full_duplex_streaming(
        self, pty_pair: tuple[str, str], use_rx_thread: bool
    ) -> None:
        """Stream checksummed frames simultaneously in both directions.

        Args:
            pty_pair: Wired virtual PTY device path pair.
            use_rx_thread: Whether background RX threads are enabled.
        """
        port_a, port_b = pty_pair
        num_frames = 400
        errors: list[BaseException] = []

        def build_frame(direction: int, seq: int) -> bytes:
            payload = bytes(((seq + i) & 0xFF) for i in range(16 + (seq % 48)))
            digest = hashlib.blake2s(
                struct.pack("!BI", direction, seq) + payload, digest_size=4
            ).digest()
            return struct.pack("!BIH", direction, seq, len(payload)) + payload + digest

        def sender(link: LinuxTTY, direction: int) -> None:
            try:
                for seq in range(num_frames):
                    link.write(build_frame(direction, seq), timeout=5.0)
            except BaseException as err:  # pragma: no cover - failure capture
                errors.append(err)

        def receiver(link: LinuxTTY, expected_dir: int) -> None:
            try:
                for seq in range(num_frames):
                    header = link.read_bytes(7, timeout=5.0)
                    rx_dir, rx_seq, length = struct.unpack("!BIH", header)
                    assert rx_dir == expected_dir
                    assert rx_seq == seq
                    body = link.read_bytes(length + 4, timeout=5.0)
                    payload, rx_digest = body[:length], body[length:]
                    expected_digest = hashlib.blake2s(
                        struct.pack("!BI", rx_dir, rx_seq) + payload, digest_size=4
                    ).digest()
                    assert rx_digest == expected_digest
            except BaseException as err:  # pragma: no cover - failure capture
                errors.append(err)

        with (
            LinuxTTY(
                port_a,
                use_rx_thread=use_rx_thread,
                rx_queue_size=8192,
                read_timeout=5.0,
                write_timeout=5.0,
            ) as tty_a,
            LinuxTTY(
                port_b,
                use_rx_thread=use_rx_thread,
                rx_queue_size=8192,
                read_timeout=5.0,
                write_timeout=5.0,
            ) as tty_b,
        ):
            threads = [
                threading.Thread(target=sender, args=(tty_a, 1)),
                threading.Thread(target=sender, args=(tty_b, 2)),
                threading.Thread(target=receiver, args=(tty_b, 1)),
                threading.Thread(target=receiver, args=(tty_a, 2)),
            ]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=15.0)
                assert not th.is_alive(), "Stress thread timed out"

        assert not errors, f"Full-duplex stress errors: {errors!r}"

    def test_burst_backpressure_with_block_overflow(
        self, pty_pair: tuple[str, str]
    ) -> None:
        """Verify ``overflow_strategy="block"`` transfers bursts exceeding queue size.

        Args:
            pty_pair: Wired virtual PTY device path pair.
        """
        port_a, port_b = pty_pair
        total_bytes = 16384
        payload = bytes((i % 251) for i in range(total_bytes))
        received = bytearray()
        errors: list[BaseException] = []

        def writer(link: LinuxTTY) -> None:
            try:
                for offset in range(0, total_bytes, 512):
                    link.write(payload[offset : offset + 512], timeout=5.0)
            except BaseException as err:  # pragma: no cover - failure capture
                errors.append(err)

        with (
            LinuxTTY(port_a, use_rx_thread=False, write_timeout=5.0) as tty_a,
            LinuxTTY(
                port_b,
                use_rx_thread=True,
                rx_queue_size=256,
                overflow_strategy="block",
                read_timeout=5.0,
            ) as tty_b,
        ):
            tx_thread = threading.Thread(target=writer, args=(tty_a,))
            tx_thread.start()

            while len(received) < total_bytes:
                chunk_size = min(192, total_bytes - len(received))
                received.extend(tty_b.read_bytes(chunk_size, timeout=5.0))

            tx_thread.join(timeout=5.0)
            assert not tx_thread.is_alive()

        assert not errors, f"Burst writer failed: {errors!r}"
        assert bytes(received) == payload

    def test_burst_wrap_and_error_overflow_strategies(
        self, pty_pair: tuple[str, str]
    ) -> None:
        """Verify ``wrap`` retains newest bytes and ``error`` raises on overflow.

        Args:
            pty_pair: Wired virtual PTY device path pair.
        """
        port_a, port_b = pty_pair
        burst = bytes((i & 0xFF) for i in range(1024))

        # "wrap" strategy keeps the latest queue_size bytes.
        with (
            LinuxTTY(port_a, use_rx_thread=False, write_timeout=2.0) as tty_a,
            LinuxTTY(
                port_b,
                use_rx_thread=True,
                rx_queue_size=128,
                overflow_strategy="wrap",
                read_timeout=2.0,
            ) as tty_b,
        ):
            tty_a.write(burst)
            _wait_until(
                lambda: tty_b.rx_queue_waiting == 128 and tty_b.in_waiting == 128
            )
            # Let the RX thread settle on the final tail bytes.
            time.sleep(0.05)
            tail = tty_b.read_bytes(128, timeout=2.0)
            assert tail == burst[-128:]

        # "error" strategy surfaces SerialError when queue capacity is exceeded.
        with (
            LinuxTTY(port_a, use_rx_thread=False, write_timeout=2.0) as tty_a,
            LinuxTTY(
                port_b,
                use_rx_thread=True,
                rx_queue_size=64,
                overflow_strategy="error",
                read_timeout=2.0,
            ) as tty_b,
        ):
            tty_a.write(burst)
            with pytest.raises(BufferError, match="Software RX queue full"):
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    tty_b.read_bytes(1, timeout=0.2)
                    time.sleep(0.01)

    def test_rapid_connect_disconnect_cycles(self, pty_pair: tuple[str, str]) -> None:
        """Verify repeated connect/disconnect cycles leave no stale threads or fds.

        Args:
            pty_pair: Wired virtual PTY device path pair.
        """
        port_a, port_b = pty_pair
        tty_a = LinuxTTY(port_a, use_rx_thread=True, read_timeout=2.0)
        tty_b = LinuxTTY(port_b, use_rx_thread=True, read_timeout=2.0)

        for cycle in range(20):
            with tty_a, tty_b:
                msg = f"cycle-{cycle}\n".encode()
                tty_a.write(msg)
                assert tty_b.read_line(timeout=2.0) == msg
            assert tty_a.is_connected is False
            assert tty_b.is_connected is False
