# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Serial transport adapter for SCPI-over-UART / USB-serial instruments.

:class:`SCPISerialTransport` adapts any FaultSmith
:class:`~faultsmith.drivers.communication.serial.serial_base.SerialInterface`
(such as :class:`~faultsmith.drivers.communication.serial.linux_tty.LinuxTTY`)
to the :class:`~faultsmith.drivers.communication.scpi.transport.SCPITransport`
contract by composition.
"""

from __future__ import annotations

__doc_title__ = "SCPI Serial Transport"

from typing import override

from faultsmith.core import requires_connection, tag_errors, validate_int
from faultsmith.drivers.communication.serial.serial_base import SerialInterface
from faultsmith.log import fmt

from .transport import SCPITransport, SCPITransportKind


class SCPISerialTransport(SCPITransport):
    """SCPI transport backed by a FaultSmith :class:`SerialInterface`."""

    #: Underlying serial interface instance.
    _serial: SerialInterface

    #: Optional custom endpoint display string.
    _endpoint: str

    def __init__(
        self,
        serial: SerialInterface,
        *,
        timeout: float | None = None,
        endpoint: str | None = None,
        label: str | None = None,
    ) -> None:
        """Wrap an existing :class:`SerialInterface` as an :class:`SCPITransport`.

        Args:
            serial: Configured :class:`SerialInterface` instance (for example
                :class:`~faultsmith.drivers.communication.serial.linux_tty.LinuxTTY`).
            timeout: Optional default I/O timeout in seconds. Defaults to
                ``serial.read_timeout`` when ``None``.
            endpoint: Optional endpoint description string. Defaults to
                ``"serial:<port>"``.
            label: Optional custom structured-log label. Defaults to None.
        """
        effective_timeout = serial.read_timeout if timeout is None else timeout
        port_repr = str(getattr(serial, "port", "")) or type(serial).__name__
        self._serial = serial
        self._endpoint = endpoint or f"serial:{port_repr}"
        super().__init__(
            timeout=effective_timeout,
            instance_id=port_repr,
            label=label,
        )
        serial_link = serial._logger.owner_link
        if (
            serial_link.parent is None
            and serial_link not in self._logger.owner_link.link_chain
        ):
            serial_link.parent = self._logger.owner_link

    @property
    def serial(self) -> SerialInterface:
        """Underlying :class:`SerialInterface` instance."""
        return self._serial

    @property
    @override
    def is_connected(self) -> bool:
        return self._serial.is_connected

    @property
    @override
    def endpoint(self) -> str:
        return self._endpoint

    @property
    @override
    def transport_kind(self) -> SCPITransportKind:
        return "serial"

    @tag_errors
    @override
    def connect(self) -> None:
        if self._serial.is_connected:
            return
        self._serial.connect()
        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        if not self._serial.is_connected:
            return
        self._serial.disconnect()
        self._logger.info(fmt.State("connected", "disconnected"))

    @requires_connection
    @override
    def write_raw(self, data: bytes) -> None:
        if not data:
            raise ValueError("data must not be empty.")
        self._serial.write(data, timeout=self._timeout)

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
        raw = self._serial.read_until(terminator, timeout=effective_timeout)
        if not raw.endswith(terminator):
            raise TimeoutError(
                f"Timed out waiting for SCPI line terminator after "
                f"{effective_timeout}s."
            )
        return raw[: -len(terminator)]

    @requires_connection
    @override
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        validate_int(size, "size", min_value=0)
        if size == 0:
            return b""
        effective_timeout = self._resolve_timeout(timeout)
        data = self._serial.read_bytes(size, timeout=effective_timeout)
        if len(data) < size:
            raise TimeoutError(
                f"Timed out reading {size} SCPI bytes after {effective_timeout}s "
                f"(received {len(data)})."
            )
        return data

    @requires_connection
    @override
    def clear(self) -> None:
        self._serial.flush_input()


__all__ = [
    "SCPISerialTransport",
]
