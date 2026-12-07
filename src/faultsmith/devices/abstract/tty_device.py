# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Provide a Linux TTY device abstraction layer for persistent serial communication.

This module provides the :class:`TTYDevice` base class for hardware that communicates
over serial interfaces. It extends the base :class:`.device_base.Device` to simplify
connection management by allowing devices to be addressed via direct system paths
or unique USB serial identifiers. For more information on the base device capabilities,
refer to the :class:`.device_base.Device` documentation.
"""

__doc_title__ = "TTY Device"

import os

from ...drivers.misc import usb_utils
from .device_base import Device


class TTYDevice(Device):
    """Define an abstract base class for devices that communicate over a linux tty interface."""

    #: The original tty path or ID used for initialization.
    _tty_or_id: str

    #: The resolved absolute path to the tty device.
    _tty: str

    def __init__(
        self, tty_or_id: str, name: str | None = None, id: str | int = ""
    ) -> None:
        """Initialize a new TTYDevice and resolve its tty path from name or id.

        Args:
            tty_or_id: Device path or USB serial ID.
            name: Optional human-readable name of the device. Defaults to None.
            id: Optional identifier for the device, e.g., serial number,
                USB address, or network address. Defaults to an empty string.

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
        """Resolve tty path of serial device from name or id.

        Args:
            tty_or_id: Device path or USB serial ID.

        Returns:
            Resolved tty path.

        Raises:
            FileNotFoundError: If tty path is not found.
        """
        if tty_or_id.startswith("/dev/"):
            possible_path = os.path.realpath(tty_or_id)
        elif tty_or_id.startswith("tty"):
            possible_path = f"/dev/{tty_or_id}"
        else:
            possible_path = usb_utils.find_tty_by_id(tty_or_id)

        if not (possible_path.startswith("/dev/tty") and os.path.exists(possible_path)):
            raise FileNotFoundError(f"No tty device found matching '{tty_or_id}'.")

        return possible_path
