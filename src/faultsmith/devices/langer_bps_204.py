# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Langer BPS 204 high-voltage pulse source device.

The Langer BPS 204 is designed for high-resolution Electromagnetic Fault Injection
(EMFI) using ICI-DP micro-probes. Its primary advantage is the ability to trigger
precise double-pulse sequences for complex fault scenarios.

Key Capabilities
----------------
* **Double Pulse Injection**: Generates two consecutive pulses with extremely low
  temporal offset (min. 25 ns).
* **Polarity Control**: Can generate both positive and negative pulses.
* **High Resolution:** ICI-DP HH150-15 probe offers a very small 150 um probe tip for
  precise localized fault injection.
* **External Sync:** Dedicated trigger inputs on both the BPS 204 and the
  probe allow cycle-accurate synchronization.

Performance Stats
-----------------
* **Voltage:** 50 - 1000 V.
* **Probes:** ICI-DP HH150/250/500/1000 (150 um to 1000 um probe tips).
* **Probe Pulse Length:** Constant, precise 10 ns.
* **Minimum Trigger-Pulse Delay:** 35 ns (direct at probe) or 105 ns (BPS204 pulsegen).
* **Maximum Trigger-Pulse Delay:** 450 ns (BPS204 pulsegen).
* **Minimum Pulse Offset (Double-pulse):** 25 ns.
* **Maximum Pulse Offset (Double-pulse):** 336 ns.
"""

__doc_title__ = "Langer BPS 204"

import ctypes
import logging
import os
import time
from dataclasses import dataclass
from typing import override

from faultsmith.drivers.signal_generation import trigger_modes

from ..drivers.fault_injectors.emfi import EMFI_Injector
from ..drivers.misc import usb_utils
from ..drivers.signal_generation.pulse_generator import (
    MultiplePulsesMixin,
    PulseGenerator,
    PulseGeneratorCapabilities,
    TriggerDelayMixin,
    TriggerModeMixin,
)
from .abstract.device_base import Device, requires_connection


class LangerBPS204(Device, EMFI_Injector):
    """Device controller for the Langer BPS 204 high-voltage pulse source."""

    #: The ctypes shared library interface for ``bps204.so``.
    bps204_lib: ctypes.CDLL

    #: The pulse generator interface for this device.
    pulsegen: "BPS204_PulseGenerator"

    def __init__(self) -> None:
        """Initialize class instance and load ``bps204.so`` shared library.

        The ``bps204.so`` library supplied with your device by Langer has to be manually
        copied to ``/usr/lib/``, ``/usr/local/lib/`` or ``~/.local/lib``.

        The following **udev rules** are required for non-root users:

        .. code-block:: properties
            :caption: ``/etc/udev/rules.d/99-langer-bps204.rules``

            # Allow non-root users to read and write to the BPS204 USB device hardware
            SUBSYSTEMS=="usb", ATTRS{manufacturer}=="Langer EMV-Tech.", ATTRS{product}=="BPS204", MODE="0666"

            # Give world-write access to the unbind file for Langer BPS204 (change file permissions when device is plugged in)
            ACTION=="add", SUBSYSTEM=="usb", ATTRS{manufacturer}=="Langer EMV-Tech.", ATTRS{product}=="BPS204", RUN+="/bin/sh -c 'chmod 666 /sys%p/%k:1.*/driver/unbind'"

        .. code-block:: bash
            :caption: Don't forget to reload udev rules with:

            sudo udevadm control --reload-rules
            sudo udevadm trigger
        """  # noqa: W505 (doc-line-too-long)
        Device.__init__(self)
        EMFI_Injector.__init__(self)
        self._bps_serial = None

        current_dir = os.path.dirname(os.path.abspath(__file__))
        if os.path.exists("/usr/lib/bps204.so"):
            self.bps204_lib = ctypes.cdll.LoadLibrary("/usr/lib/bps204.so")
        elif os.path.exists("/usr/local/lib/bps204.so"):
            self.bps204_lib = ctypes.cdll.LoadLibrary("/usr/local/lib/bps204.so")
        elif os.path.exists(
            os.path.join(os.path.expanduser("~"), ".local/lib/bps204.so")
        ):
            self.bps204_lib = ctypes.cdll.LoadLibrary(
                os.path.join(os.path.expanduser("~"), ".local/lib/bps204.so")
            )
        elif os.path.exists(os.path.join(current_dir, "bps204.so")):
            self.bps204_lib = ctypes.cdll.LoadLibrary(
                os.path.join(current_dir, "bps204.so")
            )
        else:
            raise FileNotFoundError(
                "Can't find bps204.so library file."
                "Please copy it from the USB drive to `/usr/lib/`, `/usr/local/lib/` or `~/.local/lib`"
            )

    def __del__(self) -> None:
        """Disconnect from the BPS204 and close all active connections.

        Closes all active connections and stops all background threads created
        by the .so library.
        """
        error_code = self.bps204_lib.bps_destroy()
        if error_code != 0:
            raise RuntimeError(f"Non-zero return code from bps_destroy: {error_code}")

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    def connect(self, serial: int | None = None) -> None:
        """Connect to BPS 204, retrieve metadata and issue hardware :meth:`reset`.

        Args:
            serial: Serial number of the device to connect to. Defaults to None.
                If None, the first connected device will be used.

        Raises:
            RuntimeError: If connection fails or status flag is invalid.
        """
        self._unbind_sio_driver()

        if serial is None:
            bps_serial = ctypes.c_uint32()
            # Get the serial number of first connected BPS204
            error_code = self.bps204_lib.bps_connect_single(ctypes.byref(bps_serial))
            if error_code != 0 or bps_serial.value == 0:
                raise RuntimeError(
                    f"Failed to find and init a BPS204 (error code {error_code})"
                    "Check if the device is connected and udev rules are set up"
                )
        else:
            bps_serial = ctypes.c_uint32(serial)
            error_code = self.bps204_lib.bps_init()
            if error_code != 0:
                raise RuntimeError(
                    f"Failed to initialize BPS204 with serial number {serial} (error code {error_code})"
                )

        self._id = bps_serial.value

        # Open the connection to the BPS204
        error_code = self.bps204_lib.bps_open(bps_serial)
        if error_code != 0:
            raise RuntimeError(
                f"Failed to open BPS204 with serial number {serial} (error code: {error_code})"
            )

        self._bps_serial = bps_serial.value
        self.pulsegen = BPS204_PulseGenerator(self)

        logging.debug(f"Connected to BPS204 with serial number: {self._bps_serial}")
        logging.debug(
            f"Probe ID: {self._get_probe_device_id()}, Serial: {self._get_probe_serial()}, Firmware: {self._get_probe_firmware_id()}"
        )

        # Reset device to default settings
        self.reset()

    @requires_connection
    def disconnect(self) -> None:
        """Disarm and disconnect from BPS204."""
        self.disarm()
        error_code = self.bps204_lib.bps_close(self._bps_serial)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_close: {error_code}")

    @property
    def is_connected(self) -> bool:
        """Check if the BPS204 is currently connected.

        Returns:
            True if the device is connected, False otherwise.
        """
        if self._bps_serial is None:
            return False

        lost_connection = ctypes.c_uint8()
        error_code = self.bps204_lib.bps_lost_connection(
            self._bps_serial, ctypes.byref(lost_connection)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_lost_connection: {error_code}")

        return lost_connection.value == 0

    @requires_connection
    def reset(self) -> None:
        """Reset BPS 204 device and restore default configuration."""
        error_code = self.bps204_lib.bps_set_reset(self._bps_serial)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_reset: {error_code}")

        self.pulsegen.trigger_mode = trigger_modes.EdgeTrigger(slope="rising")

    # ---------------------------------------------------------------------------- #
    #                          EMFI_Injector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def arm(self) -> None:
        """Start the high voltage generation and wait for it to become stable.

        Remarks:
            * Depending on the trigger mode, BPS204 will either immediately start
              generating pulses or wait for the external trigger.
            * If no probe or high voltage cable is connected, BPS204 will not arm.
        """
        # Arm the BPS204 to generate the pulse at trigger event
        error_code = self.bps204_lib.bps_control(self._bps_serial, 1)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_control: {error_code}")

        self._wait_hv_stability()

    @requires_connection
    def disarm(self) -> None:
        """Stop the high voltage generation."""
        error_code = self.bps204_lib.bps_control(self._bps_serial, 0)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_control: {error_code}")

        time.sleep(0.5)  # Short delay required for disarm

    @property
    @requires_connection
    def is_armed(self) -> bool:
        """Check if the BPS204 is armed.

        Returns:
            True if high voltage is being generated, False otherwise.
        """
        return self._get_hv_state() == 1

    @property
    @override
    @requires_connection
    def voltage_range(self) -> tuple[float, float]:
        """Get the supported voltage range of the device.

        Returns:
            A tuple of (min_voltage, max_voltage) in Volts.
        """
        min_voltage = ctypes.c_float()
        max_voltage = ctypes.c_float()

        error_code = self.bps204_lib.bps_get_pulse_level_minimum(
            self._bps_serial, ctypes.byref(min_voltage)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_level_minimum: {error_code}"
            )
        error_code = self.bps204_lib.bps_get_pulse_level_maximum(
            self._bps_serial, ctypes.byref(max_voltage)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_level_maximum: {error_code}"
            )

        return min_voltage.value, max_voltage.value

    @property
    @requires_connection
    def voltage(self) -> float:
        """Get or set the voltage setpoint for EMFI output.

        Remarks:
            When the device is armed the device waits for high voltage stability
            after setting the voltage.

        Returns:
            The current voltage setpoint in Volts.
        """
        level = ctypes.c_float()
        error_code = self.bps204_lib.bps_get_pulse_level(
            self._bps_serial, ctypes.byref(level)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_level: {error_code}")
        return level.value

    @voltage.setter
    @requires_connection
    def voltage(self, value: float) -> None:
        error_code = self.bps204_lib.bps_set_pulse_level(
            self._bps_serial, ctypes.c_float(value)
        )
        if error_code == 35:
            raise ValueError(
                f"Voltage `{value}` is outside valid range: {self.voltage_range}"
            )
        elif error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_level: {error_code}")

        if self.is_armed:
            self._wait_hv_stability()

    @property
    @requires_connection
    @override
    def pulse_polarity(self) -> int:
        """Get or set the pulse polarity of the output.

        Returns:
            The pulse polarity setting: 0 for positive, 1 for negative.
        """
        polarity = ctypes.c_uint8()
        error_code = self.bps204_lib.bps_get_pulse_polarity(
            self._bps_serial, ctypes.byref(polarity)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_polarity: {error_code}")
        return polarity.value

    @pulse_polarity.setter
    @requires_connection
    def pulse_polarity(self, value: int) -> None:
        error_code = self.bps204_lib.bps_set_pulse_polarity(
            self._bps_serial, ctypes.c_uint8(value)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_polarity: {error_code}")

    # ---------------------------------------------------------------------------- #
    #                            Device-specific methods                           #
    # ---------------------------------------------------------------------------- #
    def _unbind_sio_driver(self) -> None:
        """Unbind the ft232_sio driver from all BPS204 USB devices.

        Unbinds the default ft232_sio driver from all USB devices with manufacturer
        "Langer EMV-Tech." and product "BPS204".
        This is required for the bps204.so library to connect with the libftd2xx driver.
        """
        query = usb_utils.USBDeviceInfo(
            manufacturer="Langer EMV-Tech.", product="BPS204"
        )
        hub_port = usb_utils.find_usb_port_by_device_info(query)
        if hub_port is None:
            raise ValueError("BPS204 USB Device not found")
        else:
            hub_path, port_num = hub_port

        sysfs_dir = usb_utils.get_sysfs_path_by_usb_port(hub_path, port_num)
        hub_port_str = os.path.basename(
            sysfs_dir
        )  # = string representation of hub_port

        # 3. Look for interfaces (e.g., '3-1:1.0', '3-1:1.1')
        # Interfaces always contain a colon and start with the device name
        for item in os.listdir(sysfs_dir):
            if ":" in item and item.startswith(hub_port_str):
                interface_id = item
                driver_unbind_path = os.path.join(
                    sysfs_dir, interface_id, "driver", "unbind"
                )
                if os.path.exists(driver_unbind_path):
                    try:
                        with open(driver_unbind_path, "w") as f:
                            f.write(item)
                        print(f"Successfully unbound driver from {item}")
                    except PermissionError:
                        print(f"Error: No permission to write to {driver_unbind_path}")
                        print("Check your udev rules and replug the device.")
                    except OSError as e:
                        print(f"Failed to unbind {item}: {e}")

    @requires_connection
    def _get_device_id(self) -> int:
        """Get the device ID of the BPS204.

        Returns:
            Device ID of BPS204.
        """
        device_id = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_device_id(
            self._bps_serial, ctypes.byref(device_id)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_device_id: {error_code}")
        return device_id.value

    @requires_connection
    def _get_firmware_id(self) -> int:
        """Get the firmware ID of the BPS204.

        Returns:
            Firmware ID of BPS204.
        """
        firmware_id = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_firmware_id(
            self._bps_serial, ctypes.byref(firmware_id)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_firmware_id: {error_code}")
        return firmware_id.value

    @requires_connection
    def _get_hardware_id(self) -> int:
        """Get the hardware ID of the BPS204.

        Returns:
            Hardware ID of BPS204.
        """
        hardware_id = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_hardware_id(
            self._bps_serial, ctypes.byref(hardware_id)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_hardware_id: {error_code}")
        return hardware_id.value

    @requires_connection
    def _get_state(self) -> int:
        """Get the state of the BPS204.

        Returns:
            State of BPS204:
                0 : BPS204 is idling
                1 : BPS204 is busy
                2 : BPS204 is pulsing continuously
                3 : BPS204 is ready and waiting for sync trigger
                4 : BPS204 is ready and waiting for probe trigger
        """
        state = ctypes.c_uint8()
        error_code = self.bps204_lib.bps_get_state(
            self._bps_serial, ctypes.byref(state)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_state: {error_code}")
        return state.value

    @requires_connection
    def _get_hv_state(self) -> int:
        """Get the high voltage state.

        Returns:
            High voltage state:
                0 = high voltage value and stability is not guaranteed
                1 = voltage is set and stable
        """
        hv_state = ctypes.c_uint8()
        error_code = self.bps204_lib.bps_get_hv_state(
            self._bps_serial, ctypes.byref(hv_state)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_hv_state: {error_code}")
        return hv_state.value

    @requires_connection
    def _wait_hv_stability(self, timeout: float = 5.0) -> None:
        """Wait for high voltage stability.

        Args:
            timeout: Maximum time to wait in seconds. Defaults to 5.0.

        Raises:
            TimeoutError: If the high voltage does not become stable.
        """
        deadline = time.perf_counter() + timeout
        while self._get_hv_state() == 0:
            if time.perf_counter() > deadline:
                raise TimeoutError("High voltage did not become stable within timeout!")
            time.sleep(0.1)

    @requires_connection
    def _get_probe_state(self) -> int:
        """Get the state of the probe connected to the BPS204.

        THIS FUNCTION SEEMS TO BE BROKEN. ALWAYS RETURNS 0. EVEN THOUGH THE PROBE IS
        CLEARLY CONNECTED AND ITS SERIAL NUMBER IS DETECTED.

        Returns:
            State of the probe:
                0 : probe is not connected
                1 : probe is connected but no communication can be established
                2 : no high voltage cable is connected to the probe
                3 : probe ready to pulse
        """
        probe_state = ctypes.c_uint8()
        error_code = self.bps204_lib.bps_get_probe_state(
            self._bps_serial, ctypes.byref(probe_state)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_probe_state: {error_code}")
        return probe_state.value

    @requires_connection
    def _get_probe_device_id(self) -> int:
        """Get the device ID of the connected BPS204 probe.

        Returns:
            Device ID of the connected probe.
        """
        probe_id = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_probe_device_id(
            self._bps_serial, ctypes.byref(probe_id)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_probe_device_id: {error_code}")
        return probe_id.value

    @requires_connection
    def _get_probe_firmware_id(self) -> int:
        """Get the firmware ID installed on the connected BPS204 probe.

        Returns:
            Firmware ID of the connected probe.
        """
        probe_firmware_id = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_probe_firmware_id(
            self._bps_serial, ctypes.byref(probe_firmware_id)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_probe_firmware_id: {error_code}")
        return probe_firmware_id.value

    @requires_connection
    def _get_probe_serial(self) -> int:
        """Get the serial number from a connected probe.

        Returns:
            Serial number of the connected probe.
        """
        probe_serial = ctypes.c_uint32()
        error_code = self.bps204_lib.bps_get_probe_serial(
            self._bps_serial, ctypes.byref(probe_serial)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_probe_serial: {error_code}")
        return probe_serial.value

    # ---------------------------------------------------------------------------- #
    #                          Pulse generation functions                          #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def _get_trigger_delay(self, trigger_channel: int) -> int:
        """Get a trigger delay that the BPS204 is set to.

        Args:
            trigger_channel: Definition of trigger_channel parameter:
                0 : Main trigger delay
                1 : Delta delay between first and second pulse

        Returns:
            Delay in steps of approx 0.7 nanoseconds.
        """
        trigger_delay = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_trigger_delay(
            self._bps_serial,
            ctypes.c_uint8(trigger_channel),
            ctypes.byref(trigger_delay),
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_trigger_delay: {error_code}")
        return trigger_delay.value

    @requires_connection
    def _set_trigger_delay(self, trigger_channel: int, trigger_delay: int) -> None:
        """Set a trigger delay of BPS204.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_channel: Definition of trigger_channel parameter:
                0 : Main trigger delay
                1 : Delta delay between first and second pulse
            trigger_delay: Delay in steps of approx 0.7 nanoseconds.
        """
        error_code = self.bps204_lib.bps_set_trigger_delay(
            self._bps_serial,
            ctypes.c_uint8(trigger_channel),
            ctypes.c_uint16(trigger_delay),
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_trigger_delay: {error_code}")

    @requires_connection
    def _get_delta_trigger_delay(self) -> int:
        """Get the delta trigger delay that the BPS204 is set to.

        Returns:
            Delay in steps of approx 0.7 nanoseconds.
        """
        return self._get_trigger_delay(1)

    @requires_connection
    def _get_main_trigger_delay(self) -> int:
        """Get the main trigger delay that the BPS204 is set to.

        Returns:
            Delay in steps of approx 0.7 nanoseconds.
        """
        return self._get_trigger_delay(0)

    @requires_connection
    def _set_delta_trigger_delay(self, trigger_delay: int) -> None:
        """Set a delta trigger delay of BPS204.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_delay: Delay in steps of approx 0.7 nanoseconds.
        """
        self._set_trigger_delay(1, trigger_delay)

    @requires_connection
    def _set_main_trigger_delay(self, trigger_delay: int) -> None:
        """Set a main trigger delay of BPS204.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_delay: Delay in steps of approx 0.7 nanoseconds.
        """
        self._set_trigger_delay(0, trigger_delay)

    @requires_connection
    def _get_main_trigger_delay_maximum(self) -> int:
        """Get the biggest main trigger delay that the BPS204 can provide.

        Returns:
            Highest possible main trigger delay in steps of approx 0.7 nanoseconds.
        """
        trigger_delay_maximum = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_main_trigger_delay_maximum(
            self._bps_serial, ctypes.byref(trigger_delay_maximum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_main_trigger_delay_maximum: {error_code}"
            )
        return trigger_delay_maximum.value

    @requires_connection
    def _get_main_trigger_delay_minimum(self) -> int:
        """Get the smallest main trigger delay that the BPS204 can provide.

        Returns:
            Lowest possible main trigger delay in steps of approx 0.7 nanoseconds.
        """
        trigger_delay_minimum = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_main_trigger_delay_minimum(
            self._bps_serial, ctypes.byref(trigger_delay_minimum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_main_trigger_delay_minimum: {error_code}"
            )
        return trigger_delay_minimum.value

    @requires_connection
    def _get_delta_trigger_delay_maximum(self) -> int:
        """Get the biggest delta trigger delay that the BPS204 can provide.

        Returns:
            Highest possible delta trigger delay in steps of approx 0.7 nanoseconds.
        """
        trigger_delay_maximum = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_delta_trigger_delay_maximum(
            self._bps_serial, ctypes.byref(trigger_delay_maximum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_delta_trigger_delay_maximum: {error_code}"
            )
        return trigger_delay_maximum.value

    @requires_connection
    def _get_delta_trigger_delay_minimum(self) -> int:
        """Get the smallest delta trigger delay that the BPS204 can provide.

        Returns:
            Lowest possible delta trigger delay in steps of approx 0.7 nanoseconds.
        """
        trigger_delay_minimum = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_delta_trigger_delay_minimum(
            self._bps_serial, ctypes.byref(trigger_delay_minimum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_delta_trigger_delay_minimum: {error_code}"
            )
        return trigger_delay_minimum.value

    @requires_connection
    def _get_pulse_frequency(self) -> float:
        """Get the frequency [Hz] at which the BPS204 will generate pulses.

        Returns:
            Frequency in hertz [Hz].
        """
        frequency = ctypes.c_float()
        error_code = self.bps204_lib.bps_get_pulse_frequency(
            self._bps_serial, ctypes.byref(frequency)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_frequency: {error_code}")
        return frequency.value

    @requires_connection
    def _get_pulse_frequency_maximum(self) -> float:
        """Get the highest frequency [Hz] at which the BPS204 can generate pulses.

        Returns:
            Highest possible frequency in hertz [Hz].
        """
        max_frequency = ctypes.c_float()
        error_code = self.bps204_lib.bps_get_pulse_frequency_maximum(
            self._bps_serial, ctypes.byref(max_frequency)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_frequency_maximum: {error_code}"
            )
        return max_frequency.value

    @requires_connection
    def _get_pulse_frequency_minimum(self) -> float:
        """Get the lowest frequency [Hz] at which the BPS204 can generate pulses.

        Returns:
            Lowest possible frequency in hertz [Hz].
        """
        min_frequency = ctypes.c_float()
        error_code = self.bps204_lib.bps_get_pulse_frequency_minimum(
            self._bps_serial, ctypes.byref(min_frequency)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_frequency_minimum: {error_code}"
            )
        return min_frequency.value

    @requires_connection
    def _set_pulse_frequency(self, frequency: float) -> None:
        """Set the frequency [Hz] at which the BPS204 will generate pulses.

        Remarks:
            Only relevant in free running mode (no external trigger).

        Args:
            frequency: Frequency in hertz [Hz].
        """
        error_code = self.bps204_lib.bps_set_pulse_frequency(
            self._bps_serial, ctypes.c_float(frequency)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_frequency: {error_code}")

    @requires_connection
    def _get_pulse_mode(self) -> int:
        """Get the type of pulse that the BPS204 should generate.

        Returns:
            Type of pulse.
        """
        pulse_mode = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_pulse_mode(
            self._bps_serial, ctypes.byref(pulse_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_mode: {error_code}")
        return pulse_mode.value

    @requires_connection
    def _set_pulse_mode(self, pulse_mode: int) -> None:
        """Set the type of pulse that the BPS204 should generate.

        Remarks:
            Note that some pulse mode and trigger combinations are not practical i.e.
            single pulse mode and double trigger input.

        Args:
            pulse_mode: Definition of pulse_mode parameter:
                0 : Single pulse
                1 : Double pulse
        """
        error_code = self.bps204_lib.bps_set_pulse_mode(
            self._bps_serial, ctypes.c_uint8(pulse_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_mode: {error_code}")

    @requires_connection
    def _get_trigger_mode(self) -> int:
        """Get the trigger mode that the BPS204 is currently set to.

        Returns:
            Trigger mode parameter (see _set_trigger_mode for definition):
                0 : Free running mode / ext. trigger off
                1 : BPS single trigger
                2 : BPS double trigger
                3 : Probe trigger single cable
                4 : Probe trigger dual cable
        """
        trigger_mode = ctypes.c_uint16()
        error_code = self.bps204_lib.bps_get_trigger_mode(
            self._bps_serial, ctypes.byref(trigger_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_trigger_mode: {error_code}")
        return trigger_mode.value

    @requires_connection
    def _set_trigger_mode(self, trigger_mode: int) -> None:
        """Set the type of trigger mode of the BPS204.

        BPS204 is able to generate pulses periodically without an external trigger
        while in "free running mode". Otherwise, a pulse is only generated after
        an external trigger event.

        Args:
            trigger_mode: Definition of trigger_mode parameter:
                0 : Free running mode / ext. trigger off
                1 : BPS single trigger:
                    A single trigger pulse on the BPS SYNC line can trigger one or two
                    EM pulses. The offset from the trigger rising edge to the first EM
                    pulse is defined by main_trigger_delay. The offset between the two
                    EM pulses is defined by delta_trigger_delay.
                2 : BPS double trigger:
                    The BPS204 will not auto-generate double pulses. Instead for double
                    pulse mode, two rising edges on the BPS SYNC line are expected.
                    The two EM pulses are then offset by main_trigger_delay to the
                    respective rising edges on the SYNC line.
                    The delta_trigger_delay setting is ignored.
                3 : Probe trigger single cable:
                    EM pulses are triggered directly from the ICI-DP probe.
                    Similar to (2) but without the adjustable main_trigger_delay.
                    EM pulses are emitted at a fixed delay of 105 ns after the trigger
                    rising edge. In double pulse mode, both trigger pulses are expected
                    on the SYNC 1 line of the ICI-DP probe.
                4 : Probe trigger dual cable:
                    Like probe trigger single cable, but the in double pulse mode,
                    the trigger for the first pulse is expected on the SYNC 1 line
                    and the trigger for the second pulse is expected on the SYNC 2
                    line of the ICI-DP probe.
        """
        error_code = self.bps204_lib.bps_set_trigger_mode(
            self._bps_serial, ctypes.c_uint8(trigger_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_trigger_mode: {error_code}")

        # Rearming is required when switching from BPS SYNC trigger modes to CONTINUOUS
        if self.is_armed:
            self.disarm()  # if not disarmed, yellow "sync" status LED will not turn off
            time.sleep(0.1)
            self.arm()


class BPS204_PulseGenerator(
    MultiplePulsesMixin, TriggerDelayMixin, TriggerModeMixin, PulseGenerator
):
    """Control BPS204 Pulse Generator via standardized PulseGenerator interface."""

    # Attributes:
    #     bps204: The LangerBPS204 device controller instance.
    #     delta_trigger_delay_minimum: Minimum delay between pulses.
    #     delta_trigger_delay_maximum: Maximum delay between pulses.

    def __init__(self, bps204: LangerBPS204) -> None:
        """Initialize the BPS204 Pulse Generator.

        Args:
            bps204: The LangerBPS204 device controller instance.
        """
        PulseGenerator.__init__(self)
        self._bps204 = bps204

        # Query and cache hardware limits during initialization when the connection is guaranteed
        # to be open. This prevents triggering live C-library/USB roundtrips every time the
        # _capabilities property is accessed.
        self._delta_trigger_delay_minimum = (
            self._bps204._get_delta_trigger_delay_minimum()
        )
        self._delta_trigger_delay_maximum = (
            self._bps204._get_delta_trigger_delay_maximum()
        )
        self._pulse_frequency_minimum = self._bps204._get_pulse_frequency_minimum()
        self._pulse_frequency_maximum = self._bps204._get_pulse_frequency_maximum()

    @property
    def _capabilities(self) -> PulseGeneratorCapabilities:
        """Get the capabilities of the BPS204 Pulse Generator (read-only).

        :meta public:

        Returns:
            The capabilities object detailing limits and modes.
        """
        return PulseGeneratorCapabilities(
            min_pulse_width=10.0,  # valid for ICI-DP HH150/250/500/1000
            max_pulse_width=10.0,  # valid for ICI-DP HH150/250/500/1000
            pulse_width_resolution=0.0,
            supports_individual_pulse_widths=False,
            max_num_pulses=2,
            min_pulse_distance=self._delta_trigger_delay_minimum * 0.7 - 29 * 0.7,
            max_pulse_distance=self._delta_trigger_delay_maximum * 0.7 - 29 * 0.7,
            supports_individual_pulse_distances=False,
            min_trigger_delay=105.0,
            max_trigger_delay=448.0,
            trigger_delay_resolution=0.7,  # approximately 0.7 nanoseconds per step
            supported_trigger_modes=[
                trigger_modes.Continuous(
                    frequency=lambda f: self._pulse_frequency_minimum
                    <= f
                    <= self._pulse_frequency_maximum
                ),
                trigger_modes.EdgeTrigger(slope="rising"),
                BPSDoubleTrigger,
                BPSProbeTriggerSingle,
                BPSProbeTriggerDual,
            ],
        )

    def arm(self) -> None:
        """Arm the BPS204 high voltage and pulse generation.

        Simply calls ``LangerBPS204.arm()``.
        """
        self._bps204.arm()

    def disarm(self) -> None:
        """Disarm the BPS204 high voltage and pulse generation.

        Simply calls ``LangerBPS204.disarm()``.
        """
        self._bps204.disarm()

    @property
    def is_armed(self) -> bool:
        """Check if the BPS204 pulse generation is armed.

        Simply returns ``LangerBPS204.is_armed``.

        Returns:
            True if armed, False otherwise.
        """
        return self._bps204.is_armed

    @property
    def pulse_width(self) -> float:
        """Get the width of the generated pulse.

        Returns:
            The pulse width in nanoseconds.
        """
        return 10.0  # From probe datasheet (valid for ICI-DP HH150/250/500/1000)

    # ---------------------------------------------------------------------------- #
    #                                Trigger delay                                 #
    # ---------------------------------------------------------------------------- #
    def _get_trigger_delay(self) -> float:
        """Get the current trigger delay.

        Returns:
            The trigger delay in nanoseconds.
        """
        return self._bps204._get_main_trigger_delay() * 0.7

    def _set_trigger_delay(self, value: float) -> None:
        """Set the trigger delay.

        Args:
            value: The trigger delay in nanoseconds.
        """
        closest_steps = int(round((value - 105.0) / 0.7))
        logging.debug(
            f"Rounding trigger delay of {value} ns to {closest_steps} steps (approx: {closest_steps * 0.7 + 105} ns)"
            " Actual delay should be measured!"
        )
        self._bps204._set_main_trigger_delay(closest_steps)

    # ---------------------------------------------------------------------------- #
    #                                Trigger mode                                  #
    # ---------------------------------------------------------------------------- #
    # BPS204 is able to generate pulses periodically without an external trigger
    # while in "free running mode". Otherwise, a pulse is only generated after
    # an external trigger event.

    @PulseGenerator.trigger_mode.getter
    def trigger_mode(self) -> trigger_modes.TriggerMode:
        """Trigger mode for the BPS 204.

        The following trigger modes are supported:

            * :class:`~.Continuous`: Free-running mode (requires
              ``frequency`` property).
            * :class:`~.EdgeTrigger`: (only ``slope="rising"``). BPS SYNC input.

              A single rising edge on the BPS SYNC line can trigger one or two
              EM pulses. The offset from the rising edge to the first EM pulse
              is defined by :meth:`~.trigger_delay`. The offset between the two
              EM pulses is defined by :meth:`~.pulse_distance`.
            * :class:`~.BPSDoubleTrigger`: Only required for double pulse glitching.

              The BPS204 will not auto-generate double pulses. Instead for double
              pulse mode, two rising edges on the BPS SYNC line are expected.
              The two EM pulses are then offset by :meth:`~.trigger_delay` to the
              respective rising edges on the SYNC line.
              The ``pulse_distance`` parameter is ignored in this mode.
            * :class:`~.ProbeTriggerSingle`: Probe trigger input (single cable).

              EM pulses are triggered directly from the ICI-DP probe.
              The BPS 204 pulse generator is not used. Therefore, ``pulse_width``,
              ``pulse_distance``, ``trigger_delay``, and ``frequency`` are ignored.
              EM pulses are emitted at a fixed delay of 105 ns after the trigger
              rising edge on the SYNC 1 line of the ICI-DP probe.
            * :class:`~.ProbeTriggerDual`: Probe trigger input (dual cable).

              Similar to probe trigger single cable, but the in double pulse mode,
              the trigger for the first pulse is expected on the SYNC 1 line
              and the trigger for the second pulse is expected on the SYNC 2 line.

        Returns:
            The current trigger mode of the BPS 204.
        """
        return super().trigger_mode

    def _get_trigger_mode(self) -> trigger_modes.TriggerMode:
        """Get the current trigger mode object.

        Returns:
            The trigger mode object.
        """
        val = self._bps204._get_trigger_mode()
        if val == 0:
            return trigger_modes.Continuous(
                frequency=self._bps204._get_pulse_frequency()
            )
        elif val == 1:
            return trigger_modes.EdgeTrigger(slope="rising")
        elif val == 2:
            return BPSDoubleTrigger()
        elif val == 3:
            return BPSProbeTriggerSingle()
        elif val == 4:
            return BPSProbeTriggerDual()
        else:
            raise RuntimeError(f"BPS204 is in unknown trigger mode {val}")

    def _set_trigger_mode(self, value: trigger_modes.TriggerMode) -> None:
        """Set the trigger mode.

        Args:
            value: The trigger mode object to set.
        """
        trig_type = type(value)

        if trig_type is trigger_modes.Continuous:
            if isinstance(value, trigger_modes.Continuous):
                self._bps204._set_pulse_frequency(value.frequency)
            self._bps204._set_trigger_mode(0)
        elif trig_type is trigger_modes.EdgeTrigger:
            self._bps204._set_trigger_mode(1)
        elif trig_type is BPSDoubleTrigger:
            if self.num_pulses == 1:
                logging.warning(
                    "BPS204 is in single pulse mode, BPS_DOUBLE_TRIGGER mode will be equivalent to normal RisingEdge trigger. "
                    "Set num_pulses to 2 to enable double pulses."
                )
            logging.warning(
                "Setting BPS204 to double trigger mode means that two trigger pulses are required on the BPS204 SYNC line."
                "The `pulsegen.pulse_distance` parameter is ignored in this mode."
            )
            self._bps204._set_trigger_mode(2)
        elif trig_type is BPSProbeTriggerSingle:
            logging.warning(
                "Setting BPS204 to probe trigger single cable mode means that the EM pulses are directly triggered on the probe."
                "The BPS204 pulse generator is not used in this mode."
            )
            self._bps204._set_trigger_mode(3)
        elif trig_type is BPSProbeTriggerDual:
            logging.warning(
                "Setting BPS204 to probe trigger dual cable mode means that the EM pulses are directly triggered on the probe."
                "The BPS204 pulse generator is not used in this mode."
            )
            self._bps204._set_trigger_mode(4)

    # ---------------------------------------------------------------------------- #
    #                                Number of pulses                              #
    # ---------------------------------------------------------------------------- #
    def _get_num_pulses(self) -> int:
        """Get the number of pulses configured.

        Returns:
            The number of pulses (1 or 2).
        """
        if self._bps204._get_pulse_mode() == 1:
            return 2
        elif self._bps204._get_pulse_mode() == 0:
            return 1
        else:
            raise ValueError("Invalid pulse mode")

    def _set_num_pulses(self, value: int) -> None:
        """Set the number of pulses.

        Args:
            value: The number of pulses (1 or 2).
        """
        if value == 1:
            self._bps204._set_pulse_mode(0)
        elif value == 2:
            self._bps204._set_pulse_mode(1)

        self._num_pulses = value

    # ---------------------------------------------------------------------------- #
    #                                Pulse distance                                #
    # ---------------------------------------------------------------------------- #
    def _get_pulse_distance(self) -> float | list[float]:
        """Get the distance between double pulses.

        Returns:
            The pulse distance in nanoseconds.
        """
        steps = self._bps204._get_delta_trigger_delay()
        print("current_steps: ", steps)
        return float(steps * 0.7 - 29 * 0.7)

    def _set_pulse_distance(self, value: float | list[float]) -> None:
        """Set the distance between double pulses.

        Args:
            value: The pulse distance in nanoseconds.
        """
        if isinstance(value, list):
            value = value[0]
        else:
            closest_steps = int(round(value / 0.7 + 29))
            closest_steps = min(closest_steps, self._delta_trigger_delay_maximum)
            closest_steps = max(closest_steps, self._delta_trigger_delay_minimum)
            logging.debug(
                f"Rounding pulse distance of {value} ns to {closest_steps} steps (approx. {closest_steps * 0.7 - 29 * 0.7} ns)."
                " Actual delay should be measured!"
            )
            self._bps204._set_delta_trigger_delay(closest_steps)

    # ---------------------------------------------------------------------------- #
    #                                Pulse frequency                               #
    # ---------------------------------------------------------------------------- #
    def _get_pulse_frequency(self) -> float:
        """Get the frequency of the pulse generation.

        Returns:
            The pulse frequency in hertz.
        """
        return self._bps204._get_pulse_frequency()

    def _set_pulse_frequency(self, value: float) -> None:
        """Set the frequency of the pulse generation.

        Args:
            value: The pulse frequency in hertz.
        """
        self._bps204._set_pulse_frequency(value)


@dataclass()
class BPSDoubleTrigger(trigger_modes.TriggerMode):
    """Two rising edges on the BPS SYNC line are required to trigger two EM pulses."""


@dataclass()
class BPSProbeTriggerSingle(trigger_modes.TriggerMode):
    """Trigger the EM pulses directly on the probe using a single cable."""


@dataclass()
class BPSProbeTriggerDual(trigger_modes.TriggerMode):
    """Trigger the EM pulses directly on the probe using a dual cable setup."""
