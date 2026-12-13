# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

r"""COBS-framed SimpleSerial-style packet protocol and structured payload parser.

This module implements a lightweight, framing-safe binary packet protocol for
host-target serial communication over :class:`SerialInterface` transports. It
provides reliable message framing, 8-bit CRC integrity checking, acknowledgments,
target reset detection, and ``ctypes``-based payload unpacking.

How the Protocol Works
----------------------
Every packet (frame) is composed of a non-zero command byte (``1..255``), an
optional COBS-encoded payload with CRC-8, and a :data:`FRAME_BYTE` (``0x00``)
terminator. Because command bytes are never ``0x00`` and payloads are
COBS-encoded to eliminate ``0x00``, the terminator serves as an unambiguous
end-of-frame marker. By convention, explicit acknowledgments (never sent
automatically) use either a bare ``[0x00]`` (:data:`SIMPLE_ACK`) as a generic
ACK or ``[cmd, 0x00]`` as a command-specific ACK.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Frame
     - Wire Format
   * - Signal packet
     - ``[cmd] [0x00]``
   * - Data packet
     - ``[cmd] [COBS(payload + crc8(payload))] [0x00]``
   * - Generic ACK
     - ``[0x00]``
   * - Command ACK
     - ``[cmd] [0x00]``
   * - :data:`RESET_SEQUENCE`
     - ``[0x00] [0x00] [0x00] ['r'] [0x00] [0x00] [0x00]``

Usage
-----
Talking to a target through :class:`PacketSerial`:

.. code-block:: python

    import ctypes

    from faultsmith.drivers.communication.serial import (
        LinuxTTY,
        PacketSerial,
        parse_packet_data,
    )

    with LinuxTTY("/dev/ttyUSB0", baudrate=115200) as uart:
        target = PacketSerial(uart)
        target.read_until_reset(timeout=2.0)  # wait for the boot marker

        target.send_packet("k", b"\x01\x02")  # command with payload
        target.wait_ack("k")  # expect [k, 0x00]; wait_ack() expects [0x00]

        target.send_packet("r")  # signal packet without payload
        cmd, data = target.read_packet(timeout=0.5)  # CRC-checked
        if cmd == 0:
            print("Target reset, e.g. caused by a glitch")
        else:
            target.send_ack(cmd)
            # The payload holds the raw bytes of a packed C struct.
            # Describe its members in order to decode them into named values.
            fields = [("counter", ctypes.c_uint32), ("status", ctypes.c_uint8)]
            print(parse_packet_data(data, fields))  # {"counter": ..., "status": ...}

The framing helpers also work without any hardware:

>>> from faultsmith.drivers.communication.serial import decode_packet, encode_packet
>>> frame = encode_packet("k", b"\x01\x02")
>>> decode_packet(frame)  # (command byte, payload)
(107, b'\x01\x02')
"""

from __future__ import annotations

__doc_title__ = "Packet Serial"

import ctypes
import time
from collections.abc import Sequence
from typing import Any

from faultsmith.core import tag_errors, validate_non_negative_finite
from faultsmith.log import SourceLogger, get_logger

from ..utils import BytesCompatible, convert_to_bytes
from .serial_base import SerialInterface

#: Type alias for command identifiers accepted by packet helpers.
type CommandType = int | str

#: Frame delimiter byte appended to every packet.
FRAME_BYTE: int = 0x00

#: Generic un-commanded ACK frame.
SIMPLE_ACK: bytes = b"\x00"

#: Byte sequence emitted by targets upon reset.
RESET_SEQUENCE: bytes = b"\x00\x00\x00r\x00\x00\x00"

#: CRC-8 generator polynomial (``x^8 + x^6 + x^3 + x^2 + 1``).
CRC8_POLY: int = 0x4D


def crc8(data: bytes, *, poly: int = CRC8_POLY, init: int = 0x00) -> int:
    """Compute an 8-bit MSB-first CRC over ``data``.

    Args:
        data: Input byte buffer to checksum.
        poly: 8-bit CRC generator polynomial. Defaults to ``0x4D``.
        init: Initial CRC register value. Defaults to ``0x00``.

    Returns:
        Computed CRC byte in ``0..255``.

    Examples:
        >>> from faultsmith.drivers.communication.serial.packetserial import crc8
        >>> crc8(b"abc")
        18
    """
    crc = init & 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) ^ poly) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    r"""Encode ``data`` using Consistent Overhead Byte Stuffing (COBS).

    Eliminates all ``0x00`` bytes from ``data`` so ``0x00`` serves as an
    unambiguous frame delimiter. Blocks exceeding 254 non-zero bytes split
    automatically at ``0xFF``.

    Args:
        data: Raw byte buffer to encode.

    Returns:
        COBS-encoded bytes containing no ``0x00`` bytes (empty for ``b""``).

    Examples:
        >>> from faultsmith.drivers.communication.serial.packetserial import cobs_encode
        >>> cobs_encode(b"\x11\x00\x22")
        b'\x02\x11\x02"'
    """
    if not data:
        return b""

    out = bytearray([0])
    code = 1
    code_index = 0

    for byte in data:
        if code == 0xFF:
            out[code_index] = code
            code_index = len(out)
            out.append(0)
            code = 1
        if byte == FRAME_BYTE:
            out[code_index] = code
            code_index = len(out)
            out.append(0)
            code = 1
        else:
            out.append(byte)
            code += 1

    out[code_index] = code
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    r"""Decode a COBS-encoded buffer back to the original raw bytes.

    Args:
        data: COBS-encoded byte buffer (without trailing ``0x00`` delimiter).

    Returns:
        Decoded original byte sequence.

    Raises:
        ValueError: If a COBS code byte is ``0x00`` or a block extends past the
            end of ``data``.

    Examples:
        >>> from faultsmith.drivers.communication.serial.packetserial import cobs_decode
        >>> cobs_decode(b"\x02\x11\x02\x22")
        b'\x11\x00"'
    """
    if not data:
        return b""

    out = bytearray()
    index = 0
    length = len(data)

    while index < length:
        code = data[index]
        if code == 0:
            raise ValueError("Invalid COBS frame: code byte cannot be 0x00.")
        index += 1
        end = index + code - 1
        if end > length:
            raise ValueError("Invalid COBS frame: block extends past end of buffer.")
        out.extend(data[index:end])
        index = end
        if code < 0xFF and index < length:
            out.append(FRAME_BYTE)

    return bytes(out)


def parse_command_byte(cmd: CommandType) -> int:
    """Validate and convert a packet command into a non-zero byte (``1..255``).

    Args:
        cmd: Command byte integer (``1..255``) or single ASCII character.

    Returns:
        Command byte value in ``1..255``.

    Raises:
        TypeError: If ``cmd`` is a boolean or neither ``int`` nor ``str``.
        ValueError: If a string is not a single character, is non-ASCII, or
            the command byte is ``0`` or outside ``1..255``.
    """
    if isinstance(cmd, bool):
        raise TypeError("Command cannot be a bool.")

    if isinstance(cmd, str):
        if len(cmd) != 1:
            raise ValueError(f"String command must be a single character, got {cmd!r}.")
        code = ord(cmd)
        if code > 255:
            raise ValueError(f"Command character {cmd!r} is outside byte range.")
        cmd_byte = code
    elif isinstance(cmd, int):
        cmd_byte = cmd
    else:
        raise TypeError(f"Unsupported command type: {type(cmd).__name__}.")

    if not 1 <= cmd_byte <= 255:
        raise ValueError(
            f"Command byte must be in 1..255 (0x00 is reserved), got {cmd_byte}."
        )
    return cmd_byte


def encode_packet(cmd: CommandType, data: BytesCompatible | None = None) -> bytes:
    r"""Encode a command and optional payload into a complete wire frame.

    Args:
        cmd: Non-zero command byte (``1..255``) or single-character string.
        data: Optional payload converted via :func:`~..utils.convert_to_bytes`.
            When ``None``, produces a two-byte signal packet ``[cmd, 0x00]``.
            Defaults to ``None``.

    Returns:
        Complete framed packet ending with ``0x00``.

    Examples:
        >>> from faultsmith.drivers.communication.serial.packetserial import (
        ...     decode_packet,
        ...     encode_packet,
        ... )
        >>> encode_packet("p")
        b'p\x00'
        >>> decode_packet(encode_packet("p", b"\x01\x00"))
        (112, b'\x01\x00')
    """
    cmd_byte = parse_command_byte(cmd)
    if data is None:
        return bytes([cmd_byte, FRAME_BYTE])

    payload = convert_to_bytes(data)
    checksum = crc8(payload)
    encoded = cobs_encode(payload + bytes([checksum]))
    return bytes([cmd_byte]) + encoded + SIMPLE_ACK


def decode_packet(frame: bytes) -> tuple[int, bytes | None]:
    r"""Decode a single framed packet ending in ``0x00`` and verify its CRC.

    Args:
        frame: Complete packet frame ending with ``0x00``.

    Returns:
        Tuple ``(cmd, data)`` where ``cmd`` is the command byte (``1..255``)
        and ``data`` is the decoded payload bytes, or ``None`` for signal
        packets.

    Raises:
        ValueError: If ``frame`` is empty, lacks the ``0x00`` terminator,
            contains an unexpected ``0x00`` inside the body, fails COBS
            decoding, or fails CRC-8 verification.
    """
    if not frame:
        raise ValueError("Packet frame must not be empty.")
    if frame[-1] != FRAME_BYTE:
        raise ValueError("Packet frame must end with 0x00 terminator.")

    body = frame[:-1]
    if not body:
        raise ValueError("Packet frame is empty (bare 0x00 terminator).")
    if FRAME_BYTE in body:
        raise ValueError("Packet body contains unexpected 0x00 delimiter.")

    cmd = body[0]
    if len(body) == 1:
        return cmd, None

    decoded = cobs_decode(body[1:])
    if len(decoded) < 1:
        raise ValueError("Decoded packet block is missing CRC byte.")

    payload, rx_crc = decoded[:-1], decoded[-1]
    expected_crc = crc8(payload)
    if expected_crc != rx_crc:
        raise ValueError(
            f"Packet CRC mismatch: expected 0x{expected_crc:02X}, got 0x{rx_crc:02X}."
        )
    return cmd, payload


class PacketDataStruct(ctypes.Structure):
    """Packed ``ctypes.Structure`` base with :meth:`as_dict` conversion."""

    _pack_ = 1

    def as_dict(self) -> dict[str, Any]:
        """Convert this structure's fields into a Python dictionary.

        ``c_uint8`` / ``c_byte`` arrays are converted to full-length raw
        ``bytes``, ``c_char`` arrays follow standard ``ctypes`` NUL-terminated
        ``bytes`` semantics, other fixed arrays become ``list``, and primitive
        scalar fields become their Python values.

        Returns:
            Dictionary mapping field names to converted Python values.
        """
        result: dict[str, Any] = {}
        for field_info in self._fields_:
            field_name = field_info[0]
            field_type = field_info[1]
            value = getattr(self, field_name)
            if isinstance(field_type, type) and issubclass(field_type, ctypes.Array):
                elem_type = field_type._type_
                if elem_type in (ctypes.c_uint8, ctypes.c_byte, ctypes.c_char):
                    result[field_name] = bytes(value)
                else:
                    result[field_name] = list(value)
            else:
                result[field_name] = value
        return result


def parse_packet_data(
    data: bytes | None,
    struct_fields: Sequence[tuple[str, Any]],
) -> dict[str, Any]:
    """Parse raw packet payload bytes using a packed ``ctypes`` field layout.

    Args:
        data: Raw payload bytes (must be at least as long as the struct).
        struct_fields: Sequence of ``(name, ctype)`` field definitions.

    Returns:
        Parsed field dictionary produced by :meth:`PacketDataStruct.as_dict`.

    Raises:
        ValueError: If ``data`` is ``None`` or shorter than the packed struct.
    """

    class _PacketData(PacketDataStruct):
        _fields_ = list(struct_fields)

    struct_size = ctypes.sizeof(_PacketData)
    if data is None:
        raise ValueError(f"Packet payload is None (expected {struct_size} bytes).")
    if len(data) < struct_size:
        raise ValueError(
            f"Packet payload too short (expected {struct_size} bytes, got {len(data)})."
        )
    return _PacketData.from_buffer_copy(data).as_dict()


class PacketSerial:
    """COBS + CRC-8 packet protocol driver layered over :class:`SerialInterface`."""

    #: Underlying serial transport interface.
    _set: SerialInterface

    #: Whether to purge transport RX/TX buffers after protocol or timeout errors.
    _flush_on_err: bool

    #: Structured component logger for this packet protocol driver.
    _logger: SourceLogger

    def __init__(
        self,
        interface: SerialInterface,
        *,
        flush_on_err: bool = True,
        label: str | None = None,
    ) -> None:
        """Initialize the packet protocol driver over ``interface``.

        Args:
            interface: Connected (or connectable) :class:`SerialInterface`
                transport used for wire I/O.
            flush_on_err: If ``True``, purge transport RX/TX buffers when a
                receive, ACK, or framing error occurs. Defaults to ``True``.
            label: Optional custom logger label. Defaults to ``None``.
        """
        self._logger = get_logger(self, label=label)
        self._set = interface
        self._flush_on_err = bool(flush_on_err)

    @property
    def interface(self) -> SerialInterface:
        """Underlying :class:`SerialInterface` transport."""
        return self._set

    @property
    def flush_on_err(self) -> bool:
        """Whether transport buffers are purged on receive or protocol errors."""
        return self._flush_on_err

    def _flush_on_error(self) -> None:
        """Purge transport buffers when :attr:`flush_on_err` is enabled."""
        if self._flush_on_err and self._set.is_connected:
            self._set.flush_input()
            self._set.flush_output()

    @tag_errors
    def send_packet(
        self,
        cmd: CommandType,
        data: BytesCompatible | None = None,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> int:
        """Encode and transmit a SimpleSerial-framed packet.

        Args:
            cmd: Non-zero command byte (``1..255``) or single-character string.
            data: Optional payload data. ``None`` sends a signal-only packet.
                Defaults to ``None``.
            wait: Whether to wait for the hardware TX buffer to drain. Defaults
                to ``True``.
            timeout: Optional write timeout in seconds. Uses the transport's
                ``write_timeout`` when ``None``. Defaults to ``None``.

        Returns:
            Number of bytes written to the underlying serial transport.
        """
        frame = encode_packet(cmd, data)
        return self._set.write(frame, wait=wait, timeout=timeout)

    @tag_errors
    def send_ack(
        self,
        cmd: CommandType,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> int:
        """Send a command acknowledgment signal packet ``[cmd, 0x00]``.

        Args:
            cmd: Command byte (``1..255``) or single character to acknowledge.
            wait: Whether to wait for the hardware TX buffer to drain. Defaults
                to ``True``.
            timeout: Optional write timeout in seconds. Defaults to ``None``.

        Returns:
            Number of bytes written to the underlying serial transport.
        """
        return self.send_packet(cmd, None, wait=wait, timeout=timeout)

    @tag_errors
    def read_until_reset(self, timeout: float = 0.25) -> None:
        """Wait until the target emits :data:`RESET_SEQUENCE`.

        Args:
            timeout: Maximum seconds to wait for the reset marker. Defaults to
                ``0.25``.

        Raises:
            ValueError: If ``timeout`` is negative or non-finite.
            TimeoutError: If the reset sequence is not received in time.
        """
        timeout_s = validate_non_negative_finite(timeout, "timeout")
        try:
            self._set.read_until(RESET_SEQUENCE, timeout=timeout_s)
        except TimeoutError:
            self._flush_on_error()
            raise

    @tag_errors
    def read_packet(self, timeout: float = 0.25) -> tuple[int, bytes | None]:
        """Receive, decode, and CRC-verify a single framed packet.

        If a target :data:`RESET_SEQUENCE` arrives instead of a normal packet,
        consumes the reset marker and returns ``(0, None)``.

        Args:
            timeout: Combined maximum seconds to wait for a complete frame.
                Defaults to ``0.25``.

        Returns:
            Tuple ``(cmd, data)`` where ``cmd == 0`` and ``data is None``
            indicates a detected target reset sequence.

        Raises:
            ValueError: If ``timeout`` is invalid, an unexpected bare ``0x00``
                frame arrives, COBS decoding fails, or CRC verification fails.
            TimeoutError: If no complete packet arrives before ``timeout``.
        """
        timeout_s = validate_non_negative_finite(timeout, "timeout")
        deadline = time.monotonic() + timeout_s

        try:
            frame = self._set.read_until(SIMPLE_ACK, timeout=timeout_s)
        except TimeoutError:
            self._flush_on_error()
            raise

        if frame == SIMPLE_ACK:
            remaining = max(0.0, deadline - time.monotonic())
            tail_len = len(RESET_SEQUENCE) - 1
            peeked = self._set.peek_bytes(tail_len, timeout=remaining)
            if peeked == RESET_SEQUENCE[1:]:
                self._set.read_bytes(tail_len, timeout=remaining)
                return 0, None
            self._flush_on_error()
            raise ValueError("Received unexpected empty packet (bare 0x00 frame byte).")

        try:
            return decode_packet(frame)
        except ValueError:
            self._flush_on_error()
            raise

    @tag_errors
    def wait_ack(
        self, command: CommandType | None = None, timeout: float = 0.25
    ) -> None:
        """Wait for a generic (``[0x00]``) or command-specific ACK frame.

        Args:
            command: Expected command byte/character for ``[cmd, 0x00]``, or
                ``None`` to expect generic :data:`SIMPLE_ACK` (``[0x00]``).
                Defaults to ``None``.
            timeout: Maximum seconds to wait for the ACK frame. Defaults to
                ``0.25``.

        Raises:
            ValueError: If ``timeout`` is invalid, ``command`` is invalid, or
                unexpected bytes precede the expected ACK sequence.
            TimeoutError: If the ACK is not received before ``timeout``.
        """
        timeout_s = validate_non_negative_finite(timeout, "timeout")
        if command is not None:
            expected = bytes([parse_command_byte(command), FRAME_BYTE])
        else:
            expected = SIMPLE_ACK

        try:
            received = self._set.read_until(expected, timeout=timeout_s)
        except TimeoutError:
            self._flush_on_error()
            raise

        if len(received) != len(expected):
            self._flush_on_error()
            raise ValueError(
                "Protocol violation: unexpected data before ACK "
                f"(expected {expected!r}, got {received!r})."
            )


__all__ = [
    "CRC8_POLY",
    "CommandType",
    "FRAME_BYTE",
    "PacketDataStruct",
    "PacketSerial",
    "RESET_SEQUENCE",
    "SIMPLE_ACK",
    "cobs_decode",
    "cobs_encode",
    "crc8",
    "decode_packet",
    "encode_packet",
    "parse_command_byte",
    "parse_packet_data",
]
