# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared argument validation helpers for devices and drivers."""

from __future__ import annotations

import math
import os
from pathlib import Path


def validate_finite_real(
    value: object,
    name: str,
    *,
    allow_zero: bool = True,
    allow_negative: bool = False,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    """Validate that ``value`` is a finite real number satisfying bounds.

    Rejects booleans explicitly even though :class:`bool` subclasses
    :class:`int` in Python.

    Args:
        value: Candidate numeric value to validate.
        name: Human-readable parameter name for error messages.
        allow_zero: Whether ``0`` is permitted. Defaults to ``True``.
        allow_negative: Whether negative values are permitted when
            ``min_value`` is ``None``. Defaults to ``False``.
        min_value: Optional inclusive lower bound. Defaults to ``None``.
        max_value: Optional inclusive upper bound. Defaults to ``None``.

    Returns:
        Validated number converted to ``float``.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int`` or ``float``.
        ValueError: If ``value`` is non-finite or violates sign/range limits.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number, got {type(value).__name__}.")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}.")
    if not allow_negative and min_value is None and value < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}.")
    if not allow_zero and value == 0:
        raise ValueError(f"{name} must be positive, got {value!r}.")
    if min_value is not None and max_value is not None:
        if value < min_value or value > max_value:
            raise ValueError(
                f"{name} {value} is out of bounds [{min_value}, {max_value}]."
            )
    else:
        if min_value is not None and value < min_value:
            raise ValueError(f"{name} must be >= {min_value}, got {value!r}.")
        if max_value is not None and value > max_value:
            raise ValueError(f"{name} must be <= {max_value}, got {value!r}.")
    return float(value)


def validate_positive_finite(value: object, name: str) -> float:
    """Validate that ``value`` is a finite strictly positive real number.

    Args:
        value: Candidate numeric value to validate.
        name: Human-readable parameter name for error messages.

    Returns:
        Validated number converted to ``float``.
    """
    return validate_finite_real(value, name, allow_zero=False, allow_negative=False)


def validate_non_negative_finite(value: object, name: str) -> float:
    """Validate that ``value`` is a finite non-negative real number.

    Args:
        value: Candidate numeric value to validate.
        name: Human-readable parameter name for error messages.

    Returns:
        Validated number converted to ``float``.
    """
    return validate_finite_real(value, name, allow_zero=True, allow_negative=False)


def validate_real_in_bounds(
    value: object, name: str, *, min_value: float, max_value: float
) -> float:
    """Validate that ``value`` is a finite real number in ``[min_value, max_value]``.

    Args:
        value: Candidate numeric value to validate.
        name: Human-readable parameter name for error messages.
        min_value: Inclusive lower bound.
        max_value: Inclusive upper bound.

    Returns:
        Validated number converted to ``float``.
    """
    return validate_finite_real(
        value,
        name,
        allow_negative=True,
        min_value=min_value,
        max_value=max_value,
    )


def validate_int(
    value: object,
    name: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """Validate that ``value`` is an integer (excluding ``bool``) within bounds.

    Args:
        value: Candidate value to validate.
        name: Human-readable parameter name for error messages.
        min_value: Optional inclusive lower bound. Defaults to ``None``.
        max_value: Optional inclusive upper bound. Defaults to ``None``.

    Returns:
        Validated ``int`` value.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int``.
        ValueError: If ``value`` falls outside ``[min_value, max_value]``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}.")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value!r}.")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value!r}.")
    return value


def validate_positive_int(value: object, name: str) -> int:
    """Validate that ``value`` is an integer strictly greater than zero.

    Args:
        value: Candidate value to validate.
        name: Human-readable parameter name for error messages.

    Returns:
        Validated positive ``int`` value.
    """
    return validate_int(value, name, min_value=1)


def resolve_existing_file_path(path: str | os.PathLike[str], name: str) -> Path:
    """Resolve ``path`` to the absolute path of an existing file.

    A leading ``~`` is expanded to the home directory, relative paths are taken
    from the current working directory and symbolic links are followed.

    Args:
        path: Candidate file path.
        name: Human-readable parameter name for error messages.

    Returns:
        Absolute, resolved path.

    Raises:
        FileNotFoundError: If nothing or something other than a file is there.
    """
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"{name} is not an existing file: {resolved}")
    return resolved


__all__ = [
    "resolve_existing_file_path",
    "validate_finite_real",
    "validate_int",
    "validate_non_negative_finite",
    "validate_positive_finite",
    "validate_positive_int",
    "validate_real_in_bounds",
]
