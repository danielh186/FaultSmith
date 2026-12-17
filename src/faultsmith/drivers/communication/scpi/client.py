# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Thread-safe SCPI / IEEE 488.2 protocol client.

:class:`SCPIClient` layers SCPI command framing, typed response parsing,
IEEE 488.2 common commands (``*IDN?``, ``*RST``, ``*CLS``, ``*OPC?``,
``*TST?``), binary block transfers, and ``SYST:ERR?`` queue inspection on top
of any :class:`~faultsmith.drivers.communication.scpi.transport.SCPITransport`.
"""

from __future__ import annotations

__doc_title__ = "SCPI Client"

import codecs
import threading
import time
from types import TracebackType
from typing import Self

from faultsmith.core import (
    requires_connection,
    tag_errors,
    validate_non_negative_finite,
    validate_positive_int,
)
from faultsmith.log import SourceLogger, get_logger

from .errors import SCPICommandError, SCPIError, SCPIErrorEntry
from .protocol import (
    SCPIIdentity,
    encode_binary_block,
    parse_error_entry,
    parse_idn,
    parse_scpi_bool,
    parse_scpi_float,
    parse_scpi_float_list,
    parse_scpi_int,
)
from .transport import SCPITransport


class SCPIClient:
    """High-level SCPI / IEEE 488.2 client wrapping an :class:`SCPITransport`.

    All wire transactions are serialized by an internal re-entrant lock so
    concurrent queries cannot interleave commands and replies.

    Examples:
        .. code-block:: python

            from faultsmith.drivers.communication.scpi import (
                SCPIClient,
                SCPISocketTransport,
            )

            with SCPIClient(SCPISocketTransport("192.168.1.50")) as scpi:
                idn = scpi.identify()
                scpi.check_errors()
    """

    #: Structured component logger for this client.
    _logger: SourceLogger

    #: Underlying physical SCPI transport.
    _transport: SCPITransport

    #: Byte sequence appended to outgoing SCPI commands.
    _write_terminator: bytes

    #: Byte sequence expected at the end of incoming text responses.
    _read_terminator: bytes

    #: Character encoding used for SCPI text commands and replies.
    _encoding: str

    #: Minimum delay in seconds between consecutive outgoing commands.
    _command_delay: float

    #: Monotonic timestamp of the most recent outgoing write.
    _last_write_time: float

    #: Re-entrant lock serializing command/response transactions.
    _lock: threading.RLock

    def __init__(
        self,
        transport: SCPITransport,
        *,
        write_terminator: bytes = b"\n",
        read_terminator: bytes = b"\n",
        encoding: str = "ascii",
        command_delay: float = 0.0,
        label: str | None = None,
    ) -> None:
        r"""Initialize an :class:`SCPIClient` around ``transport``.

        Args:
            transport: Underlying :class:`SCPITransport` instance.
            write_terminator: Terminator appended to outgoing commands.
                Defaults to ``b"\n"``.
            read_terminator: Terminator delimiting incoming text replies.
                Defaults to ``b"\n"``.
            encoding: Text encoding for commands and responses. Defaults to
                ``"ascii"``.
            command_delay: Optional minimum interval in seconds between
                consecutive commands for slow instruments. Defaults to ``0.0``.
            label: Optional custom structured-log label. Defaults to None.

        Raises:
            ValueError: If ``write_terminator`` or ``read_terminator`` is
                empty, ``encoding`` is unknown, or ``command_delay`` is
                negative/non-finite.
        """
        if not write_terminator:
            raise ValueError("write_terminator must not be empty.")
        if not read_terminator:
            raise ValueError("read_terminator must not be empty.")
        try:
            codecs.lookup(encoding)
        except LookupError as err:
            raise ValueError(f"Unknown text encoding: {encoding!r}") from err

        self._transport = transport
        self._write_terminator = write_terminator
        self._read_terminator = read_terminator
        self._encoding = encoding
        self._command_delay = validate_non_negative_finite(
            command_delay, "command_delay"
        )
        self._last_write_time = 0.0
        self._lock = threading.RLock()
        self._logger = get_logger(self, instance_id=transport.endpoint, label=label)
        transport_link = transport._logger.owner_link
        if (
            transport_link.parent is None
            and transport_link not in self._logger.owner_link.link_chain
        ):
            transport_link.parent = self._logger.owner_link

    @property
    def transport(self) -> SCPITransport:
        """Underlying :class:`SCPITransport` instance."""
        return self._transport

    @property
    def is_connected(self) -> bool:
        """Whether the underlying transport is currently connected."""
        return self._transport.is_connected

    @property
    def timeout(self) -> float:
        """Default I/O timeout in seconds (forwarded to the transport).

        Raises:
            ValueError: If set to a non-positive or non-finite value.
        """
        return self._transport.timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        self._transport.timeout = value

    @property
    def write_terminator(self) -> bytes:
        """Terminator bytes appended to outgoing SCPI commands."""
        return self._write_terminator

    @property
    def read_terminator(self) -> bytes:
        """Terminator bytes expected at the end of incoming text replies."""
        return self._read_terminator

    @property
    def encoding(self) -> str:
        """Text encoding used for SCPI commands and responses."""
        return self._encoding

    @property
    def command_delay(self) -> float:
        """Minimum delay in seconds enforced between consecutive commands."""
        return self._command_delay

    def __enter__(self) -> Self:
        """Enter a ``with`` block, connecting automatically if disconnected.

        Returns:
            The connected client instance.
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
        """Exit a ``with`` block and disconnect cleanly if still connected.

        Args:
            exc_type: Exception type if an exception occurred in the block.
            exc_val: Exception instance if an exception occurred in the block.
            exc_tb: Traceback if an exception occurred in the block.
        """
        if self.is_connected:
            self.disconnect()

    @tag_errors
    def connect(self) -> None:
        """Connect the underlying SCPI transport."""
        with self._lock:
            self._transport.connect()

    @tag_errors
    def disconnect(self) -> None:
        """Disconnect the underlying SCPI transport."""
        with self._lock:
            self._transport.disconnect()

    @requires_connection
    def clear(self) -> None:
        """Clear transport buffers and issue a transport-level device clear."""
        with self._lock:
            self._transport.clear()

    def _pace(self) -> None:
        """Sleep if needed to respect :attr:`command_delay`."""
        if self._command_delay <= 0 or self._last_write_time == 0.0:
            return
        elapsed = time.monotonic() - self._last_write_time
        remaining = self._command_delay - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _send_command_unlocked(self, command: str) -> None:
        """Validate, encode, pace, and send ``command`` with lock held.

        Args:
            command: Non-empty SCPI command string.

        Raises:
            ValueError: If ``command`` is empty or whitespace only.
        """
        cmd = command.strip()
        if not cmd:
            raise ValueError("SCPI command must not be empty.")
        self._pace()
        payload = cmd.encode(self._encoding) + self._write_terminator
        self._transport.write_raw(payload)
        self._last_write_time = time.monotonic()

    @requires_connection
    def write(self, command: str) -> None:
        """Send a SCPI command without expecting a response.

        Args:
            command: SCPI command string (e.g. ``":OUTP CH1,ON"``).

        Raises:
            ValueError: If ``command`` is empty or whitespace only.
        """
        with self._lock:
            self._send_command_unlocked(command)

    @requires_connection
    def write_binary_block(self, prefix: str, payload: bytes) -> None:
        """Send a SCPI command followed by an IEEE 488.2 binary block.

        Args:
            prefix: SCPI command header preceding the block (e.g.
                ``":DATA:DAC VOLATILE,"``).
            payload: Raw binary payload bytes.

        Raises:
            ValueError: If ``prefix`` is empty or ``payload`` exceeds the
                IEEE 488.2 length limit.
        """
        header = prefix.lstrip()
        if not header:
            raise ValueError("SCPI binary command prefix must not be empty.")
        block = encode_binary_block(payload)
        with self._lock:
            self._pace()
            wire = header.encode(self._encoding) + block + self._write_terminator
            self._transport.write_raw(wire)
            self._last_write_time = time.monotonic()

    @requires_connection
    def query(self, command: str, *, timeout: float | None = None) -> str:
        """Send a SCPI query and return the stripped text response.

        Args:
            command: SCPI query string (e.g. ``"*IDN?"``).
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Decoded, whitespace-stripped response string.

        Raises:
            ValueError: If ``command`` is empty or ``timeout`` is invalid.
            SCPIError: If the reply cannot be decoded with :attr:`encoding`.
        """
        with self._lock:
            self._send_command_unlocked(command)
            raw = self._transport.read_line(
                terminator=self._read_terminator, timeout=timeout
            )
        try:
            return raw.decode(self._encoding).strip()
        except UnicodeDecodeError as err:
            raise SCPIError(
                f"Failed to decode SCPI reply as {self._encoding!r}: {raw[:32]!r}"
            ) from err

    @requires_connection
    def query_float(self, command: str, *, timeout: float | None = None) -> float:
        """Send a SCPI query and parse the reply as a ``float``.

        Args:
            command: SCPI query string.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Parsed floating-point value.
        """
        return parse_scpi_float(self.query(command, timeout=timeout))

    @requires_connection
    def query_int(self, command: str, *, timeout: float | None = None) -> int:
        """Send a SCPI query and parse the reply as an ``int``.

        Args:
            command: SCPI query string.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Parsed integer value.
        """
        return parse_scpi_int(self.query(command, timeout=timeout))

    @requires_connection
    def query_bool(self, command: str, *, timeout: float | None = None) -> bool:
        """Send a SCPI query and parse the reply as a ``bool``.

        Args:
            command: SCPI query string.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Parsed boolean value.
        """
        return parse_scpi_bool(self.query(command, timeout=timeout))

    @requires_connection
    def query_float_list(
        self,
        command: str,
        *,
        sep: str = ",",
        timeout: float | None = None,
    ) -> list[float]:
        """Send a SCPI query and parse a delimiter-separated list of floats.

        Args:
            command: SCPI query string.
            sep: Field separator string. Defaults to ``","``.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            List of parsed floats.
        """
        return parse_scpi_float_list(self.query(command, timeout=timeout), sep=sep)

    @requires_connection
    def query_binary_block(
        self,
        command: str,
        *,
        timeout: float | None = None,
    ) -> bytes:
        """Send a SCPI query and return the raw IEEE 488.2 binary block payload.

        Args:
            command: SCPI binary query string (e.g. ``":WAV:DATA?"``).
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Raw binary payload bytes (without header or trailing terminator).
        """
        with self._lock:
            self._send_command_unlocked(command)
            return self._transport.read_binary_block(
                terminator=self._read_terminator, timeout=timeout
            )

    # -- IEEE 488.2 Common Commands ----------------------------------------- #

    @requires_connection
    def identify(self, *, timeout: float | None = None) -> SCPIIdentity:
        """Query ``*IDN?`` and return the parsed :class:`SCPIIdentity`.

        Args:
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Structured instrument identification.
        """
        return parse_idn(self.query("*IDN?", timeout=timeout))

    @requires_connection
    def clear_status(self) -> None:
        """Send ``*CLS`` to clear the instrument status and error queues."""
        self.write("*CLS")

    @requires_connection
    def wait_complete(
        self,
        *,
        timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> None:
        """Query ``*OPC?`` until the instrument reports completion (``1``).

        Standard IEEE 488.2 instruments block on ``*OPC?`` and return ``1``
        when done; some instruments (such as Rigol oscilloscopes) return ``0``
        immediately while busy, so this method polls until ``1`` or ``timeout``.

        Args:
            timeout: Optional timeout override in seconds. Defaults to
                :attr:`timeout`.
            poll_interval: Seconds to wait between polls when the instrument
                returns ``0``. Defaults to ``0.05``.

        Raises:
            ValueError: If ``timeout`` is not positive/finite or
                ``poll_interval`` is negative/non-finite.
            SCPIError: If the instrument returns a value other than ``0`` or
                ``1``.
            TimeoutError: If the instrument does not return ``1`` before
                ``timeout`` expires.
        """
        effective_timeout = (
            self._transport.timeout
            if timeout is None
            else validate_non_negative_finite(timeout, "timeout")
        )
        if effective_timeout <= 0:
            raise ValueError("timeout must be positive.")
        poll = validate_non_negative_finite(poll_interval, "poll_interval")
        deadline = time.monotonic() + effective_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Instrument did not report *OPC? == 1 within {effective_timeout}s."
                )
            reply = self.query("*OPC?", timeout=remaining)
            try:
                done = parse_scpi_int(reply)
            except ValueError as err:
                raise SCPIError(f"Unexpected *OPC? response: {reply!r}") from err
            if done == 1:
                return
            if done != 0:
                raise SCPIError(f"Unexpected *OPC? response: {reply!r}")
            sleep_s = min(poll, max(0.0, deadline - time.monotonic()))
            if sleep_s > 0:
                time.sleep(sleep_s)

    @requires_connection
    def reset(
        self,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> None:
        """Send ``*RST`` to reset the instrument to its default state.

        Args:
            wait: Whether to follow ``*RST`` with ``*OPC?`` to wait until the
                reset completes. Defaults to ``True``.
            timeout: Optional timeout override in seconds for ``*OPC?``.
                Defaults to None.
        """
        with self._lock:
            self._send_command_unlocked("*RST")
            if wait:
                self.wait_complete(timeout=timeout)

    @requires_connection
    def self_test(self, *, timeout: float | None = None) -> int:
        """Run ``*TST?`` and return the instrument self-test result code.

        Per IEEE 488.2, ``0`` indicates the self-test passed.

        Args:
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Integer self-test result code (``0`` for pass).
        """
        return self.query_int("*TST?", timeout=timeout)

    # -- Instrument Error Queue --------------------------------------------- #

    @requires_connection
    def read_error(self, *, timeout: float | None = None) -> SCPIErrorEntry | None:
        """Read one entry from ``SYST:ERR?``, returning ``None`` when empty.

        Args:
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            :class:`SCPIErrorEntry` if a non-zero error was queued, or ``None``
            when the instrument reports code ``0`` (no error).
        """
        entry = parse_error_entry(self.query("SYST:ERR?", timeout=timeout))
        return entry if entry.is_error else None

    @requires_connection
    def read_all_errors(
        self,
        *,
        max_errors: int = 32,
        timeout: float | None = None,
    ) -> list[SCPIErrorEntry]:
        """Drain all queued errors from ``SYST:ERR?`` up to ``max_errors``.

        Args:
            max_errors: Upper bound on queue reads to prevent infinite loops on
                misbehaving firmware. Defaults to ``32``.
            timeout: Optional timeout override in seconds per query. Defaults
                to None.

        Returns:
            List of non-zero :class:`SCPIErrorEntry` objects in FIFO order.
        """
        limit = validate_positive_int(max_errors, "max_errors")
        errors: list[SCPIErrorEntry] = []
        with self._lock:
            for _ in range(limit):
                entry = self.read_error(timeout=timeout)
                if entry is None:
                    break
                errors.append(entry)
        return errors

    @requires_connection
    def check_errors(
        self,
        *,
        max_errors: int = 32,
        timeout: float | None = None,
    ) -> None:
        """Drain ``SYST:ERR?`` and raise :class:`SCPICommandError` if non-empty.

        Args:
            max_errors: Upper bound on queue reads. Defaults to ``32``.
            timeout: Optional timeout override in seconds per query. Defaults
                to None.

        Raises:
            SCPICommandError: If one or more non-zero errors were queued.
        """
        errors = self.read_all_errors(max_errors=max_errors, timeout=timeout)
        if errors:
            raise SCPICommandError(errors)


__all__ = [
    "SCPIClient",
]
