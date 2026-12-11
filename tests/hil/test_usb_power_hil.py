# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for :mod:`faultsmith.drivers.power.usb_power`."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.drivers.power import USBPower
from tests.hil.conftest import USBHILConfig

#: Maximum seconds to wait for Linux USB enumeration state changes after toggling power.
_ENUMERATION_TIMEOUT_S: float = 10.0

#: Poll interval in seconds while waiting for USB enumeration state changes.
_POLL_INTERVAL_S: float = 0.1


def _wait_for_connection(port: USBPort, *, expected: bool) -> bool:
    """Poll ``port.is_connected`` until it matches ``expected`` or times out.

    Args:
        port: Physical USB port to monitor.
        expected: Desired ``is_connected`` state.

    Returns:
        ``True`` if ``port.is_connected`` reached ``expected`` within the
        timeout, ``False`` otherwise.
    """
    deadline = time.monotonic() + _ENUMERATION_TIMEOUT_S
    while time.monotonic() < deadline:
        if port.is_connected is expected:
            return True
        time.sleep(_POLL_INTERVAL_S)
    return port.is_connected is expected


@pytest.fixture
def usb_power_target(
    usb_hil_config: USBHILConfig,
) -> Iterator[tuple[USBPort, USBPower]]:
    """Yield ``(USBPort, USBPower)`` for the opt-in HIL target, restoring power.

    Skips unless ``[usb].power_switching = true`` (or
    ``FAULTSMITH_HIL_USB_POWER_SWITCHING=1``) is explicitly enabled.

    Args:
        usb_hil_config: Configured physical USB device parameters.

    Yields:
        tuple[USBPort, USBPower]: The resolved port and power controller.
    """
    if not usb_hil_config.power_switching:
        pytest.skip(
            "USB power switching HIL tests disabled. Set "
            "FAULTSMITH_HIL_USB_POWER_SWITCHING=1 or [usb].power_switching = true "
            "in .hil.toml."
        )

    port = USBPort.find(serial=usb_hil_config.serial_id)
    power = USBPower(port)
    try:
        yield port, power
    finally:
        if power.is_powered is not True:
            power.power_on()
            _wait_for_connection(port, expected=True)


class TestUSBPowerHIL:
    """HIL tests verifying ``uhubctl`` power switching on a physical USB hub."""

    def test_port_reports_power_switching_available(
        self, usb_power_target: tuple[USBPort, USBPower]
    ) -> None:
        """Verify ``is_available`` succeeds on the HIL port.

        Args:
            usb_power_target: Resolved physical port and power controller.
        """
        _port, power = usb_power_target
        assert power.is_available() is True
        assert power.is_powered is True

    def test_power_off_and_on_toggles_usb_device(
        self, usb_power_target: tuple[USBPort, USBPower]
    ) -> None:
        """Verify ``power_off`` disconnects the device and ``power_on`` restores it.

        Args:
            usb_power_target: Resolved physical port and power controller.
        """
        port, power = usb_power_target
        power.power_off()
        assert power.is_powered is False
        assert _wait_for_connection(port, expected=False), (
            f"USB device on port {port.name} stayed connected after power_off()."
        )

        power.power_on()
        assert power.is_powered is True
        assert _wait_for_connection(port, expected=True), (
            f"USB device on port {port.name} did not re-enumerate after power_on()."
        )

    def test_power_cycle_reenumerates_device(
        self, usb_power_target: tuple[USBPort, USBPower]
    ) -> None:
        """Verify ``power_cycle`` leaves the port powered and device enumerated.

        Args:
            usb_power_target: Resolved physical port and power controller.
        """
        port, power = usb_power_target
        power.power_cycle(delay=1.0)
        assert power.is_powered is True
        assert _wait_for_connection(port, expected=True), (
            f"USB device on port {port.name} did not re-enumerate after power_cycle()."
        )
