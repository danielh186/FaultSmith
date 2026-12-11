# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared core primitives used by both FaultSmith devices and drivers."""

from .errors import DeviceError, NotConnectedError, SDKError, error_origin, tag_error
from .guards import requires_connection, tag_errors
from .validation import (
    validate_finite_real,
    validate_int,
    validate_non_negative_finite,
    validate_positive_finite,
    validate_positive_int,
    validate_real_in_bounds,
)

__all__ = [
    "DeviceError",
    "NotConnectedError",
    "SDKError",
    "error_origin",
    "requires_connection",
    "tag_error",
    "tag_errors",
    "validate_finite_real",
    "validate_int",
    "validate_non_negative_finite",
    "validate_positive_finite",
    "validate_positive_int",
    "validate_real_in_bounds",
]
