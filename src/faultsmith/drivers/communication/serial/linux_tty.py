# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Linux TTY serial transport built on ``pyserial``."""

from __future__ import annotations

__doc_title__ = "Linux TTY"

import os
import time
from typing import override

import serial

from faultsmith.core import requires_connection, validate_non_negative_finite
from faultsmith.drivers.misc.usb_utils import USBPort, resolve_tty_path

from .serial_base import (
    OverflowStrategy,
    ParityMode,
    SerialError,
    SerialInterface,
)

#: Mapping from FaultSmith parity codes to ``pyserial`` parity constants.
_PARITY_MAP: dict[str, str] = {
    "N": serial.PARITY_NONE,
    "E": serial.PARITY_EVEN,
    "O": serial.PARITY_ODD,
    "M": serial.PARITY_MARK,
    "S": serial.PARITY_SPACE,
}

#: Mapping from FaultSmith stop-bit counts to ``pyserial`` constants.
_STOPBITS_MAP: dict[int | float, float] = {
    1: serial.STOPBITS_ONE,
    1.5: serial.STOPBITS_ONE_POINT_FIVE,
    2: serial.STOPBITS_TWO,
}

#: Mapping from FaultSmith byte sizes to ``pyserial`` constants.
_BYTESIZE_MAP: dict[int, int] = {
    5: serial.FIVEBITS,
    6: serial.SIXBITS,
    7: serial.SEVENBITS,
    8: serial.EIGHTBITS,
}


class LinuxTTY(SerialInterface):
    """Serial transport over a Linux ``/dev/tty*`` device via ``pyserial``.

    Supports either a physical :class:`~faultsmith.drivers.misc.usb_utils.USBPort`
    (re-querying its live ``/dev/tty*`` node on every :meth:`connect` so USB
    power cycles and re-plugs are handled transparently) or an explicit TTY
    path, bare device name (e.g. ``"ttyUSB0"``), or USB serial ID substring.
    """

    #: Physical USB port when constructed from a ``USBPort``, else ``None``.
    _usb_port: USBPort | None

    #: Raw port string when constructed from a path or identifier, else ``None``.
    _raw_port: str | None

    #: Resolved ``/dev/tty*`` path for the active connection, or ``None``.
    _tty: str | None

    #: Underlying ``pyserial`` instance while connected, else ``None``.
    _serial: serial.Serial | None

    def __init__(
        self,
        port: USBPort | str | os.PathLike[str],
        *,
        baudrate: int = 115200,
        parity: ParityMode = "N",
        stopbits: int | float = 1,
        bytesize: int = 8,
        read_timeout: float = 1.0,
        write_timeout: float = 1.0,
        use_rx_thread: bool = True,
        rx_queue_size: int = 4096,
        overflow_strategy: OverflowStrategy = "block",
        encoding: str = "latin-1",
        label: str | None = None,
    ) -> None:
        """Initialize the Linux TTY transport without opening the device node.

        Args:
            port: Physical :class:`~faultsmith.drivers.misc.usb_utils.USBPort`,
                device path (e.g. ``"/dev/ttyUSB0"``), bare TTY name
                (``"ttyUSB0"``), or USB serial ID substring.
            baudrate: Communication speed in bits per second. Defaults to
                ``115200``.
            parity: Parity mode (``"N"``, ``"E"``, ``"O"``, ``"M"``, or
                ``"S"``). Defaults to ``"N"``.
            stopbits: Number of stop bits (``1``, ``1.5``, or ``2``). Defaults
                to ``1``.
            bytesize: Number of data bits (``5``, ``6``, ``7``, or ``8``).
                Defaults to ``8``.
            read_timeout: Default read timeout in seconds. Defaults to ``1.0``.
            write_timeout: Default write timeout in seconds. Defaults to
                ``1.0``.
            use_rx_thread: Whether to run a background RX harvesting thread.
                Defaults to ``True``.
            rx_queue_size: Maximum bytes stored in the software RX queue.
                Defaults to ``4096``.
            overflow_strategy: Queue overflow policy (``"block"``, ``"wrap"``,
                or ``"error"``). Defaults to ``"block"``.
            encoding: Character encoding for text helpers. Defaults to
                ``"latin-1"``.
            label: Optional custom logger label. Defaults to ``None``.

        Raises:
            ValueError: If ``port`` is blank or any serial setting is invalid.
        """
        if isinstance(port, USBPort):
            self._usb_port = port
            self._raw_port = None
        else:
            raw = os.fspath(port).strip()
            if not raw:
                raise ValueError("port must not be empty.")
            self._usb_port = None
            self._raw_port = raw

        super().__init__(
            port,
            baudrate=baudrate,
            parity=parity,
            stopbits=stopbits,
            bytesize=bytesize,
            read_timeout=read_timeout,
            write_timeout=write_timeout,
            use_rx_thread=use_rx_thread,
            rx_queue_size=rx_queue_size,
            overflow_strategy=overflow_strategy,
            encoding=encoding,
            label=label,
        )
        self._tty = None
        self._serial = None

    @property
    def usb_port(self) -> USBPort | None:
        """Physical :class:`USBPort` bound to this transport, if any."""
        return self._usb_port

    @property
    def tty(self) -> str | None:
        """Resolved TTY device node path for the active connection, or ``None``."""
        return self._tty

    def _resolve_target_tty(self) -> str:
        """Resolve the current target TTY device path for connection.

        Returns:
            Resolved device path string.
        """
        if self._usb_port is not None:
            return self._usb_port.tty()
        assert self._raw_port is not None
        if "/" not in self._raw_port and "://" not in self._raw_port:
            return resolve_tty_path(self._raw_port)
        return self._raw_port

    def _require_serial(self) -> serial.Serial:
        """Return the active ``pyserial.Serial`` handle or raise ``SerialError``.

        Returns:
            Open :class:`serial.Serial` handle.

        Raises:
            SerialError: If the underlying serial handle is not open.
        """
        if self._serial is None or not self._serial.is_open:
            raise SerialError(f"Serial port {self._tty or self._port!r} is not open.")
        return self._serial

    @override
    def _hardware_connect(self) -> None:
        tty_path = self._resolve_target_tty()
        try:
            self._serial = serial.Serial(
                port=tty_path,
                baudrate=self._baudrate,
                bytesize=_BYTESIZE_MAP[self._bytesize],
                parity=_PARITY_MAP[self._parity],
                stopbits=_STOPBITS_MAP[self._stopbits],
                timeout=0.0,
                write_timeout=self._write_timeout,
            )
        except (PermissionError, serial.SerialException) as err:
            self._serial = None
            self._tty = None
            if isinstance(err, PermissionError) or "permission" in str(err).lower():
                raise SerialError(
                    f"Permission denied opening serial port {tty_path!r}. "
                    "Grant access by adding your user to the 'dialout' group "
                    "(sudo usermod -aG dialout $USER) or installing a udev rule."
                ) from err
            raise SerialError(
                f"Failed to open serial port {tty_path!r}: {err}"
            ) from err
        self._tty = tty_path

    @override
    def _hardware_disconnect(self) -> None:
        handle = self._serial
        self._serial = None
        self._tty = None
        if handle is not None and handle.is_open:
            try:
                handle.close()
            except serial.SerialException as err:
                raise SerialError(f"Failed to close serial port: {err}") from err

    @override
    def _hardware_is_connected(self) -> bool:
        return self._serial is not None and bool(self._serial.is_open)

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        handle = self._require_serial()
        try:
            waiting = int(handle.in_waiting)
            if waiting <= 0:
                return b""
            read_len = waiting if num is None else min(num, waiting)
            return bytes(handle.read(read_len))
        except (serial.SerialException, OSError) as err:
            raise SerialError(f"Serial read failed on {self._tty!r}: {err}") from err

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        handle = self._require_serial()
        try:
            handle.write_timeout = timeout
            written = handle.write(data)
            return int(written) if written is not None else 0
        except serial.SerialTimeoutException as err:
            raise TimeoutError(f"Serial write timed out on {self._tty!r}.") from err
        except (serial.SerialException, OSError) as err:
            raise SerialError(f"Serial write failed on {self._tty!r}: {err}") from err

    @override
    def _hardware_in_waiting(self) -> int:
        handle = self._require_serial()
        try:
            return int(handle.in_waiting)
        except (serial.SerialException, OSError) as err:
            raise SerialError(
                f"Failed to query RX buffer on {self._tty!r}: {err}"
            ) from err

    @override
    def _hardware_out_waiting(self) -> int:
        handle = self._require_serial()
        try:
            return int(handle.out_waiting)
        except (serial.SerialException, OSError) as err:
            raise SerialError(
                f"Failed to query TX buffer on {self._tty!r}: {err}"
            ) from err

    @override
    def _hardware_flush_input(self) -> None:
        handle = self._require_serial()
        try:
            handle.reset_input_buffer()
        except (serial.SerialException, OSError) as err:
            raise SerialError(
                f"Failed to flush RX buffer on {self._tty!r}: {err}"
            ) from err

    @override
    def _hardware_flush_output(self) -> None:
        handle = self._require_serial()
        try:
            handle.reset_output_buffer()
        except (serial.SerialException, OSError) as err:
            raise SerialError(
                f"Failed to flush TX buffer on {self._tty!r}: {err}"
            ) from err

    @requires_connection
    def reset_dtr(self, duration: float = 0.1, *, flush_input: bool = True) -> None:
        """Pulse the DTR control line to trigger a hardware reset.

        Args:
            duration: Pulse width in seconds while DTR is asserted high.
                Defaults to ``0.1``.
            flush_input: Whether to purge RX buffers after pulsing DTR.
                Defaults to ``True``.

        Raises:
            ValueError: If ``duration`` is negative or non-finite.
            SerialError: If toggling DTR or flushing buffers fails.
        """
        duration_s = validate_non_negative_finite(duration, "duration")
        handle = self._require_serial()
        try:
            handle.dtr = True
            if duration_s > 0:
                time.sleep(duration_s)
            handle.dtr = False
        except (serial.SerialException, OSError) as err:
            raise SerialError(f"Failed to pulse DTR on {self._tty!r}: {err}") from err
        if flush_input:
            self.flush_input()


__all__ = ["LinuxTTY"]
