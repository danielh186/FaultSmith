# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base classes, decorators, and mixins for FaultSmith devices."""

__doc_title__ = "Abstract Devices"

from .device_base import (
    Device,
    DeviceError,
    NotConnectedError,
    requires_connection,
)
from .device_mixins import Recoverable, Resettable, recoverable
from .scpi_device import (
    SCPIDevice,
    SerialConnectable,
    TCPConnectable,
    USBTMCConnectable,
)

__all__ = [
    "Device",
    "DeviceError",
    "NotConnectedError",
    "Recoverable",
    "Resettable",
    "SCPIDevice",
    "SerialConnectable",
    "TCPConnectable",
    "USBTMCConnectable",
    "recoverable",
    "requires_connection",
]
