# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Provide control over USB port power via the ``uhubctl`` command-line utility.

This module allows checking and switching the power state of USB ports
under Linux. It supports automatically resolving various device identifiers
(such as TTY paths, serial IDs, or bus/device numbers) to the correct
USB hub path and port number using ``uhubctl``.

Examples:
    Toggle USB power for a target device:

    .. code-block:: python

        from faultsmith.drivers.power.usb_power import USBPower

        # Initialize power control by specifying a TTY device path
        power = USBPower(device="/dev/ttyUSB0", required=True)

        # Turn power off
        power.power_off()

        # Turn power on
        power.power_on()

        # Power cycle the port with a 2.5-second delay
        power.power_cycle(delay=2.5)
"""

__doc_title__ = "USB Power"

import logging
import re
import shutil
import subprocess
from typing import Any, override

from ...devices.abstract.device_base import skip_error_handling
from ..misc.usb_utils import (
    find_tty_by_id,
    find_usb_port_by_busdev,
    find_usb_port_by_devfs_path,
    find_usb_port_by_tty,
)
from .power_switch import PowerSwitch


class USBPower(PowerSwitch):
    """Control USB port power switching using the ``uhubctl`` utility.

    Provide methods to control USB power for a single device/port. This class
    can automatically resolve various device identifiers (like TTY paths,
    serial IDs, or bus/device numbers) to the correct USB hub and port.

    This class implements the :class:`~.power_switch.PowerSwitch` interface,
    allowing it to be used interchangeably with other power switching devices.
    If the attached device has an external power supply in addition to USB
    power, subclasses can override :meth:`power_on`, :meth:`power_off`, and
    :attr:`is_on` to control the external power, while still using
    :meth:`usb_power_on`, :meth:`usb_power_off`, and :attr:`usb_is_on` to
    independently control and query the USB connection.

    Examples:
        Inherit directly from :class:`USBPower` in a device definition:

        .. code-block:: python

            from faultsmith.devices.abstract.device_base import Device
            from faultsmith.drivers.power.usb_power import USBPower

            class MyDevice(Device, USBPower):
                def __init__(self, device: str) -> None:
                    Device.__init__(self)
                    USBPower.__init__(self, device=device, required=True)
    """

    #: The original device identifier provided by the user.
    _usb_power_device_identifier: str | dict[str, Any]

    #: The path to the USB hub controlling the port, or None if unresolved.
    _usb_hub_path: str | None

    #: The port number on the hub controlling the device, or None if unresolved.
    _usb_port_num: str | None

    #: A flag indicating whether to raise exceptions if power switching is unavailable.
    _usb_power_required: bool

    #: A flag indicating whether ``uhubctl`` power control is available on this port.
    usb_power_available: bool

    def __init__(self, device: str | dict[str, Any], required: bool = False) -> None:
        """Initialize the USB power control for a single device or port.

        Resolve the device identifier to a hub path and port number, then check
        whether ``uhubctl`` is available and supports power switching on this
        port.

        Args:
            device: The device identifier. Can be a dictionary containing keys
                ``hub_path`` and ``port_num``, a dictionary containing keys
                ``bus`` and ``device``, a TTY path (e.g., ``/dev/ttyUSB0``),
                or a serial ID.
            required: A flag indicating whether to raise a RuntimeError when
                power switching is unavailable or when the device cannot be
                uniquely identified. Defaults to False.

        Raises:
            RuntimeError: If power switching is unavailable or unresolved,
                and required is True.
        """
        self._usb_power_device_identifier = device
        self._usb_power_required = required
        self._usb_hub_path = None
        self._usb_port_num = None

        # Find _usb_hub_path and _usb_port_num based on different descriptors
        try:
            if isinstance(device, dict):
                # Hub path and number (from uhubctl)
                if set(device.keys()) == {"hub_path", "port_num"}:  # from uhubctl
                    self._usb_hub_path = device["hub_path"]
                    self._usb_port_num = device["port_num"]
                # Full hub path string provided without explicit port number
                elif "hub_path" in device and "port_num" not in device:
                    full_path = device["hub_path"]
                    if re.match(r"^\d+-\d+(\.\d+)*$", full_path):
                        self._usb_hub_path = full_path.rsplit(".", 1)[0]
                        self._usb_port_num = full_path.rsplit(".", 1)[1]
                    else:
                        raise ValueError(f"Invalid USB hub path format: {full_path}")
                # USB Bus and Device (from lsusb)
                elif set(device.keys()) == {"bus", "device"}:  # from lsusb
                    self._usb_hub_path, self._usb_port_num = find_usb_port_by_busdev(
                        device["bus"], device["device"]
                    )

            elif isinstance(device, str):
                # Direct hub path string (e.g., "1.4", "1-4", "1-6.4.1")
                if re.match(r"^\d+([.-]\d+)*$", device):
                    delim = "." if "." in device else "-"
                    self._usb_hub_path, self._usb_port_num = (
                        device.rsplit(delim, 1)[0],
                        device.rsplit(delim, 1)[1],
                    )
                # Devfs path (handles /dev/tty*, /dev/bus/usb/*, /dev/serial/by-id/*)
                elif device.startswith("/dev/"):
                    self._usb_hub_path, self._usb_port_num = (
                        find_usb_port_by_devfs_path(device)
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
                raise RuntimeError(f"{msg_main}\n    {msg_detail}") from e
            else:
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

    def usb_power_on(self) -> None:
        """Turn on power to the USB port via ``uhubctl``."""
        if not self.usb_power_available:
            logging.warning("USB power switching is not available for this device.")
            return

        if self._usb_hub_path is not None and self._usb_port_num is not None:
            self._run_uhubctl(
                [
                    "-l",
                    str(self._usb_hub_path),
                    "-p",
                    str(self._usb_port_num),
                    "-a",
                    "on",
                ]
            )

    def usb_power_off(self) -> None:
        """Turn off power to the USB port via ``uhubctl``."""
        if not self.usb_power_available:
            logging.warning("USB power switching is not available for this device.")
            return

        if self._usb_hub_path is not None and self._usb_port_num is not None:
            self._run_uhubctl(
                [
                    "-l",
                    str(self._usb_hub_path),
                    "-p",
                    str(self._usb_port_num),
                    "-a",
                    "off",
                ]
            )

    def usb_power_cycle(self, delay: float = 1.0) -> None:
        """Power cycle the USB port via ``uhubctl``.

        Args:
            delay: The time to wait in seconds before powering back on.
                Defaults to 1.0.
        """
        if not self.usb_power_available:
            logging.warning("USB power switching not available.")
            return

        if self._usb_hub_path is not None and self._usb_port_num is not None:
            self._run_uhubctl(
                [
                    "-l",
                    str(self._usb_hub_path),
                    "-p",
                    str(self._usb_port_num),
                    "-a",
                    "cycle",
                    "-d",
                    str(delay),
                ]
            )

    @property
    def usb_is_on(self) -> bool | None:
        """The current power state of the USB port.

        Returns:
            True if the port is currently powered, False if not, or None if the
            power state cannot be determined or switching is unavailable.
        """
        if (
            not self.usb_power_available
            or self._usb_hub_path is None
            or self._usb_port_num is None
        ):
            return None

        try:
            result = self._run_uhubctl(["-l", str(self._usb_hub_path)])
        except subprocess.CalledProcessError as e:
            logging.warning(f"Failed to read USB power state: {e.stderr}")
            return None

        # Parse output:
        #   "Port 2: 0503 power highspeed enable connect" vs "Port 2: 0000 off"
        for line in result.stdout.splitlines():
            m = re.match(rf"\s*Port\s+{self._usb_port_num}:\s+(.*)", line)
            if m:
                status = m.group(1)
                return "power" in status

        return None

    @usb_is_on.setter
    def usb_is_on(self, value: bool) -> None:
        if value:
            self.usb_power_on()
        else:
            self.usb_power_off()

    # ---------------------------------------------------------------------------- #
    #                     Override default power_switch methods                    #
    # ---------------------------------------------------------------------------- #
    @override
    def power_on(self) -> None:
        self.usb_power_on()

    @override
    def power_off(self) -> None:
        self.usb_power_off()

    @override
    def power_cycle(self, delay: float = 1.0) -> None:
        self.usb_power_cycle(delay)

    @property
    @override
    def is_on(self) -> bool | None:
        return self.usb_is_on

    @is_on.setter
    def is_on(self, value: bool) -> None:
        if value:
            self.power_on()
        else:
            self.power_off()

    # ---------------------------------------------------------------------------- #
    #                                Private helpers                               #
    # ---------------------------------------------------------------------------- #
    @skip_error_handling
    def _run_uhubctl(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        """Execute ``uhubctl`` with the specified arguments.

        Args:
            args: The list of arguments to pass to ``uhubctl``.

        Returns:
            The completed process execution result.

        Raises:
            subprocess.CalledProcessError: If the command execution fails.
        """
        return subprocess.run(
            ["uhubctl"] + args,
            text=True,
            capture_output=True,
            check=True,
        )

    def _uhubctl_available(self) -> bool:
        """Verify if ``uhubctl`` is installed and accessible.

        Returns:
            True if ``uhubctl`` is installed and accessible with correct
            permissions, False otherwise.
        """
        # Check if uhubctl is installed
        if shutil.which("uhubctl") is None:
            logging.warning(
                "'uhubctl' is not installed. Please install it:\n"
                "    sudo apt install uhubctl"
            )
            return False

        # Check if user has permissions (try listing hubs)
        try:
            self._run_uhubctl([])
            return True  # Success, permissions ok
        except subprocess.CalledProcessError as e:
            if "There were permission problems while accessing USB." in e.stderr:
                logging.warning(
                    "Cannot access USB via uhubctl. Does your user have the correct permissions?\n"
                    "    see: https://github.com/mvp/uhubctl#linux-usb-permissions"
                )
            return False

    def _uhubctl_supports_power_switching(self) -> bool:
        """Determine if the USB port supports per-port power switching.

        Returns:
            True if the port supports power switching, False otherwise.
        """
        # Ensure _usb_hub_path and _usb_port_num are defined
        if self._usb_hub_path is None or self._usb_port_num is None:
            logging.warning(
                "USB hub path and port number not set, cannot check power switching"
            )
            return False

        try:
            result = self._run_uhubctl(["-l", self._usb_hub_path])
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
