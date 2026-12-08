# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for :mod:`faultsmith.drivers.misc.usb_utils`."""

import pytest

from faultsmith.drivers.misc import usb_utils
from tests.hil.conftest import USBHILConfig


@pytest.mark.usb_hardware
class TestUSBUtilsHIL:
    """Verify sysfs and TTY resolution against a configured physical USB adapter."""

    def test_find_usb_port_by_serial(self, usb_hil_config: USBHILConfig) -> None:
        """Verify resolving (hub, port) by USB serial ID.

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        query = usb_utils.USBDeviceInfo(serial=usb_hil_config.serial_id)
        result = usb_utils.find_usb_port_by_device_info(query)
        assert result is not None
        hub, port = result
        if usb_hil_config.expected_hub:
            assert hub == usb_hil_config.expected_hub
        if usb_hil_config.expected_port:
            assert port == usb_hil_config.expected_port

    def test_device_info_and_topology_roundtrip(
        self, usb_hil_config: USBHILConfig
    ) -> None:
        """Verify sysfs path, metadata, and bus/dev reverse lookup roundtrip.

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        query = usb_utils.USBDeviceInfo(serial=usb_hil_config.serial_id)
        hub_port = usb_utils.find_usb_port_by_device_info(query)
        assert hub_port is not None
        hub, port = hub_port

        sysfs_dir = usb_utils.get_sysfs_path_by_usb_port(hub, port)
        assert sysfs_dir

        info = usb_utils.get_device_info_by_usb_port(hub, port)
        assert info.serial == usb_hil_config.serial_id
        if usb_hil_config.vid:
            assert info.idVendor == usb_hil_config.vid
        if usb_hil_config.pid:
            assert info.idProduct == usb_hil_config.pid

        bus, dev = usb_utils.find_busdev_by_usb_port(hub, port)
        dev_path = usb_utils.get_devfs_path_by_busdev(bus, dev)
        assert f"{bus:03d}" in dev_path
        assert f"{dev:03d}" in dev_path
        assert usb_utils.find_usb_port_by_busdev(bus, dev) == (hub, port)

    def test_tty_resolution_roundtrip(self, usb_hil_config: USBHILConfig) -> None:
        """Verify TTY lookup by serial ID and reverse port lookup from TTY.

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        tty = usb_utils.find_tty_by_id(usb_hil_config.serial_id)
        assert tty.startswith("/dev/tty")
        if usb_hil_config.tty:
            assert tty == usb_hil_config.tty

        hub, port = usb_utils.find_usb_port_by_tty(tty)
        assert usb_utils.find_tty_by_usb_port(hub, port) == tty
        assert usb_utils.find_usb_port_by_devfs_path(tty) == (hub, port)
