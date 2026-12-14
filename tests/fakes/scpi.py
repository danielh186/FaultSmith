# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""In-memory fake :class:`SCPITransport` for deterministic unit tests."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from typing import override

from faultsmith.core import requires_connection, validate_int
from faultsmith.drivers.communication.scpi import (
    SCPITransport,
    SCPITransportKind,
)

#: Reply value accepted in :class:`FakeSCPITransport` response maps.
type FakeReply = bytes | str | list[bytes | str] | Callable[[bytes], bytes | str | None]


def _encode_reply(reply: bytes | str, terminator: bytes) -> bytes:
    """Convert a scripted reply into wire bytes.

    Strings without a trailing terminator have ``terminator`` appended; raw
    ``bytes`` are returned verbatim so binary blocks stay exact.

    Args:
        reply: Raw bytes or text reply string.
        terminator: Default terminator appended to ``str`` replies.

    Returns:
        Wire-encoded reply bytes.
    """
    if isinstance(reply, bytes):
        return reply
    encoded = reply.encode("utf-8")
    if terminator and not encoded.endswith(terminator):
        return encoded + terminator
    return encoded


class FakeSCPITransport(SCPITransport):
    r"""In-memory :class:`SCPITransport` supporting scripted and queued replies.

    Examples:
        .. code-block:: python

            transport = FakeSCPITransport(
                responses={"*IDN?": "RIGOL TECHNOLOGIES,DHO924,SN1,00.01"}
            )
            with transport:
                transport.write_raw(b"*IDN?\n")
                assert transport.read_line() == b"RIGOL TECHNOLOGIES,DHO924,SN1,00.01"
    """

    #: Connection state flag.
    _connected: bool

    #: Endpoint label exposed by :attr:`endpoint`.
    _endpoint: str

    #: Transport kind exposed by :attr:`transport_kind`.
    _kind: SCPITransportKind

    #: Default terminator appended to scripted ``str`` replies.
    _reply_terminator: bytes

    #: Scripted command -> reply table (keyed by stripped ASCII command).
    _responses: dict[str, deque[bytes] | Callable[[bytes], bytes | str | None]]

    #: Unread inbound byte buffer.
    _rx_buf: bytearray

    #: Recorded raw writes in chronological order.
    sent: list[bytes]

    #: Number of times :meth:`clear` has been invoked.
    clear_count: int

    def __init__(
        self,
        responses: Mapping[str, FakeReply] | None = None,
        *,
        endpoint: str = "fake:scpi",
        transport_kind: SCPITransportKind = "custom",
        reply_terminator: bytes = b"\n",
        timeout: float = 1.0,
        label: str | None = None,
    ) -> None:
        r"""Initialize a disconnected :class:`FakeSCPITransport`.

        Args:
            responses: Optional mapping from stripped command string (e.g.
                ``"*IDN?"``) to a reply ``str``, ``bytes``, list of sequential
                replies, or callable ``(raw_tx: bytes) -> bytes | str | None``.
                Defaults to None.
            endpoint: Endpoint identifier string. Defaults to ``"fake:scpi"``.
            transport_kind: Reported :attr:`transport_kind`. Defaults to
                ``"custom"``.
            reply_terminator: Terminator appended to scripted ``str`` replies.
                Defaults to ``b"\n"``.
            timeout: Default timeout in seconds. Defaults to ``1.0``.
            label: Optional custom structured-log label. Defaults to None.
        """
        self._connected = False
        self._endpoint = endpoint
        self._kind = transport_kind
        self._reply_terminator = reply_terminator
        self._responses = {}
        if responses:
            for cmd, reply in responses.items():
                key = cmd.strip()
                if isinstance(reply, (bytes, str)):
                    self._responses[key] = deque(
                        [_encode_reply(reply, reply_terminator)]
                    )
                elif isinstance(reply, list):
                    self._responses[key] = deque(
                        _encode_reply(item, reply_terminator) for item in reply
                    )
                else:
                    self._responses[key] = reply
        self._rx_buf = bytearray()
        self.sent = []
        self.clear_count = 0
        super().__init__(timeout=timeout, instance_id=endpoint, label=label)

    def stage_rx(self, data: bytes) -> None:
        """Append raw bytes directly to the inbound receive buffer.

        Args:
            data: Bytes to make available for subsequent reads.
        """
        self._rx_buf.extend(data)

    @property
    @override
    def is_connected(self) -> bool:
        return self._connected

    @property
    @override
    def endpoint(self) -> str:
        return self._endpoint

    @property
    @override
    def transport_kind(self) -> SCPITransportKind:
        return self._kind

    @override
    def connect(self) -> None:
        self._connected = True

    @override
    def disconnect(self) -> None:
        self._connected = False
        self._rx_buf.clear()

    @requires_connection
    @override
    def write_raw(self, data: bytes) -> None:
        if not data:
            raise ValueError("data must not be empty.")
        self.sent.append(data)
        key = data.decode("latin-1").strip()
        responder = self._responses.get(key)
        if responder is None:
            return
        if isinstance(responder, deque):
            if responder:
                if len(responder) > 1:
                    self._rx_buf.extend(responder.popleft())
                else:
                    self._rx_buf.extend(responder[0])
        else:
            reply = responder(data)
            if reply is not None:
                self._rx_buf.extend(_encode_reply(reply, self._reply_terminator))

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
        self._resolve_timeout(timeout)
        idx = self._rx_buf.find(terminator)
        if idx == -1:
            raise TimeoutError("No terminated SCPI line staged in FakeSCPITransport.")
        line = bytes(self._rx_buf[:idx])
        del self._rx_buf[: idx + len(terminator)]
        return line

    @requires_connection
    @override
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        validate_int(size, "size", min_value=0)
        self._resolve_timeout(timeout)
        if size == 0:
            return b""
        if len(self._rx_buf) < size:
            raise TimeoutError(
                f"FakeSCPITransport has {len(self._rx_buf)} bytes, need {size}."
            )
        data = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        return data

    @requires_connection
    @override
    def clear(self) -> None:
        self._rx_buf.clear()
        self.clear_count += 1


__all__ = [
    "FakeReply",
    "FakeSCPITransport",
]
