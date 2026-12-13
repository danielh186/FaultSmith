# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract serial transport with synchronized background buffering.

This module defines :class:`SerialInterface`, the common abstract base class
for serial transports such as :class:`~.linux_tty.LinuxTTY` and
:class:`~.cwlite.CWLiteSerial`, together with :class:`SerialError` for
hardware and transport faults. Subclasses implement the private ``_hardware_*``
hooks without managing locking, timeouts, or software RX queueing.
"""

from __future__ import annotations

__doc_title__ = "Serial Interface"

import codecs
import collections
import os
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from itertools import islice
from types import TracebackType
from typing import Any, Literal, Self, cast, get_args

from faultsmith.core import (
    requires_connection,
    tag_errors,
    validate_int,
    validate_non_negative_finite,
    validate_positive_finite,
    validate_positive_int,
)
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.log import SourceLogger, fmt, get_logger

from ..utils import BytesCompatible, convert_to_bytes

#: Policy applied when the :class:`SerialInterface` software RX queue reaches capacity:
#: * ``"block"``: Leave excess bytes in the hardware buffer until read.
#: * ``"wrap"``: Overwrite the oldest buffered bytes in the queue.
#: * ``"error"``: Raise :class:`BufferError` when excess bytes arrive.
type OverflowStrategy = Literal["block", "wrap", "error"]

#: Supported serial parity modes (none, even, odd, mark, space).
type ParityMode = Literal["N", "E", "O", "M", "S"]

#: Valid overflow strategies for the software receive queue.

#: Valid stop-bit counts.
VALID_STOPBITS: frozenset[int | float] = frozenset({1, 1.5, 2})

#: Valid data-bit widths.
VALID_BYTESIZES: frozenset[int] = frozenset({5, 6, 7, 8})

_VALID_OVERFLOW_STRATEGIES: frozenset[str] = frozenset(
    get_args(OverflowStrategy.__value__)
)

#: Valid parity bit identifiers.
_VALID_PARITIES: frozenset[str] = frozenset(get_args(ParityMode.__value__))

#: Foreground poll interval in seconds for TX drain and non-threaded RX waits.
_POLL_INTERVAL: float = 0.005

#: Background RX thread poll interval in seconds when no hardware bytes are ready.
_RX_THREAD_POLL_INTERVAL: float = 0.01

#: Default join timeout in seconds when stopping the background RX thread.
_DEFAULT_JOIN_TIMEOUT: float = 2.0

#: Stop condition accepted by :meth:`SerialInterface.read_until`:
#:
#: * :data:`~..utils.BytesCompatible`: Non-empty byte terminator sequence
#:   matched against the trailing received bytes.
#: * ``Callable[[bytes], bool]``: Predicate receiving the accumulated ``bytes``
#:   snapshot after each byte and returning ``True`` when reading should stop.
type ReadUntilTarget = BytesCompatible | Callable[[bytes], bool]


class SerialError(OSError):
    """Raised when a serial transport operation fails at the hardware layer."""


def _port_instance_id(port: Any) -> str:
    """Derive a concise log ``instance_id`` from ``port``.

    Args:
        port: Transport target passed to :class:`SerialInterface`.

    Returns:
        Short identifier string for :func:`~faultsmith.log.get_logger`, or
        ``""`` when no compact identifier applies.
    """
    if isinstance(port, USBPort):
        return port.name
    if isinstance(port, (str, os.PathLike)):
        return os.fspath(port).strip()
    return ""


class SerialInterface(ABC):
    """Abstract base class for synchronized serial communication.

    Manages connection lifecycle, parameter validation, structured wire logging
    (:class:`~faultsmith.log.fmt.Tx` / :class:`~faultsmith.log.fmt.Rx`),
    optional background RX harvesting, and non-destructive peeking.

    Subclasses implement the abstract ``_hardware_*`` hooks to adapt a concrete
    transport such as ``pyserial`` or ChipWhisperer USART.
    """

    #: Structured component logger for this serial interface.
    _logger: SourceLogger

    #: Software connection state flag.
    _is_connected: bool

    #: Target port handle, path, or backend object.
    _port: Any

    #: Serial baudrate in bits per second.
    _baudrate: int

    #: Parity setting (``"N"``, ``"E"``, ``"O"``, ``"M"``, or ``"S"``).
    _parity: ParityMode

    #: Number of stop bits (``1``, ``1.5``, or ``2``).
    _stopbits: int | float

    #: Number of data bits per byte (``5``, ``6``, ``7``, or ``8``).
    _bytesize: int

    #: Text encoding used by :meth:`read`, :meth:`peek`, and :meth:`write_line`.
    #: Accepts any Python text encoding name or alias recognized by
    #: :func:`codecs.lookup` (for example ``"latin-1"``, ``"utf-8"``, ``"ascii"``)
    _encoding: str

    #: Default read timeout in seconds.
    _read_timeout: float

    #: Default write timeout in seconds.
    _write_timeout: float

    #: Whether a background thread harvests hardware RX bytes continuously.
    _use_rx_thread: bool

    #: Background RX harvesting thread, or ``None`` when stopped.
    _rx_thread: threading.Thread | None

    #: Capacity of the internal software RX queue in bytes.
    _rx_queue_size: int

    #: Software receive queue holding buffered byte values (``0..255``).
    _rx_queue: collections.deque[int]

    #: Software RX queue overflow strategy (``"block"``, ``"wrap"``, ``"error"``).
    _overflow_strategy: OverflowStrategy

    #: Lock protecting :attr:`_rx_queue` and serialized RX hardware access.
    _rx_lock: threading.Lock

    #: Condition on :attr:`_rx_lock` waking blocked readers immediately when RX
    #: bytes arrive, an error occurs, or shutdown begins.
    _rx_cond: threading.Condition

    #: Shutdown event waking the RX thread immediately from its idle wait and
    #: signalling both the RX loop and readers to stop on disconnect.
    _stop_event: threading.Event

    #: Exception captured inside the background RX thread (for example
    #: :class:`BufferError` or :class:`SerialError`), stored so the next read
    #: or peek surfaces it on the caller's thread instead of failing silently.
    _rx_error: BaseException | None

    #: Join timeout in seconds when waiting for the background RX thread to exit.
    _rx_thread_join_timeout: float

    def __init__(
        self,
        port: Any,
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
        """Initialize the serial transport configuration without opening I/O.

        Args:
            port: Target port path, :class:`~faultsmith.drivers.misc.usb_utils.USBPort`,
                or backend handle used by the subclass.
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
            use_rx_thread: Whether to run a background RX harvesting thread
                while connected. Defaults to ``True``.
            rx_queue_size: Maximum bytes stored in the software RX queue.
                Defaults to ``4096``.
            overflow_strategy: Queue overflow policy (``"block"``, ``"wrap"``,
                or ``"error"``). Defaults to ``"block"``.
            encoding: Character encoding used by :meth:`read`, :meth:`peek`, and
                :meth:`write_line`. Accepts any Python text encoding name or
                alias recognized by :func:`codecs.lookup` (for example
                ``"latin-1"``, ``"utf-8"``, ``"ascii"``, or ``"cp1252"``).
                Defaults to ``"latin-1"``.
            label: Optional custom logger label. Defaults to ``None``.

        Raises:
            ValueError: If any serial setting, timeout, queue size, overflow
                strategy, or encoding is invalid.
        """
        self._logger = get_logger(
            self, instance_id=_port_instance_id(port), label=label
        )

        self._port = port
        self._baudrate = validate_positive_int(baudrate, "baudrate")
        if parity not in _VALID_PARITIES:
            raise ValueError(
                f"parity must be one of {sorted(_VALID_PARITIES)}, got {parity!r}."
            )
        self._parity = parity

        if isinstance(stopbits, bool) or stopbits not in VALID_STOPBITS:
            raise ValueError(
                f"stopbits must be one of {sorted(VALID_STOPBITS)}, got {stopbits!r}."
            )
        self._stopbits = stopbits

        if isinstance(bytesize, bool) or bytesize not in VALID_BYTESIZES:
            raise ValueError(
                f"bytesize must be one of {sorted(VALID_BYTESIZES)}, got {bytesize!r}."
            )
        self._bytesize = bytesize

        self._read_timeout = validate_positive_finite(read_timeout, "read_timeout")
        self._write_timeout = validate_positive_finite(write_timeout, "write_timeout")
        self._use_rx_thread = bool(use_rx_thread)
        self._rx_queue_size = validate_positive_int(rx_queue_size, "rx_queue_size")

        if overflow_strategy not in _VALID_OVERFLOW_STRATEGIES:
            raise ValueError(
                "overflow_strategy must be one of "
                f"{sorted(_VALID_OVERFLOW_STRATEGIES)}, got {overflow_strategy!r}."
            )
        self._overflow_strategy = overflow_strategy

        try:
            codecs.lookup(encoding)
        except LookupError as err:
            raise ValueError(f"Unknown text encoding {encoding!r}.") from err
        self._encoding = encoding

        self._is_connected = False
        self._rx_queue = self._make_queue()
        self._rx_lock = threading.Lock()
        self._rx_cond = threading.Condition(self._rx_lock)
        self._stop_event = threading.Event()
        self._rx_thread = None
        self._rx_error = None
        self._rx_thread_join_timeout = _DEFAULT_JOIN_TIMEOUT

    def _make_queue(self) -> collections.deque[int]:
        """Create a fresh software RX queue matching :attr:`overflow_strategy`.

        Returns:
            Empty ``deque`` configured with optional ``maxlen`` for wrapping.
        """
        maxlen = self._rx_queue_size if self._overflow_strategy == "wrap" else None
        return collections.deque(maxlen=maxlen)

    # ------------------------------------------------------------------------ #
    #                        Configuration Properties                          #
    # ------------------------------------------------------------------------ #

    @property
    def port(self) -> Any:
        """Configured port handle, path, or backend object."""
        return self._port

    @property
    def baudrate(self) -> int:
        """Configured serial baudrate in bits per second."""
        return self._baudrate

    @property
    def parity(self) -> ParityMode:
        """Configured parity setting (``"N"``, ``"E"``, ``"O"``, ``"M"``, ``"S"``)."""
        return self._parity

    @property
    def stopbits(self) -> int | float:
        """Configured stop-bit count (``1``, ``1.5``, or ``2``)."""
        return self._stopbits

    @property
    def bytesize(self) -> int:
        """Configured data-bit width (``5``, ``6``, ``7``, or ``8``)."""
        return self._bytesize

    @property
    def read_timeout(self) -> float:
        """Default read timeout in seconds."""
        return self._read_timeout

    @property
    def write_timeout(self) -> float:
        """Default write timeout in seconds."""
        return self._write_timeout

    @property
    def use_rx_thread(self) -> bool:
        """Whether a background RX harvesting thread runs while connected."""
        return self._use_rx_thread

    @property
    def rx_queue_size(self) -> int:
        """Capacity of the internal software RX queue in bytes."""
        return self._rx_queue_size

    @property
    def overflow_strategy(self) -> OverflowStrategy:
        """Policy applied when the software RX queue reaches capacity.

        * ``"block"``: Leave excess bytes in the hardware buffer until read.
        * ``"wrap"``: Overwrite the oldest buffered bytes in the queue.
        * ``"error"``: Raise :class:`BufferError` when excess bytes arrive.
        """
        return self._overflow_strategy

    @property
    def encoding(self) -> str:
        """Character encoding used by text helpers.

        Used by :meth:`read`, :meth:`peek`, and :meth:`write_line`. Accepts any
        Python text encoding name or alias recognized by :func:`codecs.lookup`
        (for example ``"latin-1"``, ``"utf-8"``, ``"ascii"``, or ``"cp1252"``).
        """
        return self._encoding

    # ------------------------------------------------------------------------ #
    #                           Connection Lifecycle                           #
    # ------------------------------------------------------------------------ #

    @property
    def is_connected(self) -> bool:
        """Whether the interface and underlying hardware link are active."""
        return self._is_connected and self._hardware_is_connected()

    def __enter__(self) -> Self:
        """Open the serial connection if not already connected.

        Returns:
            The connected :class:`SerialInterface` instance.
        """
        if not self.is_connected:
            self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Disconnect cleanly when exiting a ``with`` block.

        Args:
            exc_type: Exception class raised inside the block, if any.
            exc_val: Exception instance raised inside the block, if any.
            exc_tb: Traceback raised inside the block, if any.
        """
        if self._is_connected:
            self.disconnect()

    @tag_errors
    def connect(self) -> None:
        """Open the hardware transport and start the optional RX thread."""
        if self.is_connected:
            return
        self._stop_rx_thread()
        self._hardware_connect()
        with self._rx_cond:
            self._rx_queue.clear()
            self._rx_error = None
            self._is_connected = True
            self._stop_event.clear()
        if self._use_rx_thread:
            self._start_rx_thread()
        self._logger.debug("Connected (baudrate=%d)", self._baudrate)

    @tag_errors
    def disconnect(self) -> None:
        """Stop the background RX thread, close hardware, and clear buffers."""
        self._stop_rx_thread()
        try:
            self._hardware_disconnect()
        finally:
            with self._rx_cond:
                self._is_connected = False
                self._rx_queue.clear()
                self._rx_error = None
                self._rx_cond.notify_all()
        self._logger.debug("Disconnected")

    # ------------------------------------------------------------------------ #
    #                            Thread Management                             #
    # ------------------------------------------------------------------------ #

    def _start_rx_thread(self) -> None:
        """Start the daemon RX harvesting thread if not already running."""
        if self._rx_thread is not None and self._rx_thread.is_alive():
            return
        self._stop_event.clear()
        thread = threading.Thread(
            target=self._read_loop,
            name=f"{self._logger.source}-rx",
            daemon=True,
        )
        self._rx_thread = thread
        thread.start()

    def _stop_rx_thread(self) -> None:
        """Signal the background RX thread to exit and wait for termination."""
        self._stop_event.set()
        with self._rx_cond:
            self._rx_cond.notify_all()
        thread = self._rx_thread
        if thread is not None and thread.is_alive():
            if thread is not threading.current_thread():
                thread.join(timeout=self._rx_thread_join_timeout)
        self._rx_thread = None

    def _read_loop(self) -> None:
        """Continuously harvest bytes from hardware into the software queue."""
        try:
            while (
                not self._stop_event.is_set()
                and self._is_connected
                and self._hardware_is_connected()
            ):
                try:
                    bytes_read = self._read_to_queue()
                except BufferError as err:
                    with self._rx_cond:
                        self._rx_error = err
                        self._rx_cond.notify_all()
                        while (
                            self._rx_error is not None
                            and not self._stop_event.is_set()
                            and self._is_connected
                        ):
                            self._rx_cond.wait(timeout=_RX_THREAD_POLL_INTERVAL)
                    continue
                except Exception as err:
                    with self._rx_cond:
                        self._rx_error = err
                        self._rx_cond.notify_all()
                    self._logger.warning("RX thread stopped after error: %s", err)
                    break
                if bytes_read == 0:
                    self._stop_event.wait(_RX_THREAD_POLL_INTERVAL)
        finally:
            with self._rx_cond:
                self._rx_cond.notify_all()

    # ------------------------------------------------------------------------ #
    #                            Buffer Inspection                             #
    # ------------------------------------------------------------------------ #

    @property
    @requires_connection
    def rx_queue_waiting(self) -> int:
        """Number of bytes currently buffered in the software RX queue."""
        with self._rx_cond:
            return len(self._rx_queue)

    @property
    @requires_connection
    def in_waiting(self) -> int:
        """Total bytes waiting in the software RX queue and hardware buffer."""
        with self._rx_cond:
            return len(self._rx_queue) + self._hardware_in_waiting()

    @property
    @requires_connection
    def out_waiting(self) -> int:
        """Number of bytes waiting in the hardware transmit buffer."""
        return self._hardware_out_waiting()

    # ------------------------------------------------------------------------ #
    #                              I/O Operations                              #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def flush_input(self) -> None:
        """Discard all pending bytes from hardware and software RX buffers."""
        with self._rx_cond:
            self._hardware_flush_input()
            self._rx_queue.clear()
            self._rx_error = None
            self._rx_cond.notify_all()

    @requires_connection
    def flush_output(self) -> None:
        """Discard all pending bytes from the hardware transmit buffer."""
        self._hardware_flush_output()

    @requires_connection
    def write(
        self,
        data: BytesCompatible,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> int:
        """Transmit ``data`` over the serial interface.

        Args:
            data: Payload normalized via :func:`~..utils.convert_to_bytes`.
            wait: If ``True``, wait until the hardware TX buffer empties or
                ``timeout`` expires. Defaults to ``True``.
            timeout: Maximum seconds to allow for the write and optional TX
                drain. Uses :attr:`write_timeout` when ``None``. Defaults to
                ``None``.

        Returns:
            Number of bytes accepted by the hardware driver.

        Raises:
            ValueError: If ``timeout`` is non-positive or non-finite, or
                ``data`` fails byte conversion.
            TypeError: If ``data`` or ``timeout`` has an unsupported type.
            TimeoutError: If the driver writes fewer bytes than ``data``, or
                ``wait`` is ``True`` and the TX buffer does not drain before
                ``timeout`` expires.
            SerialError: If the underlying transport fails.
        """
        timeout_s = validate_positive_finite(
            self._write_timeout if timeout is None else timeout,
            "timeout",
        )
        payload = convert_to_bytes(data)
        if not payload:
            return 0

        self._logger.debug(fmt.Tx(payload))
        deadline = time.monotonic() + timeout_s
        written = self._hardware_write(payload, timeout=timeout_s)
        if written < len(payload):
            raise TimeoutError(
                f"Short serial write: wrote {written} of {len(payload)} bytes "
                f"within {timeout_s:.3f}s."
            )

        if not wait:
            return written

        while (pending := self._hardware_out_waiting()) > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Write timed out after {timeout_s:.3f}s with {pending} bytes "
                    "still pending in TX buffer."
                )
            time.sleep(min(_POLL_INTERVAL, remaining))

        return written

    @requires_connection
    def _read_to_queue(self, num: int | None = None) -> int:
        """Move currently available hardware RX bytes into the software queue.

        Args:
            num: Optional upper limit on bytes to harvest. Reads all bytes
                currently waiting in hardware when ``None``. Defaults to
                ``None``.

        Returns:
            Number of bytes appended to the software RX queue.
        """
        with self._rx_cond:
            return self._read_to_queue_locked(num=num)

    def _read_to_queue_locked(self, num: int | None = None) -> int:
        """Harvest available hardware bytes while holding :attr:`_rx_cond`.

        Args:
            num: Optional upper limit on bytes to harvest. Defaults to
                ``None``.

        Returns:
            Number of bytes appended to the software RX queue.

        Raises:
            BufferError: If :attr:`overflow_strategy` is ``"error"`` and
                incoming bytes exceed free software queue capacity.
        """
        hardware_pending = self._hardware_in_waiting()
        if hardware_pending <= 0:
            return 0

        requested = hardware_pending if num is None else min(num, hardware_pending)
        if requested <= 0:
            return 0

        space_available = self._rx_queue_size - len(self._rx_queue)

        if self._overflow_strategy == "wrap":
            read_size = requested
        elif self._overflow_strategy == "error":
            if space_available <= 0:
                raise BufferError(
                    f"Software RX queue full ({self._rx_queue_size} bytes); "
                    f"{requested} excess bytes pending in hardware."
                )
            read_size = min(requested, space_available)
        else:
            if space_available <= 0:
                return 0
            read_size = min(requested, space_available)

        data = self._hardware_read(read_size, timeout=0.0)
        if not data:
            return 0

        if self._overflow_strategy == "wrap" and len(data) > space_available:
            dropped = len(data) - space_available
            self._logger.warning(
                "Software RX queue overflow: dropped %d oldest bytes", dropped
            )

        self._logger.debug(fmt.Rx(data))
        self._rx_queue.extend(data)
        self._rx_cond.notify_all()
        return len(data)

    def _pop_rx_error_locked(self) -> BaseException | None:
        """Pop and return any pending background RX exception under lock.

        Returns:
            Captured exception if one occurred, else ``None``.
        """
        err = self._rx_error
        if err is not None:
            self._rx_error = None
            self._rx_cond.notify_all()
        return err

    @requires_connection
    def read_bytes(self, num: int | None = None, timeout: float | None = None) -> bytes:
        """Read bytes from the serial interface.

        When ``num`` is given, reads until ``num`` bytes are collected or
        ``timeout`` expires. When ``num`` is ``None``, collects bytes arriving
        until ``timeout`` expires (use ``timeout=0.0`` to drain only currently
        buffered bytes without waiting).

        Args:
            num: Exact number of bytes to read, or ``None`` to collect all
                bytes arriving within ``timeout``. Defaults to ``None``.
            timeout: Maximum seconds to wait. Uses :attr:`read_timeout` when
                ``None``. Defaults to ``None``.

        Returns:
            Bytes read (may be shorter than ``num`` if ``timeout`` expires).

        Raises:
            TypeError: If ``num`` is not an ``int`` (or is a ``bool``), or
                ``timeout`` is not a real number.
            ValueError: If ``num`` is negative, or ``timeout`` is negative or
                non-finite.
            SerialError: If the underlying transport fails.
            BufferError: If ``overflow_strategy == "error"`` was triggered.
        """
        if num is not None:
            num = validate_int(num, "num", min_value=0)

        timeout_s = validate_non_negative_finite(
            self._read_timeout if timeout is None else timeout,
            "timeout",
        )
        if num == 0:
            return b""

        deadline = time.monotonic() + timeout_s
        result = bytearray()

        with self._rx_cond:
            while num is None or len(result) < num:
                while self._rx_queue and (num is None or len(result) < num):
                    result.append(self._rx_queue.popleft())

                if num is not None and len(result) >= num:
                    break

                if not self._use_rx_thread:
                    needed = None if num is None else num - len(result)
                    try:
                        harvested = self._read_to_queue_locked(num=needed)
                    except SerialError as err:
                        if result:
                            self._rx_error = err
                            break
                        raise
                    if harvested > 0:
                        continue

                if self._rx_error is not None:
                    if result:
                        break
                    err = self._pop_rx_error_locked()
                    assert err is not None
                    raise err

                remaining = deadline - time.monotonic()
                if (
                    remaining <= 0
                    or self._stop_event.is_set()
                    or not self._is_connected
                ):
                    break

                wait_time = (
                    remaining if self._use_rx_thread else min(_POLL_INTERVAL, remaining)
                )
                self._rx_cond.wait(timeout=wait_time)

        return bytes(result)

    @requires_connection
    def read(self, num: int | None = None, timeout: float | None = None) -> str:
        """Read bytes via :meth:`read_bytes` and decode using :attr:`encoding`.

        Args:
            num: Number of bytes to read, or ``None`` to read until timeout.
                Defaults to ``None``.
            timeout: Maximum seconds to wait. Uses :attr:`read_timeout` when
                ``None``. Defaults to ``None``.

        Returns:
            Decoded string received from the interface.
        """
        return self.read_bytes(num=num, timeout=timeout).decode(self._encoding)

    @requires_connection
    def peek_bytes(self, num: int | None = None, timeout: float | None = None) -> bytes:
        """Inspect upcoming RX bytes without removing them from the queue.

        When ``num`` is ``None``, returns buffered bytes immediately if any are
        available, or waits up to ``timeout`` for at least one byte to arrive.

        Args:
            num: Number of bytes to peek, or ``None`` to inspect all currently
                available bytes. Defaults to ``None``.
            timeout: Maximum seconds to wait if not enough bytes are buffered.
                Uses :attr:`read_timeout` when ``None``. Defaults to ``None``.

        Returns:
            Peeked bytes without consuming them from the RX queue.

        Raises:
            TypeError: If ``num`` is not an ``int`` (or is a ``bool``), or
                ``timeout`` is not a real number.
            ValueError: If ``num`` is negative, or ``timeout`` is negative or
                non-finite.
            SerialError: If the underlying transport fails.
            BufferError: If ``overflow_strategy == "error"`` was triggered.
        """
        if num is not None:
            num = validate_int(num, "num", min_value=0)

        timeout_s = validate_non_negative_finite(
            self._read_timeout if timeout is None else timeout,
            "timeout",
        )
        if num == 0:
            return b""

        deadline = time.monotonic() + timeout_s

        with self._rx_cond:
            while True:
                if not self._use_rx_thread:
                    self._read_to_queue_locked()

                q_len = len(self._rx_queue)
                enough = q_len >= num if num is not None else q_len > 0
                if enough:
                    end = q_len if num is None else min(num, q_len)
                    return bytes(islice(self._rx_queue, end))

                if self._rx_error is not None:
                    if q_len > 0:
                        return bytes(self._rx_queue)
                    err = self._pop_rx_error_locked()
                    assert err is not None
                    raise err

                remaining = deadline - time.monotonic()
                if (
                    remaining <= 0
                    or self._stop_event.is_set()
                    or not self._is_connected
                ):
                    end = q_len if num is None else min(num, q_len)
                    return bytes(islice(self._rx_queue, end))

                wait_time = (
                    remaining if self._use_rx_thread else min(_POLL_INTERVAL, remaining)
                )
                self._rx_cond.wait(timeout=wait_time)

    @requires_connection
    def peek(self, num: int | None = None, timeout: float | None = None) -> str:
        """Peek at upcoming data without consuming it, decoded as a string.

        Args:
            num: Number of bytes to peek, or ``None`` to peek all available
                bytes. Defaults to ``None``.
            timeout: Maximum seconds to wait. Uses :attr:`read_timeout` when
                ``None``. Defaults to ``None``.

        Returns:
            Decoded string preview of upcoming RX data.
        """
        return self.peek_bytes(num=num, timeout=timeout).decode(self._encoding)

    @requires_connection
    def read_until(
        self,
        sequence: ReadUntilTarget | Sequence[ReadUntilTarget],
        timeout: float | None = None,
    ) -> bytes:
        """Read bytes until a target sequence or predicate is satisfied.

        Consumes bytes up to and including the matching byte, leaving any
        subsequent bytes buffered in the RX queue. If ``TimeoutError`` or an RX
        error is raised before a match, unmatched bytes are restored to the RX
        queue.

        Args:
            sequence: Byte-compatible terminator, a predicate taking ``bytes``
                and returning ``bool``, or a non-empty sequence of targets and
                predicates.
            timeout: Maximum seconds to wait for a match. Uses
                :attr:`read_timeout` when ``None``. Defaults to ``None``.

        Returns:
            All bytes read up to and including the matching terminator.

        Raises:
            TypeError: If ``timeout`` is not a real number or a byte target has
                an unsupported type.
            ValueError: If ``sequence`` is empty, contains an empty byte
                target, or ``timeout`` is negative or non-finite.
            TimeoutError: If no match occurs before ``timeout`` expires.
            SerialError: If the underlying transport fails.
            BufferError: If ``overflow_strategy == "error"`` was triggered.
        """
        raw_targets: Sequence[ReadUntilTarget]
        if isinstance(sequence, (list, tuple)):
            if not sequence:
                raise ValueError("sequence must not be empty.")
            raw_targets = cast(Sequence[ReadUntilTarget], sequence)
        else:
            raw_targets = [cast(ReadUntilTarget, sequence)]

        predicates: list[Callable[[bytes], bool]] = []
        byte_targets: list[bytes] = []
        for target in raw_targets:
            if callable(target):
                predicates.append(cast(Callable[[bytes], bool], target))
            else:
                converted = convert_to_bytes(target)
                if not converted:
                    raise ValueError("Byte terminator sequence must not be empty.")
                byte_targets.append(converted)

        timeout_s = validate_non_negative_finite(
            self._read_timeout if timeout is None else timeout,
            "timeout",
        )
        deadline = time.monotonic() + timeout_s
        matched = bytearray()

        with self._rx_cond:
            while True:
                while self._rx_queue:
                    matched.append(self._rx_queue.popleft())
                    if any(matched.endswith(seq) for seq in byte_targets):
                        return bytes(matched)
                    if predicates:
                        snapshot = bytes(matched)
                        if any(pred(snapshot) for pred in predicates):
                            return snapshot

                if not self._use_rx_thread:
                    try:
                        harvested = self._read_to_queue_locked()
                    except Exception:
                        if matched:
                            self._rx_queue.extend(matched)
                        raise
                    if harvested > 0:
                        continue

                if (err := self._pop_rx_error_locked()) is not None:
                    if matched:
                        self._rx_queue.extend(matched)
                    raise err

                remaining = deadline - time.monotonic()
                if (
                    remaining <= 0
                    or self._stop_event.is_set()
                    or not self._is_connected
                ):
                    if matched:
                        self._rx_queue.extend(matched)
                    raise TimeoutError(
                        f"read_until timed out after {timeout_s:.3f}s; "
                        f"read {len(matched)} bytes: {bytes(matched)!r}"
                    )

                wait_time = (
                    remaining if self._use_rx_thread else min(_POLL_INTERVAL, remaining)
                )
                self._rx_cond.wait(timeout=wait_time)

    @requires_connection
    def read_line(self, timeout: float | None = None) -> bytes:
        r"""Read bytes up to and including the next ``b"\n"`` terminator.

        Args:
            timeout: Maximum seconds to wait. Uses :attr:`read_timeout` when
                ``None``. Defaults to ``None``.

        Returns:
            Line read from the device including trailing newline bytes.
        """
        return self.read_until(b"\n", timeout=timeout)

    @requires_connection
    def write_line(
        self,
        line: str,
        *,
        newline: str = "\n",
        wait: bool = True,
        timeout: float | None = None,
    ) -> int:
        r"""Encode and transmit ``line`` followed by ``newline``.

        Args:
            line: Text line to transmit.
            newline: Line terminator appended to ``line``. Defaults to
                ``"\n"``.
            wait: Whether to wait for the hardware TX buffer to drain. Defaults
                to ``True``.
            timeout: Maximum seconds to allow for the write. Uses
                :attr:`write_timeout` when ``None``. Defaults to ``None``.

        Returns:
            Number of bytes accepted by the hardware driver.
        """
        payload = (line + newline).encode(self._encoding)
        return self.write(payload, wait=wait, timeout=timeout)

    # ------------------------------------------------------------------------ #
    #                         Abstract Hardware Hooks                          #
    # ------------------------------------------------------------------------ #

    @abstractmethod
    def _hardware_connect(self) -> None:
        """Open the physical hardware port and initialize the low-level driver."""

    @abstractmethod
    def _hardware_disconnect(self) -> None:
        """Close the hardware port and release driver resources."""

    @abstractmethod
    def _hardware_is_connected(self) -> bool:
        """Return whether the low-level hardware link is currently open."""

    @abstractmethod
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        """Read bytes currently available from the hardware RX buffer.

        Implementations should return immediately once currently buffered
        hardware bytes are read without blocking for future wire traffic.

        Args:
            num: Maximum number of bytes to read, or ``None`` for all available
                bytes. Defaults to ``None``.
            timeout: Optional hardware read timeout in seconds. Defaults to
                ``0.0``.

        Returns:
            Raw bytes read from hardware.
        """

    @abstractmethod
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        """Write raw bytes to the hardware transmit buffer.

        Args:
            data: Raw bytes to transmit.
            timeout: Maximum seconds allowed for the driver write. Defaults to
                ``0.0``.

        Returns:
            Number of bytes accepted by the hardware driver.
        """

    @abstractmethod
    def _hardware_in_waiting(self) -> int:
        """Return the number of bytes pending in the hardware RX buffer."""

    @abstractmethod
    def _hardware_out_waiting(self) -> int:
        """Return the number of bytes pending in the hardware TX buffer."""

    @property
    def hardware_rx_buffer_size(self) -> int:
        """Total capacity of the physical hardware RX buffer in bytes."""
        raise NotImplementedError

    @abstractmethod
    def _hardware_flush_input(self) -> None:
        """Purge all pending bytes from the hardware RX buffer."""

    @abstractmethod
    def _hardware_flush_output(self) -> None:
        """Purge all pending bytes from the hardware TX buffer."""


__all__ = [
    "OverflowStrategy",
    "ParityMode",
    "ReadUntilTarget",
    "SerialError",
    "SerialInterface",
    "VALID_BYTESIZES",
    "VALID_STOPBITS",
]
