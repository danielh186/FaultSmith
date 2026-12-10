# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared core primitives used by both FaultSmith devices and drivers."""

from .errors import DeviceError, NotConnectedError, error_origin, tag_error
from .guards import requires_connection, tag_errors

__all__ = [
    "DeviceError",
    "NotConnectedError",
    "error_origin",
    "requires_connection",
    "tag_error",
    "tag_errors",
]
