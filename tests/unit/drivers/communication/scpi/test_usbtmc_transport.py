# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :class:`SCPIUSBTMCTransport`."""

from __future__ import annotations

import errno
import os
import struct
from collections.abc import Callable
from typing import Any

import pytest

from faultsmith.drivers.communication.scpi import (
    SCPIError,
    SCPIUSBTMCTransport,
    encode_binary_block,
)
from faultsmith.drivers.communication.scpi import usbtmc_transport as usbtmc_mod
from faultsmith.drivers.misc.usb_utils import USBPort
from tests.contracts.scpi_transport_contract import SCPITransportContractTests


class _FakeUSBTMCKernel:
    """In-memory mock of ``os`` file-descriptor I/O and ``fcntl.ioctl``."""

    def __init__(self) -> None:
        """Initialize the fake USBTMC kernel state."""
        self.opened_paths: list[str] = []
        self.closed_fds: list[int] = []
        self.tx = bytearray()
        self.rx = bytearray()
        self.timeouts_ms: list[int] = []
        self.clear_calls: int = 0
        self.status_byte: int = 0x10
        self.next_read_error: OSError | None = None
        self.next_write_error: OSError | None = None
        self.supports_msg_in_attr: bool = True
        self.read_calls: int = 0
        self.last_eom: bool = True
        self._next_fd = 100

    def open(self, path: str, flags: int) -> int:
        """Simulate ``os.open`` for ``/dev/usbtmc*``.

        Args:
            path: Device node path.
            flags: Open flags.

        Returns:
            Fake file descriptor integer.
        """
        assert flags == os.O_RDWR
        self.opened_paths.append(path)
        fd = self._next_fd
        self._next_fd += 1
        return fd

    def close(self, fd: int) -> None:
        """Simulate ``os.close``.

        Args:
            fd: Fake file descriptor.
        """
        self.closed_fds.append(fd)

    def write(self, fd: int, data: memoryview | bytes) -> int:
        """Simulate ``os.write``.

        Args:
            fd: Fake file descriptor.
            data: Bytes to write.

        Returns:
            Number of bytes written.
        """
        if self.next_write_error is not None:
            err = self.next_write_error
            self.next_write_error = None
            raise err
        raw = bytes(data)
        self.tx.extend(raw)
        return len(raw)

    def read(self, fd: int, size: int) -> bytes:
        """Simulate ``os.read`` returning buffered bytes or raising ``ETIMEDOUT``.

        Args:
            fd: Fake file descriptor.
            size: Maximum bytes to read.

        Returns:
            Chunk of buffered bytes.
        """
        self.read_calls += 1
        if self.next_read_error is not None:
            err = self.next_read_error
            self.next_read_error = None
            raise err
        if not self.rx:
            raise OSError(errno.ETIMEDOUT, "Connection timed out")
        chunk = bytes(self.rx[:size])
        del self.rx[:size]
        # Model ``rx`` as one pending message: EOM once it is fully read.
        self.last_eom = not self.rx
        return chunk

    def ioctl(
        self,
        fd: int,
        request: int,
        arg: Any = 0,
        mutate_flag: bool = True,
    ) -> int:
        """Simulate ``fcntl.ioctl`` for timeout, clear, status byte and EOM.

        Args:
            fd: Fake file descriptor.
            request: Linux USBTMC ioctl request code.
            arg: Optional ioctl payload buffer.
            mutate_flag: Unused compatibility flag.

        Returns:
            ``0`` on success.
        """
        if request == usbtmc_mod._USBTMC_IOCTL_SET_TIMEOUT:
            (ms,) = struct.unpack("I", arg)
            self.timeouts_ms.append(ms)
            return 0
        if request == usbtmc_mod._USBTMC_IOCTL_CLEAR:
            self.rx.clear()
            self.clear_calls += 1
            return 0
        if request == usbtmc_mod._USBTMC488_IOCTL_READ_STB:
            arg[0] = self.status_byte
            return 0
        if (
            request == usbtmc_mod._USBTMC_IOCTL_MSG_IN_ATTR
            and self.supports_msg_in_attr
        ):
            arg[0] = usbtmc_mod._USBTMC_ATTR_EOM if self.last_eom else 0
            return 0
        raise OSError(errno.ENOTTY, "Unsupported ioctl")


@pytest.fixture
def fake_usbtmc_kernel(monkeypatch: pytest.MonkeyPatch) -> _FakeUSBTMCKernel:
    """Patch ``os`` and ``fcntl`` in :mod:`usbtmc_transport` with a fake kernel.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        Active :class:`_FakeUSBTMCKernel` instance.
    """
    kernel = _FakeUSBTMCKernel()
    monkeypatch.setattr(usbtmc_mod.os, "open", kernel.open)
    monkeypatch.setattr(usbtmc_mod.os, "close", kernel.close)
    monkeypatch.setattr(usbtmc_mod.os, "write", kernel.write)
    monkeypatch.setattr(usbtmc_mod.os, "read", kernel.read)
    monkeypatch.setattr(usbtmc_mod.fcntl, "ioctl", kernel.ioctl)
    return kernel


class TestSCPIUSBTMCTransportContract(SCPITransportContractTests):
    """Contract tests executed against :class:`SCPIUSBTMCTransport`."""

    @pytest.fixture
    def scpi_transport(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> SCPIUSBTMCTransport:
        """Return a disconnected :class:`SCPIUSBTMCTransport` backed by fake kernel.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.

        Returns:
            Disconnected USBTMC transport.
        """
        _ = fake_usbtmc_kernel
        return SCPIUSBTMCTransport("/dev/usbtmc4", timeout=1.0)

    @pytest.fixture
    def stage_rx(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> Callable[[bytes], None]:
        """Return helper staging inbound USBTMC bytes.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.

        Returns:
            Callable staging inbound bytes.
        """
        return fake_usbtmc_kernel.rx.extend

    @pytest.fixture
    def drain_tx(self, fake_usbtmc_kernel: _FakeUSBTMCKernel) -> Callable[[], bytes]:
        """Return helper draining transmitted USBTMC bytes.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.

        Returns:
            Callable returning transmitted bytes.
        """

        def _drain() -> bytes:
            data = bytes(fake_usbtmc_kernel.tx)
            fake_usbtmc_kernel.tx.clear()
            return data

        return _drain


class TestSCPIUSBTMCTransportSpecifics:
    """USBTMC-specific discovery, ioctl, and error translation tests."""

    def test_usb_port_resolution_and_topology_string(
        self,
        fake_usbtmc_kernel: _FakeUSBTMCKernel,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify :class:`USBPort` and topology strings resolve ``/dev/usbtmc*``.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
            monkeypatch: Pytest monkeypatch fixture.
        """
        monkeypatch.setattr(USBPort, "usbtmc", lambda self: "/dev/usbtmc4")
        t = SCPIUSBTMCTransport("3-1", timeout=2.5)
        assert t.usb_port == USBPort("3-1")
        assert t.endpoint == "usbtmc:3-1"
        assert t.transport_kind == "usbtmc"
        assert t.device_path is None

        with t:
            assert t.device_path == "/dev/usbtmc4"
            assert fake_usbtmc_kernel.opened_paths == ["/dev/usbtmc4"]
            assert fake_usbtmc_kernel.timeouts_ms[-1] == 2500
            assert t.read_status_byte() == 0x10
        assert fake_usbtmc_kernel.closed_fds == [100]

    def test_empty_target_raises(self) -> None:
        """Verify blank target string raises :class:`ValueError`."""
        with pytest.raises(ValueError, match="target"):
            SCPIUSBTMCTransport("   ")

    def test_timeout_and_io_errors_translated(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> None:
        """Verify ``ETIMEDOUT`` raises :class:`TimeoutError` and I/O raises SCPIError.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
        """
        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=0.5) as t:
            with pytest.raises(TimeoutError):
                t.read_line()

            fake_usbtmc_kernel.next_read_error = OSError(errno.EIO, "I/O error")
            with pytest.raises(SCPIError, match="USBTMC read failed"):
                t.read_line()

            fake_usbtmc_kernel.next_write_error = OSError(
                errno.ETIMEDOUT, "Write timed out"
            )
            with pytest.raises(TimeoutError):
                t.write_raw(b"*IDN?\n")

            fake_usbtmc_kernel.next_write_error = OSError(errno.EIO, "Bus error")
            with pytest.raises(SCPIError, match="USBTMC write failed"):
                t.write_raw(b"*IDN?\n")

    def test_binary_block_without_trailing_newline_does_not_hang(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> None:
        r"""Verify USBTMC binary block without trailing ``\n`` avoids extra read.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
        """
        payload = b"\x01\x02\x03\x04"
        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=0.5) as t:
            fake_usbtmc_kernel.rx.extend(encode_binary_block(payload))
            assert t.read_binary_block() == payload

    def test_sub_100ms_kernel_timeout_is_clamped_to_100ms(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> None:
        """Verify sub-100 ms timeouts clamp to ``USBTMC_MIN_TIMEOUT`` (100 ms).

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
        """
        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=5.0) as t:
            fake_usbtmc_kernel.rx.extend(b"OK\n")
            assert t.read_line(timeout=0.05) == b"OK"
            assert fake_usbtmc_kernel.timeouts_ms[-1] == 100

    @pytest.mark.parametrize("msg_in_attr", [True, False])
    def test_binary_block_ending_on_exact_chunk_boundary_consumes_newline(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel, msg_in_attr: bool
    ) -> None:
        r"""Verify trailing ``\n`` is consumed when header+payload fills ``chunk_size``.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
            msg_in_attr: Whether the kernel supports ``USBTMC_IOCTL_MSG_IN_ATTR``.
        """
        fake_usbtmc_kernel.supports_msg_in_attr = msg_in_attr
        # Header '#212' (4 bytes) + 12-byte payload = exactly 16 bytes (chunk_size).
        payload = b"0123456789ab"
        block = encode_binary_block(payload)
        assert len(block) == 16

        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=1.0, chunk_size=16) as t:
            fake_usbtmc_kernel.rx.extend(block + b"\n")
            assert t.read_binary_block() == payload
            assert not fake_usbtmc_kernel.rx
            fake_usbtmc_kernel.rx.extend(b"RIGOL,DHO924,SN1,1.0\n")
            assert t.read_line() == b"RIGOL,DHO924,SN1,1.0"

    def test_binary_block_ending_with_eom_on_chunk_boundary_skips_extra_read(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> None:
        """Verify no ``os.read()`` follows a block whose last chunk carried EOM.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
        """
        payload = b"0123456789ab"
        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=1.0, chunk_size=16) as t:
            fake_usbtmc_kernel.rx.extend(encode_binary_block(payload))
            assert t.read_binary_block() == payload
            assert fake_usbtmc_kernel.read_calls == 1

    def test_binary_block_on_chunk_boundary_without_msg_in_attr_falls_back(
        self, fake_usbtmc_kernel: _FakeUSBTMCKernel
    ) -> None:
        r"""Verify old kernels without EOM reporting tolerate a missing ``\n``.

        Args:
            fake_usbtmc_kernel: Patched kernel fixture.
        """
        fake_usbtmc_kernel.supports_msg_in_attr = False
        payload = b"0123456789ab"
        with SCPIUSBTMCTransport("/dev/usbtmc0", timeout=1.0, chunk_size=16) as t:
            fake_usbtmc_kernel.rx.extend(encode_binary_block(payload))
            assert t.read_binary_block() == payload
            # Without EOM information the transport probes once more.
            assert fake_usbtmc_kernel.read_calls == 2
