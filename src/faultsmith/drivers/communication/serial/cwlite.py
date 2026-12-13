# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""ChipWhisperer Lite / CW1200 USART serial transport driver.

This module bridges NewAE ChipWhisperer's vendor-USB SAM3U USART interface
(``scope._get_usart()``) into FaultSmith's :class:`SerialInterface` API. It
can wrap an already-open scope object or lazily open ``chipwhisperer.scope()``
on :meth:`~CWLiteSerial.connect`.

When the attached ChipWhisperer firmware exposes a USB CDC serial device
(``/dev/ttyACM*``), using that in combination with :class:`~.linux_tty.LinuxTTY`
is usually preferred over this vendor-USB USART transport:

* **Larger buffering & lower overrun risk**: The SAM3U USART interface relies
  on a small hardware RX buffer (128 or 200 bytes) that Python must poll
  frequently to avoid overruns. Over USB CDC, the Linux ``cdc_acm`` kernel
  driver continuously drains USB bulk transfers into a much larger kernel TTY
  buffer.
* **Host-side timeouts & tooling**: ``LinuxTTY`` supports host-side
  ``write_timeout`` and kernel TX buffer flushing, and works with standard
  Linux serial tools without requiring the ``chipwhisperer`` package.
"""

from __future__ import annotations

__doc_title__ = "ChipWhisperer Lite Serial"

import importlib
from collections.abc import Iterable
from typing import Any, Protocol, cast, override

from faultsmith.core import requires_connection, validate_positive_int

from .serial_base import (
    OverflowStrategy,
    ParityMode,
    SerialError,
    SerialInterface,
)

#: Maximum SAM3U hardware USART buffer size supported by ChipWhisperer firmware.
MAX_CW_BUFFER_SIZE: int = 200

#: Legacy SAM3U hardware USART buffer limit without ``SERIAL_200_BUFFER``.
LEGACY_CW_BUFFER_SIZE: int = 128

#: Mapping from FaultSmith parity codes to ChipWhisperer USART parity names.
_CW_PARITY_MAP: dict[str, str] = {
    "N": "none",
    "E": "even",
    "O": "odd",
}


class _CWUsbFeatureCheck(Protocol):
    """Protocol for ChipWhisperer USB handle feature probing."""

    def check_feature(self, feature: str) -> bool:
        """Return whether ``feature`` is supported by the attached firmware."""


class _CWUsart(Protocol):
    """Protocol matching ChipWhisperer's SAM3U ``USART`` interface."""

    xonxoff: bool

    @property
    def _usb(self) -> _CWUsbFeatureCheck:
        """Underlying USB handle exposing firmware feature checks."""

    @property
    def currently_xoff(self) -> bool:
        """Whether the transmitter is currently paused by XOFF."""

    def init(
        self,
        baud: int = ...,
        stopbits: int | float = ...,
        parity: str = ...,
    ) -> None:
        """Initialize USART framing parameters."""

    def inWaiting(self) -> int:
        """Return bytes waiting in the SAM3U RX buffer."""

    def in_waiting_tx(self) -> int | None:
        """Return bytes waiting in the SAM3U TX buffer."""

    def read(self, num: int, timeout: int = ...) -> Iterable[int]:
        """Read up to ``num`` bytes with ``timeout`` in milliseconds."""

    def write(self, data: bytes | str) -> int | None:
        """Transmit raw bytes or text over the USART."""

    def flush(self) -> None:
        """Discard pending bytes in the SAM3U RX buffer."""


class _CWScope(Protocol):
    """Protocol matching a ChipWhisperer scope exposing ``_get_usart()``."""

    def _get_usart(self) -> _CWUsart:
        """Return the underlying hardware USART interface."""

    def dis(self) -> Any:
        """Disconnect the scope when owned by FaultSmith."""


def _open_default_scope() -> _CWScope:
    """Import ``chipwhisperer`` lazily and open the first available scope.

    Returns:
        Opened ChipWhisperer scope object.

    Raises:
        ImportError: If the optional ``chipwhisperer`` package is not
            installed.
    """
    try:
        cw = importlib.import_module("chipwhisperer")
    except ImportError as err:
        raise ImportError(
            "The optional 'chipwhisperer' package is required when no scope is "
            "supplied. Install it with: pip install 'faultsmith[chipwhisperer]'"
        ) from err
    return cast(_CWScope, cw.scope())


class CWLiteSerial(SerialInterface):
    """Serial transport wrapping a ChipWhisperer Lite / CW1200 hardware USART.

    Unlike standard OS TTYs, the ChipWhisperer SAM3U USART has several hardware
    and driver limitations:

    * **Bounded RX buffer**: 128 bytes on older firmware, or 200 bytes when
      the ``SERIAL_200_BUFFER`` feature is present.
    * **Restricted framing**: Supports only ``"N"``, ``"E"``, and ``"O"``
      parity with 8-bit frames.
    * **No TX flush**: :meth:`flush_output` only validates connection state;
      ChipWhisperer's USART exposes only RX flushing.
    * **No write timeout**: ``write_timeout`` and per-call write timeouts are
      ignored by ``USART.write()``.

    When a ChipWhisperer USB CDC port (``/dev/ttyACM*``) is available, prefer
    :class:`~.linux_tty.LinuxTTY` for kernel-buffered USB bulk streaming and
    host-side write timeouts.
    """

    #: Caller-supplied ChipWhisperer scope, or ``None`` for lazy auto-open.
    _supplied_scope: _CWScope | None

    #: Active ChipWhisperer scope while connected, or ``None``.
    _scope: _CWScope | None

    #: Whether :attr:`_scope` was opened internally and should close on disconnect.
    _owns_scope: bool

    #: Active ChipWhisperer USART handle while connected, or ``None``.
    _usart: _CWUsart | None

    #: Explicitly configured SAM3U buffer size, or ``None`` to auto-detect on connect.
    _configured_buf_size: int | None

    #: Active SAM3U hardware RX buffer capacity in bytes.
    _buf_size: int

    #: Whether an overrun-risk warning has already been emitted for the current episode.
    _overrun_warned: bool

    def __init__(
        self,
        scope: _CWScope | None = None,
        *,
        baudrate: int = 38400,
        parity: ParityMode = "N",
        stopbits: int | float = 1,
        bytesize: int = 8,
        buf_size: int | None = None,
        read_timeout: float = 1.0,
        write_timeout: float = 1.0,
        use_rx_thread: bool = True,
        rx_queue_size: int = 4096,
        overflow_strategy: OverflowStrategy = "block",
        encoding: str = "latin-1",
        label: str | None = None,
    ) -> None:
        """Initialize the ChipWhisperer Lite USART transport without I/O.

        Args:
            scope: Optional pre-opened ChipWhisperer scope exposing
                ``_get_usart()``. When ``None``, ``chipwhisperer.scope()`` is
                imported lazily and opened during :meth:`connect`. Defaults to
                ``None``.
            baudrate: Communication speed in bits per second. Defaults to
                ``38400``.
            parity: Parity mode (``"N"``, ``"E"``, or ``"O"``). Defaults to
                ``"N"``.
            stopbits: Number of stop bits (``1``, ``1.5``, or ``2``). Defaults
                to ``1``.
            bytesize: Data bit width; ChipWhisperer USART supports only ``8``.
                Defaults to ``8``.
            buf_size: Expected SAM3U hardware RX buffer size (``1..200``), or
                ``None`` to auto-detect from firmware on :meth:`connect`
                (``200`` when ``SERIAL_200_BUFFER`` is present, else ``128``;
                reports ``128`` before connecting). Defaults to ``None``.
            read_timeout: Default read timeout in seconds. Defaults to ``1.0``.
            write_timeout: Default write timeout in seconds. Accepted for
                :class:`SerialInterface` compatibility but ignored because
                ChipWhisperer's ``USART.write()`` has no timeout parameter.
                Defaults to ``1.0``.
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
            ValueError: If ``parity`` is not supported by ChipWhisperer,
                ``bytesize != 8``, ``buf_size`` exceeds ``200``, or any base
                serial setting is invalid.
        """
        if parity not in _CW_PARITY_MAP:
            raise ValueError(
                "ChipWhisperer USART parity must be one of "
                f"{sorted(_CW_PARITY_MAP)}, got {parity!r}."
            )
        if isinstance(bytesize, bool) or bytesize != 8:
            raise ValueError(
                f"ChipWhisperer USART only supports 8 data bits, got {bytesize!r}."
            )
        configured_buf_size: int | None = None
        if buf_size is not None:
            configured_buf_size = validate_positive_int(buf_size, "buf_size")
            if configured_buf_size > MAX_CW_BUFFER_SIZE:
                raise ValueError(
                    f"ChipWhisperer USART buf_size limited to {MAX_CW_BUFFER_SIZE}, "
                    f"got {configured_buf_size}."
                )

        super().__init__(
            scope,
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
        self._supplied_scope = scope
        self._scope = None
        self._owns_scope = False
        self._usart = None
        self._configured_buf_size = configured_buf_size
        self._buf_size = (
            LEGACY_CW_BUFFER_SIZE
            if configured_buf_size is None
            else configured_buf_size
        )
        self._overrun_warned = False

    @property
    @override
    def hardware_rx_buffer_size(self) -> int:
        return self._buf_size

    def _require_usart(self) -> _CWUsart:
        """Return the active USART handle or raise :class:`SerialError`.

        Returns:
            Initialized ChipWhisperer USART handle.

        Raises:
            SerialError: If the USART handle is not initialized.
        """
        if self._usart is None:
            raise SerialError("ChipWhisperer USART is not connected.")
        return self._usart

    @override
    def _hardware_connect(self) -> None:
        if self._supplied_scope is not None:
            scope = self._supplied_scope
            owns_scope = False
        else:
            try:
                scope = _open_default_scope()
            except ImportError:
                raise
            except Exception as err:
                raise SerialError(f"Failed to open ChipWhisperer scope: {err}") from err
            owns_scope = True

        try:
            usart = scope._get_usart()
            usart.init(
                baud=self._baudrate,
                stopbits=self._stopbits,
                parity=_CW_PARITY_MAP[self._parity],
            )
            if self._configured_buf_size is None:
                resolved_buf_size = (
                    MAX_CW_BUFFER_SIZE
                    if usart._usb.check_feature("SERIAL_200_BUFFER")
                    else LEGACY_CW_BUFFER_SIZE
                )
            else:
                if (
                    self._configured_buf_size > LEGACY_CW_BUFFER_SIZE
                    and not usart._usb.check_feature("SERIAL_200_BUFFER")
                ):
                    raise ValueError(
                        "ChipWhisperer firmware lacks SERIAL_200_BUFFER; "
                        f"maximum buf_size is {LEGACY_CW_BUFFER_SIZE}, "
                        f"got {self._configured_buf_size}."
                    )
                resolved_buf_size = self._configured_buf_size
        except ValueError:
            if owns_scope:
                scope.dis()
            raise
        except Exception as err:
            if owns_scope:
                scope.dis()
            raise SerialError(
                f"Failed to initialize ChipWhisperer USART: {err}"
            ) from err

        self._scope = scope
        self._owns_scope = owns_scope
        self._usart = usart
        self._buf_size = resolved_buf_size
        self._overrun_warned = False

    @override
    def _hardware_disconnect(self) -> None:
        scope = self._scope
        owns_scope = self._owns_scope
        self._usart = None
        self._scope = None
        self._owns_scope = False
        self._overrun_warned = False
        self._buf_size = (
            LEGACY_CW_BUFFER_SIZE
            if self._configured_buf_size is None
            else self._configured_buf_size
        )
        if owns_scope and scope is not None:
            try:
                scope.dis()
            except Exception as err:
                raise SerialError(
                    f"Failed to disconnect ChipWhisperer scope: {err}"
                ) from err

    @override
    def _hardware_is_connected(self) -> bool:
        return self._usart is not None

    @override
    def _hardware_in_waiting(self) -> int:
        usart = self._require_usart()
        try:
            waiting = int(usart.inWaiting())
        except Exception as err:
            raise SerialError(
                f"Failed to query ChipWhisperer RX buffer: {err}"
            ) from err
        if waiting >= (self._buf_size - 1):
            if not self._overrun_warned:
                self._overrun_warned = True
                self._logger.warning(
                    "SAM3U serial buffer overrun risk (%d/%d bytes waiting)",
                    waiting,
                    self._buf_size,
                )
        else:
            self._overrun_warned = False
        return waiting

    @override
    def _hardware_out_waiting(self) -> int:
        usart = self._require_usart()
        try:
            return int(usart.in_waiting_tx() or 0)
        except Exception as err:
            raise SerialError(
                f"Failed to query ChipWhisperer TX buffer: {err}"
            ) from err

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        usart = self._require_usart()
        waiting = self._hardware_in_waiting()
        if waiting <= 0:
            return b""
        read_len = waiting if num is None else min(num, waiting)
        timeout_ms = max(1, round(timeout * 1000)) if timeout > 0 else 1
        try:
            return bytes(usart.read(read_len, timeout_ms))
        except Exception as err:
            raise SerialError(f"ChipWhisperer USART read failed: {err}") from err

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        usart = self._require_usart()
        try:
            usart.write(data)
        except Exception as err:
            raise SerialError(f"ChipWhisperer USART write failed: {err}") from err
        return len(data)

    @override
    def _hardware_flush_input(self) -> None:
        usart = self._require_usart()
        try:
            usart.flush()
        except Exception as err:
            raise SerialError(
                f"Failed to flush ChipWhisperer RX buffer: {err}"
            ) from err
        self._overrun_warned = False

    @override
    def _hardware_flush_output(self) -> None:
        # ChipWhisperer USART exposes only RX flush(); validate connection state.
        self._require_usart()

    @property
    @requires_connection
    def xonxoff(self) -> bool:
        """Whether XON/XOFF software flow control is enabled.

        Raises:
            SerialError: If querying or updating the USART fails.
        """
        usart = self._require_usart()
        try:
            return bool(usart.xonxoff)
        except Exception as err:
            raise SerialError(
                f"Failed to read ChipWhisperer xonxoff state: {err}"
            ) from err

    @xonxoff.setter
    @requires_connection
    def xonxoff(self, enable: bool) -> None:
        usart = self._require_usart()
        try:
            usart.xonxoff = bool(enable)
        except Exception as err:
            raise SerialError(
                f"Failed to set ChipWhisperer xonxoff state: {err}"
            ) from err

    @property
    @requires_connection
    def currently_xoff(self) -> bool:
        """Whether the transmitter is currently paused by XOFF."""
        usart = self._require_usart()
        try:
            return bool(usart.currently_xoff)
        except Exception as err:
            raise SerialError(
                f"Failed to read ChipWhisperer currently_xoff state: {err}"
            ) from err


__all__ = [
    "CWLiteSerial",
    "LEGACY_CW_BUFFER_SIZE",
    "MAX_CW_BUFFER_SIZE",
]
