# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract transport interface for SCPI communication.

:class:`SCPITransport` decouples the SCPI protocol layer
(:class:`~faultsmith.drivers.communication.scpi.client.SCPIClient`) from the
underlying physical link (TCP/LXI socket, Linux USBTMC, serial TTY, or a test
fake).
"""

from __future__ import annotations

__doc_title__ = "SCPI Transport"

import time
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Literal, Self

from faultsmith.core import requires_connection, validate_positive_finite
from faultsmith.log import SourceLogger, get_logger

from .errors import SCPIError

#: Supported physical transport kinds for SCPI connectivity declarations.
type SCPITransportKind = Literal["tcp", "usbtmc", "serial", "visa", "custom"]


class SCPITransport(ABC):
    """Abstract base class for byte- and message-oriented SCPI transports.

    Subclasses manage a single instrument link (such as a TCP socket, a Linux
    ``/dev/usbtmc*`` device, or a :class:`SerialInterface`) and expose uniform
    parameter-free :meth:`connect` / :meth:`disconnect` lifecycle methods.
    """

    #: Structured component logger for this transport instance.
    _logger: SourceLogger

    #: Default I/O timeout in seconds.
    _timeout: float

    def __init__(
        self,
        *,
        timeout: float = 5.0,
        instance_id: str = "",
        label: str | None = None,
    ) -> None:
        """Initialize the base transport with validated timeout and logger.

        Args:
            timeout: Default I/O timeout in seconds (must be positive and
                finite). Defaults to ``5.0``.
            instance_id: Short identifier for structured logging (e.g.
                ``"192.168.1.50:5025"``). Defaults to ``""``.
            label: Optional custom source label for structured logging.
                Defaults to None.

        Raises:
            ValueError: If ``timeout`` is not positive and finite.
        """
        self._timeout = validate_positive_finite(timeout, "timeout")
        self._logger = get_logger(self, instance_id=instance_id, label=label)

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Whether the transport currently has an active connection."""

    @property
    @abstractmethod
    def endpoint(self) -> str:
        """Human-readable identifier of the transport target."""

    @property
    @abstractmethod
    def transport_kind(self) -> SCPITransportKind:
        """Physical transport category (``"tcp"``, ``"usbtmc"``, ``"serial"``, ...)."""

    @property
    def timeout(self) -> float:
        """Default I/O timeout in seconds.

        Raises:
            ValueError: If set to a non-positive or non-finite value.
        """
        return self._timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        validated = validate_positive_finite(value, "timeout")
        self._timeout = validated
        if self.is_connected:
            self._apply_timeout(validated)

    def _apply_timeout(self, timeout: float) -> None:
        """Apply a new timeout to an active underlying handle, if needed.

        Subclasses whose OS handle holds a sticky timeout (such as a socket or
        USBTMC file descriptor) should override this hook.

        Args:
            timeout: New validated positive finite timeout in seconds.
        """
        _ = timeout

    def _resolve_timeout(self, timeout: float | None) -> float:
        """Return ``timeout`` validated, or :attr:`timeout` when ``None``.

        Args:
            timeout: Optional per-call timeout override in seconds.

        Returns:
            Validated positive finite timeout in seconds.

        Raises:
            ValueError: If ``timeout`` is provided and not positive/finite.
        """
        if timeout is None:
            return self._timeout
        return validate_positive_finite(timeout, "timeout")

    def __enter__(self) -> Self:
        """Enter a ``with`` block, connecting automatically if disconnected.

        Returns:
            The connected transport instance.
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

    @abstractmethod
    def connect(self) -> None:
        """Open the underlying SCPI transport connection (idempotent)."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close the underlying SCPI transport connection (idempotent)."""

    @abstractmethod
    def write_raw(self, data: bytes) -> None:
        """Write raw bytes to the instrument without appending terminators.

        Args:
            data: Non-empty byte payload to transmit.
        """

    @abstractmethod
    def read_line(
        self,
        *,
        terminator: bytes = b"\n",
        timeout: float | None = None,
    ) -> bytes:
        r"""Read bytes until ``terminator`` and return the payload without it.

        Args:
            terminator: Non-empty line terminator sequence. Defaults to ``b"\n"``.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Received bytes excluding the trailing ``terminator``.
        """

    @abstractmethod
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        """Read exactly ``size`` bytes from the instrument.

        Args:
            size: Number of bytes to read (must be >= 0).
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Exactly ``size`` received bytes.
        """

    @requires_connection
    def read_binary_block(
        self,
        *,
        terminator: bytes = b"\n",
        timeout: float | None = None,
    ) -> bytes:
        r"""Read an IEEE 488.2 definite-length binary block payload.

        The default implementation works on byte-stream transports by reading
        the ``#<n><length>`` header, reading the exact ``<length>`` payload
        bytes, and consuming any trailing ``terminator``. Message-framed
        transports (such as USBTMC) may override this method.

        Args:
            terminator: Expected trailing terminator after the binary payload
                (empty ``b""`` to skip consuming a terminator). Defaults to
                ``b"\n"``.
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Raw binary payload bytes (without header or trailing terminator).

        Raises:
            SCPIError: If the block header is malformed or the stream closes
                prematurely.
            TimeoutError: If the block does not arrive within ``timeout``.
        """
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout

        def _remaining() -> float:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(
                    f"Timed out reading IEEE 488.2 binary block after "
                    f"{effective_timeout}s."
                )
            return rem

        prefix = self.read_exact(2, timeout=_remaining())
        if prefix[0:1] != b"#":
            raise SCPIError(
                f"Expected IEEE 488.2 binary block starting with '#', got {prefix!r}."
            )
        digit_byte = prefix[1:2]
        if not digit_byte.isdigit():
            raise SCPIError(
                f"Invalid IEEE 488.2 header digit count byte: {digit_byte!r}."
            )
        num_digits = int(digit_byte)
        if num_digits == 0:
            raise SCPIError(
                "Indefinite-length IEEE 488.2 binary blocks (#0) are not supported."
            )
        length_bytes = self.read_exact(num_digits, timeout=_remaining())
        if not length_bytes.isdigit():
            raise SCPIError(
                f"Non-numeric IEEE 488.2 block length field: {length_bytes!r}."
            )
        payload_len = int(length_bytes)
        payload = self.read_exact(payload_len, timeout=_remaining())
        if terminator:
            self._consume_trailing_terminator(terminator, deadline)
        return payload

    def _consume_trailing_terminator(self, terminator: bytes, deadline: float) -> None:
        """Consume an optional trailing line terminator after a binary block.

        Args:
            terminator: Expected trailing terminator bytes.
            deadline: Monotonic deadline timestamp in seconds.
        """
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        try:
            trailing = self.read_exact(len(terminator), timeout=min(rem, 0.2))
        except TimeoutError:
            return
        if trailing != terminator:
            self._logger.debug(
                "Unexpected bytes after binary block: %r (expected %r)",
                trailing,
                terminator,
            )

    @abstractmethod
    def clear(self) -> None:
        """Clear transport buffers and, if supported, issue a device clear."""


__all__ = [
    "SCPITransport",
    "SCPITransportKind",
]
