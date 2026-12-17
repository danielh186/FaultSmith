# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Linux kernel USBTMC transport (``/dev/usbtmc*``) for SCPI instruments.

:class:`SCPIUSBTMCTransport` talks directly to the Linux kernel ``usbtmc``
character device without requiring ``pyvisa`` or ``libusb``. Passing a
:class:`~faultsmith.drivers.misc.usb_utils.USBPort` re-resolves the active
``/dev/usbtmc*`` node on every :meth:`connect`, surviving USB power cycles and
re-enumeration.
"""

from __future__ import annotations

__doc_title__ = "SCPI USBTMC Transport"

import errno
import fcntl
import os
import struct
import time
from typing import override

from faultsmith.core import (
    requires_connection,
    tag_errors,
    validate_int,
    validate_positive_int,
)
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.log import fmt

from .errors import SCPIError
from .transport import SCPITransport, SCPITransportKind

#: Linux ``<linux/usb/tmc.h>`` ioctl magic number (``USBTMC_IOC_NR = 91``).
_USBTMC_IOC_NR: int = 91

#: ``_IO(91, 2)`` — issue USBTMC INITIATE_CLEAR.
_USBTMC_IOCTL_CLEAR: int = (_USBTMC_IOC_NR << 8) | 2

#: ``_IOW(91, 10, __u32)`` — configure kernel I/O timeout in milliseconds.
_USBTMC_IOCTL_SET_TIMEOUT: int = (1 << 30) | (4 << 16) | (_USBTMC_IOC_NR << 8) | 10

#: ``_IOR(91, 18, unsigned char)`` — USB488 READ_STATUS_BYTE.
_USBTMC488_IOCTL_READ_STB: int = (2 << 30) | (1 << 16) | (_USBTMC_IOC_NR << 8) | 18

#: ``_IOR(91, 24, __u8)`` — ``bmTransferAttributes`` of the last DEV_DEP_MSG_IN
#: header (Linux 4.20+).
_USBTMC_IOCTL_MSG_IN_ATTR: int = (2 << 30) | (1 << 16) | (_USBTMC_IOC_NR << 8) | 24

#: ``bmTransferAttributes`` bit marking the last transfer of a message (EOM).
_USBTMC_ATTR_EOM: int = 0x01

#: Default read chunk size in bytes, matching Linux kernel ``usbtmc``
#: ``USBTMC_BUFSIZE`` (4096 bytes) for reliable multi-chunk binary transfers.
_DEFAULT_CHUNK_SIZE: int = 4096

#: Minimum timeout accepted by Linux kernel ``usbtmc`` (``USBTMC_MIN_TIMEOUT``).
#: Values below 100 ms are rejected with ``EINVAL``.
_USBTMC_MIN_TIMEOUT_MS: int = 100


class SCPIUSBTMCTransport(SCPITransport):
    """Linux ``/dev/usbtmc*`` transport for USBTMC SCPI instruments."""

    #: Physical USB port (re-queried on ``connect()``), or ``None`` for a fixed path.
    _usb_port: USBPort | None

    #: Fixed ``/dev/usbtmc*`` device path when not backed by a :class:`USBPort`.
    _device_path: str | None

    #: Currently resolved device path while connected, or ``None``.
    _active_path: str | None

    #: Open file descriptor for ``/dev/usbtmc*``, or ``None`` when disconnected.
    _fd: int | None

    #: Read chunk size in bytes for ``os.read``.
    _chunk_size: int

    #: Buffered unread bytes from the current USBTMC message.
    _rx_buf: bytearray

    #: Whether the most recent ``os.read()`` filled ``_chunk_size`` bytes exactly.
    _last_read_full: bool

    def __init__(
        self,
        target: USBPort | str | os.PathLike[str],
        *,
        timeout: float = 5.0,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
        label: str | None = None,
    ) -> None:
        """Initialize a Linux USBTMC transport without opening the device node.

        Args:
            target: Either a :class:`~faultsmith.drivers.misc.usb_utils.USBPort`
                (recommended; survives power cycles), a USB port topology string
                such as ``"3-1"``, or a direct device node path such as
                ``"/dev/usbtmc0"``.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            chunk_size: Maximum bytes requested per ``os.read()`` call.
                Defaults to ``4096``.
            label: Optional custom structured-log label. Defaults to None.

        Raises:
            ValueError: If ``target`` is empty or ``timeout``/``chunk_size``
                are invalid.
        """
        self._usb_port = None
        self._device_path = None
        if isinstance(target, USBPort):
            self._usb_port = target
            instance_id = target.name
        else:
            raw_path = os.fspath(target).strip()
            if not raw_path:
                raise ValueError("target must not be empty.")
            if raw_path.startswith("/"):
                self._device_path = raw_path
                instance_id = raw_path
            else:
                self._usb_port = USBPort(raw_path)
                instance_id = self._usb_port.name

        self._active_path = None
        self._fd = None
        self._chunk_size = validate_positive_int(chunk_size, "chunk_size")
        self._rx_buf = bytearray()
        self._last_read_full = False
        super().__init__(timeout=timeout, instance_id=instance_id, label=label)

    @property
    def usb_port(self) -> USBPort | None:
        """Backing :class:`USBPort`, or ``None`` when given a direct device path."""
        return self._usb_port

    @property
    def device_path(self) -> str | None:
        """Resolved ``/dev/usbtmc*`` path while connected, or configured fixed path."""
        return self._active_path or self._device_path

    @property
    @override
    def is_connected(self) -> bool:
        return self._fd is not None

    @property
    @override
    def endpoint(self) -> str:
        if self._usb_port is not None:
            return f"usbtmc:{self._usb_port.name}"
        assert self._device_path is not None
        return f"usbtmc:{self._device_path}"

    @property
    @override
    def transport_kind(self) -> SCPITransportKind:
        return "usbtmc"

    def _set_kernel_timeout(self, fd: int, timeout: float) -> None:
        """Configure the kernel ``usbtmc`` timeout on ``fd`` via ``ioctl``.

        Args:
            fd: Open ``/dev/usbtmc*`` file descriptor.
            timeout: Timeout in seconds.
        """
        timeout_ms = max(_USBTMC_MIN_TIMEOUT_MS, round(timeout * 1000))
        buf = struct.pack("I", timeout_ms)
        try:
            fcntl.ioctl(fd, _USBTMC_IOCTL_SET_TIMEOUT, buf)
        except OSError as err:
            self._logger.debug(
                "USBTMC_IOCTL_SET_TIMEOUT(%dms) failed: %s", timeout_ms, err
            )

    @override
    def _apply_timeout(self, timeout: float) -> None:
        if self._fd is not None:
            self._set_kernel_timeout(self._fd, timeout)

    @tag_errors
    @override
    def connect(self) -> None:
        if self._fd is not None:
            return
        path = (
            self._usb_port.usbtmc() if self._usb_port is not None else self._device_path
        )
        assert path is not None
        self._logger.debug("Opening USBTMC device %s", path)
        fd = os.open(path, os.O_RDWR)
        try:
            self._set_kernel_timeout(fd, self._timeout)
        except OSError:
            os.close(fd)
            raise
        self._rx_buf.clear()
        self._last_read_full = False
        self._fd = fd
        self._active_path = path
        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        fd = self._fd
        self._fd = None
        self._active_path = None
        self._rx_buf.clear()
        self._last_read_full = False
        if fd is None:
            return
        os.close(fd)
        self._logger.info(fmt.State("connected", "disconnected"))

    @requires_connection
    @override
    def write_raw(self, data: bytes) -> None:
        if not data:
            raise ValueError("data must not be empty.")
        assert self._fd is not None
        self._set_kernel_timeout(self._fd, self._timeout)
        self._logger.debug(fmt.Tx(data))
        view = memoryview(data)
        total = 0
        while total < len(data):
            try:
                written = os.write(self._fd, view[total:])
            except OSError as err:
                if err.errno == errno.ETIMEDOUT:
                    raise TimeoutError(
                        f"Timed out writing to USBTMC device after {self._timeout}s."
                    ) from err
                raise SCPIError(f"USBTMC write failed on {self.endpoint}: {err}") from (
                    err
                )
            if written <= 0:
                raise SCPIError(f"USBTMC write returned {written} on {self.endpoint}.")
            total += written

    def _read_chunk(self, deadline: float, timeout_s: float) -> bytes:
        """Read one chunk from the USBTMC file descriptor within ``deadline``.

        Args:
            deadline: Monotonic deadline timestamp in seconds.
            timeout_s: Original timeout duration for error messages.

        Returns:
            Non-empty chunk of received bytes.

        Raises:
            TimeoutError: If the read times out.
            SCPIError: If the device returns EOF or an OS I/O error.
        """
        assert self._fd is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"Timed out waiting for USBTMC response after {timeout_s}s."
            )
        self._set_kernel_timeout(self._fd, remaining)
        try:
            chunk = os.read(self._fd, self._chunk_size)
        except OSError as err:
            if err.errno == errno.ETIMEDOUT:
                raise TimeoutError(
                    f"Timed out waiting for USBTMC response after {timeout_s}s."
                ) from err
            raise SCPIError(f"USBTMC read failed on {self.endpoint}: {err}") from err
        if not chunk:
            raise SCPIError(f"USBTMC device {self.endpoint} returned EOF.")
        self._last_read_full = len(chunk) == self._chunk_size
        return chunk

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
            chunk = self._read_chunk(deadline, effective_timeout)
            self._rx_buf.extend(chunk)

    @requires_connection
    @override
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        validate_int(size, "size", min_value=0)
        if size == 0:
            return b""
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout
        while len(self._rx_buf) < size:
            chunk = self._read_chunk(deadline, effective_timeout)
            self._rx_buf.extend(chunk)
        data = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        self._logger.debug(fmt.Rx(data))
        return data

    @override
    def _consume_trailing_terminator(self, terminator: bytes, deadline: float) -> None:
        # On USBTMC, a trailing terminator belongs to the same message. An
        # extra os.read() after EOM would block waiting for a new message.
        if self._rx_buf.startswith(terminator):
            del self._rx_buf[: len(terminator)]
            return
        if self._rx_buf or not self._last_read_full:
            return
        # A full chunk ended the block: read on only if the message continues.
        # Reading after EOM would leave an unanswered DEV_DEP_MSG_IN request on
        # the device, so ask the kernel for EOM and guess only on old kernels.
        if self._last_transfer_ended_message() is not True:
            super()._consume_trailing_terminator(terminator, deadline)

    def _last_transfer_ended_message(self) -> bool | None:
        """Report whether the last USBTMC transfer carried the EOM flag.

        Returns:
            ``True`` if the last DEV_DEP_MSG_IN transfer ended the message,
            ``False`` if more of the message follows, or ``None`` if the
            kernel does not support ``USBTMC_IOCTL_MSG_IN_ATTR``.
        """
        assert self._fd is not None
        buf = bytearray(1)
        try:
            fcntl.ioctl(self._fd, _USBTMC_IOCTL_MSG_IN_ATTR, buf)
        except OSError as err:
            self._logger.debug("USBTMC_IOCTL_MSG_IN_ATTR unavailable: %s", err)
            return None
        return bool(buf[0] & _USBTMC_ATTR_EOM)

    @requires_connection
    @override
    def clear(self) -> None:
        assert self._fd is not None
        self._rx_buf.clear()
        self._last_read_full = False
        try:
            fcntl.ioctl(self._fd, _USBTMC_IOCTL_CLEAR)
        except OSError as err:
            raise SCPIError(
                f"USBTMC_IOCTL_CLEAR failed on {self.endpoint}: {err}"
            ) from err

    @requires_connection
    def read_status_byte(self) -> int:
        """Read the IEEE 488.2 / USB488 Status Byte (STB) via ``ioctl``.

        Returns:
            Status byte value in ``0..255``.

        Raises:
            SCPIError: If the instrument or kernel driver rejects ``READ_STB``.
        """
        assert self._fd is not None
        buf = bytearray(1)
        try:
            fcntl.ioctl(self._fd, _USBTMC488_IOCTL_READ_STB, buf, True)
        except OSError as err:
            raise SCPIError(
                f"USBTMC488_IOCTL_READ_STB failed on {self.endpoint}: {err}"
            ) from err
        return buf[0]


__all__ = [
    "SCPIUSBTMCTransport",
]
