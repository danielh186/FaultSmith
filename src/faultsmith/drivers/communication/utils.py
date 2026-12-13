# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Utilities for data formatting and hardware-compatible byte conversion.

This module provides helpers for turning Python values into raw ``bytes``
payloads for low-level transports and formatting nested dictionaries for human
inspection.
"""

from __future__ import annotations

__doc_title__ = "Communication Utilities"

from collections.abc import Mapping, Sequence
from typing import Any, cast

#: Input types accepted by :func:`convert_to_bytes`.
type BytesCompatible = bytes | bytearray | memoryview | str | int | Sequence[int | str]


def dict_to_str(input_dict: Mapping[Any, Any], indent: str = "") -> str:
    """Recursively format a mapping into an aligned multi-line string.

    Each key-value pair is placed on its own line, with keys left-aligned to
    the widest key at the current nesting level. Nested mappings are indented
    by four spaces per level.

    Args:
        input_dict: Mapping to format. Keys are converted via ``str()`` and
            values may include nested mappings.
        indent: Prefix string prepended to every formatted line. Defaults to
            ``""``.

    Returns:
        Formatted multi-line representation of ``input_dict``, ending with a
        newline when ``input_dict`` is non-empty, or ``""`` when empty.

    Examples:
        >>> from faultsmith.drivers.communication.utils import dict_to_str
        >>> data = {
        ...     "name": "Device1",
        ...     "status": "OK",
        ...     "metrics": {"temp": 42, "voltage": 3.3},
        ... }
        >>> print(dict_to_str(data), end="")
        name    = Device1
        status  = OK
        metrics =
            temp    = 42
            voltage = 3.3
    """
    if not input_dict:
        return ""

    min_width = max(len(str(key)) for key in input_dict)
    lines: list[str] = []

    for key, value in input_dict.items():
        if isinstance(value, Mapping):
            lines.append(f"{indent}{key} =")
            nested = dict_to_str(value, f"{indent}    ")
            if nested:
                lines.append(nested.rstrip("\n"))
        else:
            lines.append(f"{indent}{str(key).ljust(min_width)} = {value}")

    return "\n".join(lines) + "\n"


def _convert_sequence_to_bytes(seq: Sequence[int | str]) -> bytes:
    """Convert a sequence of byte integers or single ASCII characters to bytes.

    Args:
        seq: Sequence containing either integers in ``0..255`` or
            single-character ASCII strings.

    Returns:
        Encoded byte sequence.

    Raises:
        ValueError: If elements mix types, fall outside ``0..255``, are
            booleans, or contain non-ASCII / multi-character strings.
    """
    if not seq:
        return b""

    if all(
        isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 255
        for item in seq
    ):
        return bytes(cast(Sequence[int], seq))

    if all(isinstance(item, str) and len(item) == 1 for item in seq):
        try:
            return "".join(cast(Sequence[str], seq)).encode("ascii")
        except UnicodeEncodeError as err:
            raise ValueError("All characters in sequence must be 7-bit ASCII.") from err

    raise ValueError(
        "Sequence must contain either integers in 0..255 or single-character "
        "ASCII strings."
    )


def convert_to_bytes(data: BytesCompatible) -> bytes:
    """Convert supported Python values into raw ``bytes``.

    Supported inputs:

    * ``bytes``, ``bytearray``, ``memoryview`` → ``bytes``
    * ``str`` → 7-bit ASCII-encoded ``bytes``
    * ``int`` (in ``0..255``, excluding ``bool``) → single-byte ``bytes``
    * ``Sequence`` of ``int`` (in ``0..255``, excluding ``bool``) → ``bytes``
    * ``Sequence`` of single-character ASCII ``str`` → ``bytes``

    Args:
        data: Input payload to normalize as ``bytes``.

    Returns:
        Normalized immutable byte sequence.

    Raises:
        TypeError: If ``data`` is a ``bool`` or an unsupported type.
        ValueError: If a string is non-ASCII, an integer is outside ``0..255``,
            or a sequence contains invalid or mixed elements.

    Examples:
        >>> from faultsmith.drivers.communication.utils import convert_to_bytes
        >>> convert_to_bytes("AT")
        b'AT'
        >>> convert_to_bytes([0x41, 0x42])
        b'AB'
        >>> convert_to_bytes(65)
        b'A'
    """
    if isinstance(data, bool):
        raise TypeError("Cannot convert bool to bytes.")

    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)

    if isinstance(data, str):
        try:
            return data.encode("ascii")
        except UnicodeEncodeError as err:
            raise ValueError("String must contain only 7-bit ASCII.") from err

    if isinstance(data, int):
        if not 0 <= data <= 255:
            raise ValueError(f"Integer {data} out of byte range (0..255).")
        return bytes([data])

    if isinstance(data, Sequence):
        return _convert_sequence_to_bytes(data)

    raise TypeError(f"Cannot convert {type(data).__name__} to bytes.")


__all__ = [
    "BytesCompatible",
    "convert_to_bytes",
    "dict_to_str",
]
