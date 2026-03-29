# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Utility module for data transformation and hardware-compatible type conversion.

This module provides a collection of helper functions designed to bridge the gap
between high-level Python data structures and low-level hardware communication.
"""

from collections.abc import Sequence
from typing import Union, cast


def dict_to_str(input_dict: dict, indent: str = "") -> str:
    """Recursively converts a dictionary into a formatted string for display.

    Each key-value pair is printed on its own line, with keys left-aligned
    to the maximum width of all keys at the current dictionary level.
    Nested dictionaries are indented for readability.

    Example::

        input_dict = {
            'name': 'Device1',
            'status': 'OK',
            'metrics': {
                'temp': 42,
                'voltage': 3.3
            }
        }
        print(dict_to_str(input_dict))

        Output:
            name    = Device1
            status  = OK
            metrics =
                temp    = 42
                voltage = 3.3

    Args:
        input_dict (dict): The dictionary to convert. Keys should be strings
            (or convertible to strings) and values can be any type, including
            nested dictionaries.
        indent (str, optional): String used for indentation of nested dictionaries.
            Defaults to "".

    Returns:
        str: A formatted string representation of the dictionary, suitable for
            printing to the console.
    """
    # Find minimum width that fits all names
    min_width = 0
    for n in input_dict:
        min_width = max(min_width, len(str(n)))

    # Build string
    ret = ""
    for n in input_dict:
        if isinstance(input_dict[n], dict):
            ret += indent + str(n) + " = "
            ret += "\n" + dict_to_str(input_dict[n], indent + "    ")
        else:
            ret += indent + str(n).ljust(min_width) + " = "
            ret += str(input_dict[n]) + "\n"

    return ret


# Define type that can be converted to bytes with convert_to_bytes() function
BytesCompatible = bytes | bytearray | str | int | Sequence[Union[int, str]]


def convert_to_bytes(data: BytesCompatible) -> bytes:
    """Convert various input types to bytes.

    Supported types:
    - list or tuple of ints -> bytes
    - str -> ASCII-encoded bytes
    - int (0-255) -> single byte
    - bytes or bytearray -> bytes

    Args:
        data (BytesCompatible): Input data

    Raises:
        ValueError: If an integer is outside the byte range 0-255
        TypeError: If data is of unsupported type.

    Returns:
        bytes: Converted data
    """
    # String
    if isinstance(data, str):
        try:
            bytes_data = data.encode("ascii")
        except UnicodeEncodeError as e:
            raise ValueError("String must be ASCII") from e
    # Int
    elif isinstance(data, int):
        if not (0 <= data <= 255):
            raise ValueError(f"Integer out of byte range: {data}")
        bytes_data = bytes([data])
    # Sequence (list, tuple, bytearray, bytes)
    elif isinstance(data, (list, tuple, bytearray, bytes)):
        # bytes and bytearray: just convert directly
        if isinstance(data, (bytes, bytearray)):
            bytes_data = bytes(data)
        # list/tuple: check element types
        elif all(isinstance(x, int) and 0 <= x <= 255 for x in data):
            return bytes(cast(Sequence[int], data))
        elif all(isinstance(x, str) and len(x) == 1 for x in data):
            try:
                bytes_data = "".join(cast(Sequence[str], data)).encode("ascii")
            except UnicodeEncodeError as e:
                raise ValueError("All characters must be ASCII") from e
        else:
            raise ValueError(
                "Sequence must contain either integers 0-255 or single-character strings"
            )
    # Invalid
    else:
        raise TypeError(f"Cannot convert {type(data)} to bytes.")

    return bytes_data
