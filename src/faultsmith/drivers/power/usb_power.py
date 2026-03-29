# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Provides `USBPower` class to control USB hub port power via `uhubctl`.

Features:
    - Automatically identifies a USB device from multiple formats:
        - Hub path + port number (from uhubctl)
        - Bus + device numbers (from lsusb)
        - TTY device
        - serial ID (from /dev/serial-by-id)
    - Checks if `uhubctl` is installed and user has permissions.
    - Verifies if a specific port supports per-port power switching.
    - Provides methods to turn off, turn on, or power cycle the USB port.
"""

import logging
import re
import shutil
import subprocess

from ..misc.usb_utils import (
    find_tty_by_id,
    find_usb_port_by_busdev,
    find_usb_port_by_dev_path,
    find_usb_port_by_tty,
)


class USBPower:
    """Provides methods to control USB power for a single device/port.

    The class attempts to resolve the device identifier (string or dict) to
    a hub path and port number. It then verifies if `uhubctl` is available
    and whether the port supports power switching.

    Attributes:
        _device (str|dict): Original device identifier provided by the user.
        _usb_hub_path (str): Path to the USB hub controlling the port.
        _usb_port_num (str): Port number on the hub controlling the device.
        _usb_power_required (bool): If True, raise exceptions on errors.
        usb_power_available (bool): True if uhubctl can control the port.
    """

    _device: str | dict
    _usb_hub_path: str
    _usb_port_num: str
    _usb_power_required: bool
    usb_power_available: bool

    def __init__(self, device: str | dict, required: bool = False) -> None:
        """Initialize USBPower for a given device.

        Args:
            device (str|dict): Device identifier. Can be:

                - dict with {"hub_path", "port_num"} from uhubctl
                - dict with {"bus", "device"} from lsusb
                - TTY like "/dev/ttyUSB0" or "ttyUSB0"
                - serial ID substring

            required (bool): If True, raises RuntimeError when power switching is
                unavailable or device canot be uniquely identified.
                If False. only warnings are issued.

        Raises:
            RuntimeError: If power switching is unavailable but required.
        """
        self._usb_power_required = required

        # Find _usb_hub_path and _usb_port_num based on different descriptors
        try:
            if isinstance(device, dict):
                # Hub path and number (from uhubctl)
                if set(device.keys()) == {"hub_path", "port_num"}:  # from uhubctl
                    self._usb_hub_path = device["hub_path"]
                    self._usb_port_num = device["port_num"]
                # USB Bus and Device (from lsusb)
                elif set(device.keys()) == {"bus", "device"}:  # from lsusb
                    self._usb_hub_path, self._usb_port_num = find_usb_port_by_busdev(
                        device["bus"], device["device"]
                    )

            elif isinstance(device, str):
                # Devfs path
                if device.startswith("/dev/tty"):
                    self._usb_hub_path, self._usb_port_num = find_usb_port_by_dev_path(
                        device
                    )
                # TTY device
                elif device.startswith("tty"):
                    self._usb_hub_path, self._usb_port_num = find_usb_port_by_tty(
                        device
                    )
                # Try to match with serial ID (from /dev/serial-by-id)
                else:
                    self._usb_hub_path, self._usb_port_num = find_usb_port_by_tty(
                        find_tty_by_id(device)
                    )
        except Exception as e:
            msg_main = f"Cannot uniquely identify USB device that matches: `{device}`"
            msg_detail = f"Details: {e}"

            if required:
                # raise exception with full details
                raise RuntimeError(f"{msg_main}\n    {msg_detail}") from e
            else:
                # A single call with an embedded newline and indentation
                logging.warning(f"{msg_main}\n    {msg_detail}")

        if self._uhubctl_available() and self._uhubctl_supports_power_switching():
            self.usb_power_available = True
        else:
            self.usb_power_available = False
            if self._usb_power_required:
                raise RuntimeError(
                    "USB power switching is required, but the port"
                    f" {self._usb_hub_path}:{self._usb_port_num}"
                    " does not support power control or uhubctl is not available."
                )

    def usb_power_off(self) -> None:
        """Turn off power to the USB port via uhubctl."""
        if not self.usb_power_available:
            logging.warning("USB power switching is not available for this device.")

        subprocess.run(
            [
                "uhubctl",
                "-l",
                str(self._usb_hub_path),
                "-p",
                str(self._usb_port_num),
                "-a",
                "off",
            ],
            text=True,
            capture_output=True,
            check=True,
        )

    def usb_power_on(self) -> None:
        """Turn on power to the USB port via uhubctl."""
        if not self.usb_power_available:
            logging.warning("USB power switching is not available for this device.")

        subprocess.run(
            [
                "uhubctl",
                "-l",
                str(self._usb_hub_path),
                "-p",
                str(self._usb_port_num),
                "-a",
                "on",
            ],
            text=True,
            capture_output=True,
            check=True,
        )

    def usb_power_cycle(self) -> None:
        """Power cycle the USB port via uhubctl."""
        if not self.usb_power_available:
            logging.warning("USB power switching not available.")
            return

        subprocess.run(
            [
                "uhubctl",
                "-l",
                str(self._usb_hub_path),
                "-p",
                str(self._usb_port_num),
                "-a",
                "cycle",
            ],
            text=True,
            capture_output=True,
            check=True,
        )

    def _uhubctl_available(self) -> bool:
        """Check if `uhubctl` is installed and accessible.

        Returns:
            bool: True if uhubctl is installed and user has permissions.
                Otherwise False.
        """
        # Check if uhubctl is installed
        if shutil.which("uhubctl") is None:
            logging.warning(
                "'uhubctl' is not installed. Please install it:\n"
                "    sudo apt isntall uhubctl"
            )
            return False

        # Check if user has permissions (try listing hubs)
        try:
            subprocess.run(["uhubctl"], text=True, capture_output=True, check=True)
            return True  # Success, permissions ok
        except subprocess.CalledProcessError as e:
            if "There were permission problems while accessing USB." in e.stderr:
                logging.warning(
                    "Cannot access USB via uhubctl. Does your user have the correct permissions?\n"
                    "    see: https://github.com/mvp/uhubctl#linux-usb-permissions"
                )
            return False

    def _uhubctl_supports_power_switching(self) -> bool:
        """Check if the USB port supports per-port power switching.

        Returns:
            bool: True if the port supports switching, False otherwise.
        """
        # Ensure _usb_hub_path and _usb_port_num are defined
        if not hasattr(self, "_usb_hub_path") or not hasattr(self, "_usb_port_num"):
            logging.warning(
                "USB hub path and port number not set, cannot check power switching"
            )
            return False

        try:
            result = subprocess.run(
                ["uhubctl", "-l", self._usb_hub_path],
                text=True,
                capture_output=True,
                check=True,
            )
        except subprocess.CalledProcessError as e:
            # If uhubctl fails, assume power switching is not available
            logging.warning(
                f"uhubctl failed while checking power switching:\n    {e.stderr}"
            )
            return False

        # Parse output to find the port
        for line in result.stdout.splitlines():
            # Match lines like: "  Port 2: 0503"
            m = re.match(rf"\s*Port\s+{self._usb_port_num}:\s+", line)
            if m:
                return True

        # No line for given hub and port found
        return False
