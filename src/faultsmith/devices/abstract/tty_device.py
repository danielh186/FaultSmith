# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Linux TTY device abstraction layer for persistent serial communication.

This module provides a base class for hardware that communicates over serial interfaces.
It simplifies connection management by allowing devices to be addressed via direct
system paths or unique USB serial identifiers.
"""

__doc_title__ = "TTY Device"

import os

from ...drivers.misc import usb_utils
from .device_base import Device


class TTYDevice(Device):
    """Abstract base class for devices that communicate over a linux tty interface."""

    def __init__(
        self, tty_or_id: str, name: str | None = None, id: str | int = ""
    ) -> None:
        """Resolve tty path of serial device form name or id.

        Args:
            tty_or_id (str, optional): Device path or USB serial ID.
            name (str | None): Optional human-readable name of the device.
                Defaults to the class name if not provided.
            id (str | int): Optional identifier for the device, e.g., serial number,
                USB address, or network address.

        Notes:
            Subclasses can extend this constructor to initialize device-specific
            attributes but must call this function (via super() or explicitly)
            to ensure correct initialization.
        """
        # Resolve tty device
        self._tty_or_id = tty_or_id
        self._tty = self.resolve_tty_path(tty_or_id)

        if not id:
            id = self._tty
        Device.__init__(self, name, id)

    def resolve_tty_path(self, tty_or_id: str) -> str:
        """Resolve tty path of serial device form name or id.

        Args:
            tty_or_id (str): Device path or USB serial ID.

        Returns:
            str: Resolved tty path.

        Raises:
            FileNotFoundError: If tty path is not found.
        """
        if tty_or_id.startswith("/dev/tty"):
            if os.path.exists(tty_or_id):
                return tty_or_id
            else:
                raise FileNotFoundError(f"TTY device '{tty_or_id}' not found.")
        else:
            return usb_utils.find_tty_by_id(tty_or_id)
