# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Pure SCPI / IEEE 488.2 protocol parsers and binary block codecs.

All functions in this module are pure and perform no hardware I/O, so they can
be deterministically unit-tested without sockets, USB devices, or serial ports.
"""

from __future__ import annotations

__doc_title__ = "SCPI Protocol"

import math
import re
from dataclasses import dataclass

from .errors import SCPIError, SCPIErrorEntry

#: Maximum payload length representable by an IEEE 488.2 definite-length block.
_MAX_BINARY_BLOCK_LEN: int = 999_999_999

#: Pattern matching a ``SYST:ERR?`` reply such as ``-113,"Undefined header"``.
_ERROR_RE: re.Pattern[str] = re.compile(
    r"^\s*([+-]?\d+)\s*,\s*(?:\"([^\"]*)\"|'([^']*)'|(.*))\s*$"
)

#: Canonical truthy tokens returned by SCPI boolean queries.
_TRUE_TOKENS: frozenset[str] = frozenset({"1", "ON", "TRUE"})

#: Canonical falsy tokens returned by SCPI boolean queries.
_FALSE_TOKENS: frozenset[str] = frozenset({"0", "OFF", "FALSE"})


@dataclass(frozen=True)
class SCPIIdentity:
    """Parsed instrument identification returned by ``*IDN?``."""

    #: Instrument manufacturer (field 1), or ``""`` if omitted.
    manufacturer: str

    #: Instrument model name (field 2), or ``""`` if omitted.
    model: str

    #: Instrument serial number (field 3), or ``""`` if omitted.
    serial: str

    #: Instrument firmware version (field 4), or ``""`` if omitted.
    firmware: str

    #: Original stripped ``*IDN?`` response string.
    raw: str


def parse_idn(response: str) -> SCPIIdentity:
    """Parse an IEEE 488.2 ``*IDN?`` identification response.

    Standard instruments return four comma-separated fields
    (``manufacturer,model,serial,firmware``). Missing fields default to ``""``
    and extra commas in the firmware field are preserved intact.

    Args:
        response: Raw string returned by ``*IDN?``.

    Returns:
        Structured :class:`SCPIIdentity`.

    Raises:
        SCPIError: If ``response`` is blank.
    """
    raw = response.strip()
    if not raw:
        raise SCPIError("Empty *IDN? response.")
    parts = [part.strip() for part in raw.split(",", maxsplit=3)]
    while len(parts) < 4:
        parts.append("")
    return SCPIIdentity(
        manufacturer=parts[0],
        model=parts[1],
        serial=parts[2],
        firmware=parts[3],
        raw=raw,
    )


def parse_error_entry(response: str) -> SCPIErrorEntry:
    """Parse a single ``SYST:ERR?`` response into an :class:`SCPIErrorEntry`.

    Handles quoted messages (``-113,"Undefined header"``), single-quoted
    messages, and unquoted messages (``0,No error``).

    Args:
        response: Raw string returned by ``SYST:ERR?``.

    Returns:
        Parsed :class:`SCPIErrorEntry`.

    Raises:
        SCPIError: If ``response`` does not match ``<code>,<message>``.
    """
    match = _ERROR_RE.match(response)
    if match is None:
        raise SCPIError(f"Malformed SYST:ERR? response: {response!r}")
    code = int(match.group(1))
    msg = (
        match.group(2)
        if match.group(2) is not None
        else match.group(3)
        if match.group(3) is not None
        else (match.group(4) or "")
    )
    return SCPIErrorEntry(code=code, message=msg.strip())


def parse_binary_block_header(header: bytes) -> tuple[int, int]:
    """Parse an IEEE 488.2 definite-length arbitrary binary block header.

    A definite-length block begins with ``#<n><length>`` where ``<n>`` is a
    single ASCII digit ``1``–``9`` and ``<length>`` is ``n`` ASCII digits
    giving the exact byte count of the binary payload.

    Args:
        header: Leading bytes of the block, containing at least the full
            ``#<n><length>`` header.

    Returns:
        Tuple ``(header_length, payload_length)`` in bytes.

    Raises:
        SCPIError: If ``header`` does not start with ``#``, uses indefinite
            length (``#0``), is truncated, or contains non-ASCII digits.
    """
    if len(header) < 2 or header[0:1] != b"#":
        raise SCPIError(
            f"Expected IEEE 488.2 binary block starting with '#', got {header[:16]!r}."
        )
    digits_byte = header[1:2]
    if not digits_byte.isdigit():
        raise SCPIError(f"Invalid IEEE 488.2 header digit count byte: {digits_byte!r}.")
    num_digits = int(digits_byte)
    if num_digits == 0:
        raise SCPIError(
            "Indefinite-length IEEE 488.2 binary blocks (#0) are not supported."
        )
    header_len = 2 + num_digits
    if len(header) < header_len:
        raise SCPIError(
            f"Truncated IEEE 488.2 header: expected {header_len} bytes, "
            f"got {len(header)}."
        )
    length_bytes = header[2:header_len]
    if not length_bytes.isdigit():
        raise SCPIError(f"Non-numeric IEEE 488.2 block length field: {length_bytes!r}.")
    return header_len, int(length_bytes)


def extract_binary_block(data: bytes) -> bytes:
    r"""Extract the raw payload from a complete IEEE 488.2 binary block buffer.

    Any trailing line terminators (``\r`` or ``\n``) after the declared
    payload length are ignored; unexpected non-terminator trailing bytes raise
    :class:`SCPIError`.

    Args:
        data: Complete binary block message starting with ``#<n><length>``.

    Returns:
        Exact payload bytes of length ``payload_length``.

    Raises:
        SCPIError: If the header is malformed, the payload is truncated, or
            unexpected non-terminator bytes follow the payload.
    """
    header_len, payload_len = parse_binary_block_header(data)
    end = header_len + payload_len
    if len(data) < end:
        raise SCPIError(
            f"Truncated IEEE 488.2 binary block: expected {payload_len} payload "
            f"bytes, got {len(data) - header_len}."
        )
    trailing = data[end:]
    if trailing.strip(b"\r\n"):
        raise SCPIError(
            f"Unexpected trailing bytes after IEEE 488.2 binary block: "
            f"{trailing[:16]!r}."
        )
    return data[header_len:end]


def encode_binary_block(payload: bytes) -> bytes:
    """Encode ``payload`` as an IEEE 488.2 definite-length binary block.

    Args:
        payload: Raw binary payload to frame.

    Returns:
        Framed bytes ``b"#<n><length>" + payload``.

    Raises:
        ValueError: If ``len(payload)`` exceeds 999,999,999 bytes.
    """
    length = len(payload)
    if length > _MAX_BINARY_BLOCK_LEN:
        raise ValueError(
            f"Binary block payload length {length} exceeds IEEE 488.2 maximum "
            f"({_MAX_BINARY_BLOCK_LEN})."
        )
    length_str = str(length)
    header = f"#{len(length_str)}{length_str}".encode("ascii")
    return header + payload


def parse_scpi_bool(text: str) -> bool:
    """Parse a SCPI boolean reply (``1``/``0``, ``ON``/``OFF``, ``TRUE``/``FALSE``).

    Args:
        text: Raw SCPI response string.

    Returns:
        Parsed boolean value.

    Raises:
        ValueError: If ``text`` is not a recognized SCPI boolean token.
    """
    token = text.strip().upper()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    raise ValueError(f"Cannot parse SCPI boolean from {text!r}.")


def parse_scpi_float(text: str) -> float:
    """Parse a SCPI floating-point reply.

    Args:
        text: Raw SCPI response string (e.g. ``"1.250E-03"``).

    Returns:
        Parsed floating-point value.

    Raises:
        ValueError: If ``text`` cannot be parsed as a float.
    """
    stripped = text.strip()
    if not stripped:
        raise ValueError("Cannot parse SCPI float from empty string.")
    return float(stripped)


def parse_scpi_int(text: str) -> int:
    """Parse a SCPI integer reply.

    Accepts both plain integers (``"42"``) and exact integer values formatted
    in scientific notation (``"1.000E+02"``), which many SCPI instruments emit.

    Args:
        text: Raw SCPI response string.

    Returns:
        Parsed integer value.

    Raises:
        ValueError: If ``text`` is not an exact integer representation.
    """
    stripped = text.strip()
    if not stripped:
        raise ValueError("Cannot parse SCPI int from empty string.")
    try:
        return int(stripped)
    except ValueError:
        pass
    value = float(stripped)
    if not math.isfinite(value) or not value.is_integer():
        raise ValueError(f"Cannot parse SCPI int from {text!r}.")
    return int(value)


def parse_scpi_float_list(text: str, *, sep: str = ",") -> list[float]:
    """Parse a delimiter-separated list of SCPI floating-point values.

    Args:
        text: Raw SCPI response string (e.g. ``"1.0,2.5,3.0E-1"``).
        sep: Field separator string. Defaults to ``","``.

    Returns:
        List of parsed floats; empty list when ``text`` is blank.

    Raises:
        ValueError: If ``sep`` is empty or any item is not a valid float.
    """
    if not sep:
        raise ValueError("Separator must not be empty.")
    stripped = text.strip()
    if not stripped:
        return []
    return [parse_scpi_float(part) for part in stripped.split(sep)]


__all__ = [
    "SCPIIdentity",
    "encode_binary_block",
    "extract_binary_block",
    "parse_binary_block_header",
    "parse_error_entry",
    "parse_idn",
    "parse_scpi_bool",
    "parse_scpi_float",
    "parse_scpi_float_list",
    "parse_scpi_int",
]
