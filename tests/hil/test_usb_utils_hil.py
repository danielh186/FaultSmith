# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for :mod:`faultsmith.drivers.misc.usb_utils`."""

from pathlib import Path

import pytest

from faultsmith.drivers.misc.usb_utils import (
    USBDeviceAmbiguousError,
    USBPort,
    resolve_tty_path,
)
from tests.hil.conftest import USBHILConfig


def _raw_usb_node(port: USBPort) -> str:
    """Return the ``/dev/bus/usb/BBB/DDD`` node of the device on ``port``.

    Args:
        port: Port with a connected device.

    Returns:
        The raw USB device node path.
    """
    info = port.info()
    return f"/dev/bus/usb/{info.bus_num:03d}/{info.dev_num:03d}"


class TestAllConnectedDevices:
    """Check every USB device on this machine for consistency (no config needed)."""

    def test_find_all_lists_connected_ports(self) -> None:
        """Verify ``find_all`` lists connected ports with matching bus numbers."""
        ports = USBPort.find_all()
        assert ports, "No USB devices found."
        for port in ports:
            assert port.is_connected
            assert port.info().bus_num == int(port.name.split("-", 1)[0])

    def test_raw_usb_node_maps_back_to_port(self) -> None:
        """Verify ``/dev/bus/usb/BBB/DDD`` of every device maps back to its port."""
        for port in USBPort.find_all():
            assert USBPort.from_devnode(_raw_usb_node(port)) == port

    def test_every_tty_maps_back_to_its_port(self) -> None:
        """Verify each TTY is reported only by the port that owns it.

        A hub port reporting a downstream device's TTY would map back to the
        downstream port instead and fail here.
        """
        for port in USBPort.find_all():
            for tty in port.ttys():
                assert USBPort.from_devnode(tty) == port, f"{tty} via {port.name}"


class TestConfiguredDevice:
    """Check the USB device configured in ``.hil.toml`` or ``FAULTSMITH_HIL_*``."""

    def test_find_by_serial(self, usb_hil_config: USBHILConfig) -> None:
        """Verify ``find(serial=...)`` locates the device at the expected port.

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        port = USBPort.find(serial=usb_hil_config.serial_id)
        if usb_hil_config.expected_hub:
            assert port.hub == usb_hil_config.expected_hub
        if usb_hil_config.expected_port:
            assert port.port == usb_hil_config.expected_port
        hub_port = USBPort.from_hub_port(port.hub, port.port)
        assert hub_port == port

    def test_info_matches_config(self, usb_hil_config: USBHILConfig) -> None:
        """Verify descriptors and case-insensitive VID/PID search.

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        port = USBPort.find(serial=usb_hil_config.serial_id)
        info = port.info()
        assert info.serial == usb_hil_config.serial_id
        assert info.interfaces
        if usb_hil_config.vid:
            assert info.vendor_id == usb_hil_config.vid.lower()
        if usb_hil_config.pid:
            assert info.product_id == usb_hil_config.pid.lower()
        if usb_hil_config.vid and usb_hil_config.pid:
            found = USBPort.find(
                vendor_id=f"0x{usb_hil_config.vid.upper()}",
                product_id=usb_hil_config.pid.upper(),
                serial=usb_hil_config.serial_id,
            )
            assert found == port

    def test_tty_roundtrip(self, usb_hil_config: USBHILConfig) -> None:
        """Verify serial ID -> TTY -> port and port -> TTY agree.

        Handles both single-port devices (unique serial ID lookup) and
        multi-port adapters (where bare serial ID lookup is ambiguous).

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        port = USBPort.find(serial=usb_hil_config.serial_id)
        ttys = port.ttys()
        assert ttys, f"USB device on port {port.name} has no TTY."

        if len(ttys) == 1:
            tty = resolve_tty_path(usb_hil_config.serial_id)
            assert port.tty() == tty
            if usb_hil_config.tty:
                assert tty == resolve_tty_path(usb_hil_config.tty)
        else:
            with pytest.raises(USBDeviceAmbiguousError):
                resolve_tty_path(usb_hil_config.serial_id)
            if usb_hil_config.tty:
                assert resolve_tty_path(usb_hil_config.tty) in ttys

        for tty in ttys:
            assert USBPort.from_devnode(tty) == port
            assert resolve_tty_path(Path(tty).name) == tty

    def test_parent_hub_does_not_report_device_tty(
        self, usb_hil_config: USBHILConfig
    ) -> None:
        """Verify the upstream hub does not report the device's TTYs (regression).

        Args:
            usb_hil_config: Configured physical USB device parameters.
        """
        port = USBPort.find(serial=usb_hil_config.serial_id)
        if "-" not in port.hub:
            pytest.skip(f"{port.name} is a root port; plug the device into a hub.")
        hub = USBPort(port.hub)
        assert hub.is_connected
        assert port.ttys()
        assert not set(hub.ttys()) & set(port.ttys())
