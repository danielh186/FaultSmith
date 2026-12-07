# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Langer BPS 202 high-voltage pulse source device.

TODO.

Key Capabilities
----------------
TODO.

Performance Stats
-----------------
TODO.

"""

__doc_title__ = "Langer BPS 202"

import ctypes
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional, override

from faultsmith.drivers.signal_generation import trigger_modes

from ..drivers.fault_injectors.emfi import EMFI_Injector, PulsePolarityMixin
from ..drivers.misc import usb_utils
from ..drivers.signal_generation.pulse_generator import (
    MultiplePulsesMixin,
    PulseGenerator,
    PulseGeneratorCapabilities,
    TriggerDelayMixin,
    TriggerModeMixin,
)
from .abstract.device_base import Device, requires_connection


class LangerBPS202(Device, PulsePolarityMixin, EMFI_Injector):  # noqa: D101 (undocumented-public-class)
    def __init__(self) -> None:
        """Initialize class instance and load ``bps202.so`` shared library.

        The ``bps202.so`` library supplied with your device by Langer has to be manually
        copied to ``/usr/lib/``, ``/usr/local/lib/`` or `~`/.local/lib``.

        The following **udev rules** are requried for non-root users:

        .. code-block:: properties
            :caption: ``/etc/udev/rules.d/99-langer-bps202.rules``

            # Allow non-root users to read and write to the BPS202 USB device hardware
            SUBSYSTEMS=="usb", ATTRS{manufacturer}=="Langer EMV-Tech.", ATTRS{product}=="BPS202", MODE="0666"

            # Give world-write access to the unbind file for Langer BPS202 (change file permissions when device is plugged in)
            ACTION=="add", SUBSYSTEM=="usb", ATTRS{manufacturer}=="Langer EMV-Tech.", ATTRS{product}=="BPS202", RUN+="/bin/sh -c 'chmod 666 /sys%p/%k:1.*/driver/unbind'"

        .. code-block:: bash
            :caption: Don't forget to reload udev rules with:

            sudo udevadm control --reload-rules
            sudo udevadm trigger
        """  # noqa: W505 (doc-line-too-long)
        Device.__init__(self)
        EMFI_Injector.__init__(self)
        self._bps_serial = None

        current_dir = os.path.dirname(os.path.abspath(__file__))
        if os.path.exists("/usr/lib/bps202.so"):
            self.bps202_lib = ctypes.cdll.LoadLibrary("/usr/lib/bps202.so")
        elif os.path.exists("/usr/local/lib/bps202.so"):
            self.bps202_lib = ctypes.cdll.LoadLibrary("/usr/local/lib/bps202.so")
        elif os.path.exists(
            os.path.join(os.path.expanduser("~"), ".local/lib/bps202.so")
        ):
            self.bps202_lib = ctypes.cdll.LoadLibrary(
                os.path.join(os.path.expanduser("~"), ".local/lib/bps202.so")
            )
        elif os.path.exists(os.path.join(current_dir, "bps202.so")):
            self.bps202_lib = ctypes.cdll.LoadLibrary(
                os.path.join(current_dir, "bps202.so")
            )
        else:
            raise FileNotFoundError(
                "Can't find bps202.so library file."
                "Please copy it from the USB drive to `/usr/lib/`, `/usr/local/lib/` or `~/.local/lib`"
            )

    def __del__(self) -> None:
        """Disconnect from the BPS202."""
        if self.is_connected:
            self.disconnect()

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    def connect(self) -> None:
        """Connect to BPS 202, retrieve metadata and issue hardware :meth:`reset`.

        Raises:
            RuntimeError: If connection fails or status flag is invalid.
        """
        self._unbind_sio_driver()
        self._setup_lib_api()

        error_code = self.bps202_lib.bps_init()
        if error_code != 0:
            raise RuntimeError("Failed to initialize BPS202.")

        self._wait_status(0)

        self._id = self._get_device_id()
        self._bps_serial = self._id

        # self.pulsegen = BPS202_PulseGenerator(self) # TODO

        # Reset device to default settings
        self.reset()  # TODO

    @requires_connection
    def disconnect(self) -> None:  # DONE
        """Disarm and disconnect from BPS202."""
        self.disarm()
        error_code = self.bps202_lib.bps_close(self._bps_serial)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_close: {error_code}")

    @property
    def is_connected(self) -> bool:  # DONE
        """True if BPS202 is currently connected."""
        # Check connection by attempting to retrieve the library status
        return self._get_status() >= 0

    @requires_connection
    def reset(self) -> None:
        """Reset BPS 202 device and restore default configuration."""
        # error_code = self.bps202_lib.bps_set_reset(self._bps_serial)
        # if error_code != 0:
        #     raise RuntimeError(f"Error code at bps_set_reset: {error_code}")

        # self.pulsegen.trigger_mode = trigger_modes.EdgeTrigger(slope="rising")

    # ---------------------------------------------------------------------------- #
    #                          EMFI_Injector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def arm(self) -> None:
        """Starts the high voltage generation and waits for it to become stable.

        Remarks:
            * TODO: make sure to set pulse parameters before calling this function
            * Depending on the trigger mode, BPS202 will either immediately start
              generating pulses or wait for the external trigger.
            * If no probe or high voltage cable is connected, BPS202 will not arm.
        """
        # Arm the BPS202 (state 1: start pulsing)
        error_code = self.bps202_lib.bps_control(1)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_control(1): {error_code}")

        # Wait for the BPS status to become active (1, 2, or 3)
        # 1: Busy, 2: Pulsing, 3: Ready/Waiting
        try:
            self._wait_status([1, 2, 3])
        except TimeoutError:
            raise RuntimeError(
                "BPS202 failed to arm. Check probe and HV cable connections."
            )

        self._wait_hv_stability()

    @requires_connection
    def disarm(self) -> None:
        """Stops the high voltage generation."""
        error_code = self.bps202_lib.bps_control(0)
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_control(0): {error_code}")

        # Wait for status to return to Idle (0)
        try:
            self._wait_status(0)
        except TimeoutError:
            raise RuntimeError(
                "BPS202 failed to disarm. Check probe and HV cable connections."
            )

    @property
    @requires_connection
    def is_armed(self) -> bool:
        """True if BPS202 is armed (high voltage is being generated)."""
        # Status 1, 2, or 3 indicates active HV/Pulsing state
        return self._get_status() in [1, 2, 3]

    @property
    @override
    @requires_connection
    def voltage_range(self) -> tuple[float, float]:
        min_voltage = ctypes.c_float()
        max_voltage = ctypes.c_float()

        error_code = self.bps202_lib.bps_get_pulse_level_minimum(
            self._bps_serial, ctypes.byref(min_voltage)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_level_minimum: {error_code}"
            )
        error_code = self.bps202_lib.bps_get_pulse_level_maximum(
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
        """Voltage setpoint for EMFI output.

        Remarks:
            When the device is armed the device waits for high voltage stability
            after setting the voltage.
        """
        level = ctypes.c_float()
        error_code = self.bps202_lib.bps_get_pulse_level(
            self._bps_serial, ctypes.byref(level)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_level: {error_code}")
        return level.value

    @voltage.setter
    @requires_connection
    def voltage(self, value: float) -> None:
        error_code = self.bps202_lib.bps_set_pulse_level(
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
        polarity = ctypes.c_uint8()
        error_code = self.bps202_lib.bps_get_pulse_polarity(
            self._bps_serial, ctypes.byref(polarity)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_polarity: {error_code}")
        return polarity.value

    @pulse_polarity.setter
    @requires_connection
    def pulse_polarity(self, value: int) -> None:
        error_code = self.bps202_lib.bps_set_pulse_polarity(
            self._bps_serial, ctypes.c_uint8(value)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_polarity: {error_code}")

    # ---------------------------------------------------------------------------- #
    #                            Device-specific methods                           #
    # ---------------------------------------------------------------------------- #
    def _setup_lib_api(self) -> None:  # DONE
        """Set return types for functions in the bps202 library.

        This is especially important on Linux/64-bit systems to avoid
        truncating 64-bit pointers to 32-bit integers.
        """
        # Based on bps202_official_example.py

        ##--- Define returntypes for functions
        self.bps202_lib.bps_init.restype = ctypes.c_int64
        self.bps202_lib.bps_close.restype = ctypes.c_int64
        self.bps202_lib.bps_control.restype = ctypes.c_int64
        self.bps202_lib.bps_get_status.restype = ctypes.c_int64
        self.bps202_lib.bps_get_error_msg.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_bpstype.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_bpsserial.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_bpsfirmwareversion.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_bpshardwareversion.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_bpsmanufacturer.restype = ctypes.c_char_p

        self.bps202_lib.bps_get_probetype.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probename.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probemanufacturer.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probeid.restype = ctypes.c_int64
        self.bps202_lib.bps_get_probeserial.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probefirmwareversion.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probehardwareversion.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probetablesignature.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_probefeatures.restype = ctypes.c_int64

        self.bps202_lib.bps_get_pulse_period_max_10ns.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_period_min_10ns.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_burst_mode.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_level_count.restype = ctypes.c_int64
        self.bps202_lib.bps_get_level_unit.restype = ctypes.c_char_p
        self.bps202_lib.bps_get_pulse_polarity.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_period_10ns.restype = ctypes.c_int64
        self.bps202_lib.bps_set_pulse_burst_mode.restype = ctypes.c_int64
        self.bps202_lib.bps_get_burst_period_max_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_get_burst_period_min_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_get_burst_period_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_set_burst_period_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulses_per_burst.restype = ctypes.c_int64
        self.bps202_lib.bps_set_pulses_per_burst.restype = ctypes.c_int64
        self.bps202_lib.bps_get_alternating.restype = ctypes.c_int64
        self.bps202_lib.bps_set_alternating.restype = ctypes.c_int64
        self.bps202_lib.bps_get_counter_mode.restype = ctypes.c_int64
        self.bps202_lib.bps_set_counter_mode.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_counter_init.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_counter.restype = ctypes.c_int64
        self.bps202_lib.bps_set_pulse_counter_init.restype = ctypes.c_int64
        self.bps202_lib.bps_reinit_remaining_counters.restype = ctypes.c_int64
        self.bps202_lib.bps_get_burst_counter_init.restype = ctypes.c_int64
        self.bps202_lib.bps_get_burst_counter.restype = ctypes.c_int64
        self.bps202_lib.bps_set_burst_counter_init.restype = ctypes.c_int64
        self.bps202_lib.bps_get_timer_init_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_set_timer_init_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_reinit_remaining_timer.restype = ctypes.c_int64
        self.bps202_lib.bps_get_timer_ms.restype = ctypes.c_int64
        self.bps202_lib.bps_get_pulse_range_count.restype = ctypes.c_int64
        self.bps202_lib.bps_set_pulse_range_index.restype = ctypes.c_int64

    def _decode_bps_string(self, ptr: Optional[bytes], error_msg: str) -> str:  # DONE
        """Decode a string from the BPS library and check for 'not connected' indicator.

        Args:
            ptr (Optional[bytes]): The string pointer (bytes) from ctypes.
            error_msg (str): Error message to raise if the device is not connected.

        Returns:
            str: Decoded string.

        Raises:
            RuntimeError: If ptr is None or decodes to "---".
        """
        if ptr is None:
            raise RuntimeError(f"{error_msg} (NULL pointer)")

        decoded = ptr.decode("utf-8")
        if decoded == "---":
            raise RuntimeError(error_msg)

        return decoded

    def _unbind_sio_driver(self) -> None:  # DONE
        """Unbind the ft232_sio driver from all BPS202 USB devices.

        Unbinds the default ft232_sio driver from all USB devices with manufacturer
        "Langer EMV-Tech." and product "BPS202".
        This is required for the bps202.so library to connect with the libftd2xx driver.
        """
        query = usb_utils.USBDeviceInfo(
            manufacturer="Langer EMV-Tech.", product="BPS202"
        )
        hub_port = usb_utils.find_usb_port_by_device_info(query)
        if hub_port is None:
            raise ValueError("BPS202 USB Device not found")
        else:
            hub_path, port_num = hub_port

        sysfs_dir = usb_utils.get_sysfs_path_by_usb_port(hub_path, port_num)
        hub_port_str = os.path.basename(
            sysfs_dir
        )  # = string represenatation of hub_port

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

    # ---------------------------------------------------------------------------- #
    #                                   BPS Info                                   #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def _get_device_id(self) -> str:  # DONE
        """Get the device serial number of the BPS202.

        Returns:
            int: Device serial number of BPS202
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_bpsserial(),
            "BPS202 serial number could not be retrieved. Device not connected?",
        )

    @requires_connection
    def _get_firmware_id(self) -> str:  # DONE
        """Get the firmware ID (version string) of the BPS202.

        Returns:
            str: Firmware version of BPS202
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_bpsfirmwareversion(),
            "BPS202 firmware version could not be retrieved. Device not connected?",
        )

    @requires_connection
    def _get_hardware_id(self) -> str:  # DONE
        """Get the hardware version of the BPS202.

        Returns:
            str: Hardware version of BPS202
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_bpshardwareversion(),
            "BPS202 hardware version could not be retrieved. Device not connected?",
        )

    @requires_connection
    def _get_bps_type(self) -> str:  # DONE
        """Get the hardware version of the BPS202.

        Returns:
            str: Hardware version of BPS202
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_bpstype(),
            "BPS202 type could not be retrieved. Device not connected?",
        )

    # ---------------------------------------------------------------------------- #
    #                                  Probe Info                                  #
    # ---------------------------------------------------------------------------- #
    # TODO: get_probefeatures()

    @requires_connection
    def _get_probe_firmware_version(self) -> str:  # DONE
        """Get the firmware version of the connected BPS202 probe.

        Returns:
            str: Firmware version of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probefirmwareversion(),
            "BPS202 probe firmware version could not be retrieved. Probe not connected?",
        )

    @requires_connection
    def _get_probe_hardware_version(self) -> str:  # DONE
        """Get the hardware version of the connected BPS202 probe.

        Returns:
            str: Hardware version of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probehardwareversion(),
            "BPS202 probe hardware version could not be retrieved. Probe not connected?",
        )

    @requires_connection
    def _get_probe_id(self) -> int:  # DONE
        """Get the device ID of the connected BPS202 probe.

        Returns:
            int: Device ID of the connected probe (-1 if no probe connected)
        """
        probe_id = self.bps202_lib.bps_get_probeid()
        if probe_id == -1:
            raise RuntimeError(
                "BPS202 probe ID could not be retrieved. Probe not connected?"
            )
        return probe_id

    @requires_connection
    def _get_probe_serial(self) -> str:  # DONE
        """Get the serial number from a connected probe.

        Returns:
            str: Serial number of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probeserial(),
            "BPS202 probe serial number could not be retrieved. Probe not connected?",
        )

    @requires_connection
    def _get_probe_name(self) -> str:  # DONE
        """Get the name of the connected BPS202 probe.

        Returns:
            str: Name of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probename(),
            "BPS202 probe name could not be retrieved. Probe not connected?",
        )

    @requires_connection
    def _get_probe_table_signature(self) -> str:  # DONE
        """Get the probe table signature of the probe.

        The probe table signature is the firmware version of the parameter set of the
        probe. Format of the probe table signature: x.x.x.x

        Returns:
            str: Probe table signature of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probetype(),
            "BPS202 probe table signature could not be retrieved. Probe not connected?",
        )

    @requires_connection
    def _get_probe_type(self) -> str:  # DONE
        """Get the type of the connected BPS202 probe.

        Returns:
            str: Type of the connected probe
        """
        return self._decode_bps_string(
            self.bps202_lib.bps_get_probetype(),
            "BPS202 probe type could not be retrieved. Probe not connected?",
        )

    def _get_status(self) -> int:  # DONE
        """Get the state of the BPS202.

        Returns:
            int: State of BPS202
                -2: error
                -1: not connected
                0 : BPS202 is idling
                1 : "single" ?? (untested according to programming manual??)
                2 : BPS202 is pulsing continuously
                3 : BPS202 is ready and waiting for trigger
        """
        current_status = self.bps202_lib.bps_get_status()
        if current_status == -2:
            raise RuntimeError(f"Error at bps_get_status: {current_status}")
        return current_status

    def _wait_status(
        self, expected_status: int | list[int], timeout: float = 10.0
    ) -> None:  # DONE
        """Waits for the BPS202 to reach the expected status.

        Args:
            expected_status: The expected status of the BPS202.
            timeout: The maximum time in seconds to wait for the expected status.

        Raises:
            TimeoutError: If the BPS202 does not reach the expected status within the timeout.
        """
        if isinstance(expected_status, int):
            expected_status = [expected_status]
        deadline = time.perf_counter() + timeout
        while self._get_status() not in expected_status:
            if time.perf_counter() > deadline:
                raise TimeoutError(
                    f"BPS202 failed to reach expected state (status={expected_status})"
                )
            time.sleep(0.1)

    # @requires_connection
    # def _get_hv_state(self) -> int:
    #     """Get the high voltage state.

    #     Returns:
    #         int: High voltage state
    #             0 = high voltage value and stability is not guaranteed
    #             1 = voltage is set and stable
    #     """
    #     hv_state = ctypes.c_uint8()
    #     error_code = self.bps202_lib.bps_get_hv_state(
    #         self._bps_serial, ctypes.byref(hv_state)
    #     )
    #     if error_code != 0:
    #         raise RuntimeError(f"Error code at bps_get_hv_state: {error_code}")
    #     return hv_state.value

    # @requires_connection
    # def _wait_hv_stability(self, timeout: float = 5.0) -> None:
    #     """Wait for high voltage stability."""
    #     deadline = time.perf_counter() + timeout
    #     while self._get_hv_state() == 0:
    #         if time.perf_counter() > deadline:
    #             raise TimeoutError("High voltage did not become stable within timeout!")
    #         time.sleep(0.1)

    # ---------------------------------------------------------------------------- #
    #                          Pulse generation functions                          #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def _get_trigger_delay(self, trigger_channel: int) -> int:
        """Get a trigger delay that the BPS202 is set to.

        Args:
            trigger_channel (int): Definition of trigger_channel parameter:
                0 : Main trigger delay
                1 : Delta delay between first and second pulse

        Returns:
            int: Delay in steps of approx 0.7 nanoseconds
        """
        trigger_delay = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_trigger_delay(
            self._bps_serial,
            ctypes.c_uint8(trigger_channel),
            ctypes.byref(trigger_delay),
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_trigger_delay: {error_code}")
        return trigger_delay.value

    @requires_connection
    def _set_trigger_delay(self, trigger_channel: int, trigger_delay: int) -> None:
        """Sets a trigger delay of BPS202.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_channel (int): Definition of trigger_channel parameter:
                0 : Main trigger delay
                1 : Delta delay between first and second pulse
            trigger_delay (int): Delay in steps of approx 0.7 nanoseconds
        """
        error_code = self.bps202_lib.bps_set_trigger_delay(
            self._bps_serial,
            ctypes.c_uint8(trigger_channel),
            ctypes.c_uint16(trigger_delay),
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_trigger_delay: {error_code}")

    @requires_connection
    def _get_delta_trigger_delay(self) -> int:
        """Get the delta trigger delay that the BPS202 is set to.

        Returns:
            int: Delay in steps of approx 0.7 nanoseconds
        """
        return self._get_trigger_delay(1)

    @requires_connection
    def _get_main_trigger_delay(self) -> int:
        """Get the main trigger delay that the BPS202 is set to.

        Returns:
            int: Delay in steps of approx 0.7 nanoseconds
        """
        return self._get_trigger_delay(0)

    @requires_connection
    def _set_delta_trigger_delay(self, trigger_delay: int) -> None:
        """Sets a delta trigger delay of BPS202.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_delay (int): Delay in steps of approx 0.7 nanoseconds
        """
        self._set_trigger_delay(1, trigger_delay)

    @requires_connection
    def _set_main_trigger_delay(self, trigger_delay: int) -> None:
        """Sets a main trigger delay of BPS202.

        Remarks:
            Depending on pulse and trigger mode this option may be ignored.

        Args:
            trigger_delay (int): Delay in steps of approx 0.7 nanoseconds
        """
        self._set_trigger_delay(0, trigger_delay)

    @requires_connection
    def _get_main_trigger_delay_maximum(self) -> int:
        """Get the biggest main trigger delay that the BPS202 can provide.

        Returns:
            int: Highest possible main trigger delay in steps of approx 0.7 nanoseconds
        """
        trigger_delay_maximum = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_main_trigger_delay_maximum(
            self._bps_serial, ctypes.byref(trigger_delay_maximum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_main_trigger_delay_maximum: {error_code}"
            )
        return trigger_delay_maximum.value

    @requires_connection
    def _get_main_trigger_delay_minimum(self) -> int:
        """Get the smallest main trigger delay that the BPS202 can provide.

        Returns:
            int: Lowest possible main trigger delay in steps of approx 0.7 nanoseconds
        """
        trigger_delay_minimum = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_main_trigger_delay_minimum(
            self._bps_serial, ctypes.byref(trigger_delay_minimum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_main_trigger_delay_minimum: {error_code}"
            )
        return trigger_delay_minimum.value

    @requires_connection
    def _get_delta_trigger_delay_maximum(self) -> int:
        """Get the biggest delta trigger delay that the BPS202 can provide.

        Returns:
            int: Highest possible delta trigger delay in steps of approx 0.7 nanoseconds
        """
        trigger_delay_maximum = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_delta_trigger_delay_maximum(
            self._bps_serial, ctypes.byref(trigger_delay_maximum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_delta_trigger_delay_maximum: {error_code}"
            )
        return trigger_delay_maximum.value

    @requires_connection
    def _get_delta_trigger_delay_minimum(self) -> int:
        """Get the smallest delta trigger delay that the BPS202 can provide.

        Returns:
            int: Lowest possible delta trigger delay in steps of approx 0.7 nanoseconds
        """
        trigger_delay_minimum = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_delta_trigger_delay_minimum(
            self._bps_serial, ctypes.byref(trigger_delay_minimum)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_delta_trigger_delay_minimum: {error_code}"
            )
        return trigger_delay_minimum.value

    @requires_connection
    def _get_pulse_frequency(self) -> float:
        """Get the frequency [Hz] at which the BPS202 will generate pulses.

        Returns:
            float: Frequency in hertz [Hz]
        """
        frequency = ctypes.c_float()
        error_code = self.bps202_lib.bps_get_pulse_frequency(
            self._bps_serial, ctypes.byref(frequency)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_frequency: {error_code}")
        return frequency.value

    @requires_connection
    def _get_pulse_frequency_maximum(self) -> float:
        """Get the highest frequency [Hz] at which the BPS202 can generate pulses.

        Returns:
            float: Highest possible frequency in hertz [Hz]
        """
        max_frequency = ctypes.c_float()
        error_code = self.bps202_lib.bps_get_pulse_frequency_maximum(
            self._bps_serial, ctypes.byref(max_frequency)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_frequency_maximum: {error_code}"
            )
        return max_frequency.value

    @requires_connection
    def _get_pulse_frequency_minimum(self) -> float:
        """Get the lowest frequency [Hz] at which the BPS202 can generate pulses.

        Returns:
            float: Lowest possible frequency in hertz [Hz]
        """
        min_frequency = ctypes.c_float()
        error_code = self.bps202_lib.bps_get_pulse_frequency_minimum(
            self._bps_serial, ctypes.byref(min_frequency)
        )
        if error_code != 0:
            raise RuntimeError(
                f"Error code at bps_get_pulse_frequency_minimum: {error_code}"
            )
        return min_frequency.value

    @requires_connection
    def _set_pulse_frequency(self, frequency: float) -> None:
        """Sets the frequency [Hz] at which the BPS202 will generate pulses.

        Remarks:
            Only relevant in free running mode (no external trigger).

        Args:
            frequency (float): Frequency in hertz [Hz]
        """
        error_code = self.bps202_lib.bps_set_pulse_frequency(
            self._bps_serial, ctypes.c_float(frequency)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_frequency: {error_code}")

    @requires_connection
    def _get_pulse_mode(self) -> int:
        """Get the type of pulse that the BPS202 should generate.

        Returns:
            int: Type of pulse
        """
        pulse_mode = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_pulse_mode(
            self._bps_serial, ctypes.byref(pulse_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_pulse_mode: {error_code}")
        return pulse_mode.value

    @requires_connection
    def _set_pulse_mode(self, pulse_mode: int) -> None:
        """Sets the type of pulse that the BPS202 should generate.

        Remarks:
            Note that some pulse mode and trigger combinations are not practical i.e.
            single pulse mode and double trigger input.

        Args:
            pulse_mode (int): Definition of pulse_mode parameter:
                0 : Single pulse
                1 : Double pulse
        """
        error_code = self.bps202_lib.bps_set_pulse_mode(
            self._bps_serial, ctypes.c_uint8(pulse_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_pulse_mode: {error_code}")

    @requires_connection
    def _get_trigger_mode(self) -> int:
        """Get the trigger mode that the BPS202 is currently set to.

        Returns:
            int: Trigger mode parameter (see _set_trigger_mode for definition)
                0 : Free running mode / ext. trigger off
                1 : BPS single trigger
                2 : BPS double trigger
                3 : Probe trigger single cable
                4 : Probe trigger dual cable
        """
        trigger_mode = ctypes.c_uint16()
        error_code = self.bps202_lib.bps_get_trigger_mode(
            self._bps_serial, ctypes.byref(trigger_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_get_trigger_mode: {error_code}")
        return trigger_mode.value

    @requires_connection
    def _set_trigger_mode(self, trigger_mode: int) -> None:
        """Sets the type of trigger mode of the BPS202.

        BPS202 is able to generate pulses periodically without an external trigger
        while in "free running mode". Otherwise, a pulse is only generated after
        an external trigger event.

        Args:
            trigger_mode (int): Definition of trigger_mode parameter
                0 : Free running mode / ext. trigger off
                1 : BPS single trigger:
                    A single trigger pulse on the BPS SYNC line can trigger one or two
                    EM pulses. The offset from the trigger rising edge to the first EM
                    pulse is defined by main_trigger_delay. The offset between the two
                    EM pulses is defined by delta_trigger_delay.
                2 : BPS double trigger:
                    The BPS202 will not auto-generate double pulses. Instead for double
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
        error_code = self.bps202_lib.bps_set_trigger_mode(
            self._bps_serial, ctypes.c_uint8(trigger_mode)
        )
        if error_code != 0:
            raise RuntimeError(f"Error code at bps_set_trigger_mode: {error_code}")

        # Rearming is required when switching from BPS SYNC trigger modes to CONTIOUS
        if self.is_armed:
            self.disarm()  # if not disarmed, yellow "sync" status LED will not turn off
            time.sleep(0.1)
            self.arm()


class BPS202_PulseGenerator(
    MultiplePulsesMixin, TriggerDelayMixin, TriggerModeMixin, PulseGenerator
):
    """Control BPS202 Pulse Generator via standardized PulseGenerator interface."""

    def __init__(self, bps202: LangerBPS202) -> None:  # noqa: D107 (undocumented-public-init)
        PulseGenerator.__init__(self)
        self.bps202 = bps202

        self.delta_trigger_delay_minimum = (
            self.bps202._get_delta_trigger_delay_minimum()
        )
        self.delta_trigger_delay_maximum = (
            self.bps202._get_delta_trigger_delay_maximum()
        )

    @property
    def _capabilities(self) -> PulseGeneratorCapabilities:
        """Capabilities of the BPS202 Pulse Generator (read-only).

        :meta public:
        """
        return PulseGeneratorCapabilities(
            min_pulse_width=10.0,  # valid for ICI-DP HH150/250/500/1000
            max_pulse_width=10.0,  # valid for ICI-DP HH150/250/500/1000
            pulse_width_resolution=0.0,
            supports_individual_pulse_widths=False,
            max_num_pulses=2,
            min_pulse_distance=self.delta_trigger_delay_minimum * 0.7 - 29 * 0.7,
            max_pulse_distance=self.delta_trigger_delay_maximum * 0.7 - 29 * 0.7,
            supports_individual_pulse_distances=False,
            min_trigger_delay=105.0,
            max_trigger_delay=448.0,
            trigger_delay_resolution=0.7,  # approximately 0.7 nanoseconds per step
            supported_trigger_modes=[
                trigger_modes.Continuous,
                trigger_modes.EdgeTrigger,
                BPSDoubleTrigger,
                ProbeTriggerSingle,
                ProbeTriggerDual,
            ],
        )

    def arm(self) -> None:
        """Arm the BPS202 high voltage and pulse generation.

        Simply calls ``LangerBPS202.arm()``.
        """
        self.bps202.arm()

    def disarm(self) -> None:
        """Disarm the BPS202 high voltage and pulse generation.

        Simply calls ``LangerBPS202.disarm()``.
        """
        self.bps202.disarm()

    @property
    def is_armed(self) -> bool:
        """True if BPS202 pulse generation is armed.

        Simply returns ``LangerBPS202.is_armed``.
        """
        return self.bps202.is_armed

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
        return self.bps202._get_main_trigger_delay() * 0.7

    def _set_trigger_delay(self, value: float) -> None:
        closest_steps = int(round((value - 105.0) / 0.7))
        logging.debug(
            f"Rounding trigger delay of {value} ns to {closest_steps} steps (approx: {closest_steps * 0.7 + 105} ns)"
            " Actual delay should be measured!"
        )
        self.bps202._set_main_trigger_delay(closest_steps)

    # ---------------------------------------------------------------------------- #
    #                                Trigger mode                                  #
    # ---------------------------------------------------------------------------- #
    # BPS202 is able to generate pulses periodically without an external trigger
    # while in "free running mode". Otherwise, a pulse is only generated after
    # an external trigger event.

    @PulseGenerator.trigger_mode.getter
    def trigger_mode(self) -> trigger_modes.TriggerMode:
        """Trigger mode for the BPS 202.

        The following trigger modes are supported:

            * :class:`~.Continuous`: Free-running mode (requires ``frequency`` property).
            * :class:`~.EdgeTrigger`: (only ``slope="rising"``). BPS SYNC input.

              A single rising edge on the BPS SYNC line can trigger one or two
              EM pulses. The offset from the rising edge to the first EM pulse
              is defined by :meth:`~.trigger_delay`. The offset between the two
              EM pulses is defined by :meth:`~.pulse_distance`.
            * :class:`~.BPSDoubleTrigger`: Only required for double pulse glitching.

              The BPS202 will not auto-generate double pulses. Instead for double
              pulse mode, two rising edges on the BPS SYNC line are expected.
              The two EM pulses are then offset by :meth:`~.trigger_delay` to the
              respective rising edges on the SYNC line.
              The ``pulse_distance`` parameter is ignored in this mode.
            * :class:`~.ProbeTriggerSingle`: Probe trigger input (single cable).

              EM pulses are triggered directly from the ICI-DP probe.
              The BPS 202 pulse generator is not used. Therefore, ``pulse_width``,
              ``pulse_distance``, ``trigger_delay``, and ``frequency`` are ignored.
              EM pulses are emitted at a fixed delay of 105 ns after the trigger
              rising edge on the SYNC 1 line of the ICI-DP probe.
            * :class:`~.ProbeTriggerDual`: Probe trigger input (dual cable).

              Similar to probe trigger single cable, but the in double pulse mode,
              the trigger for the first pulse is expected on the SYNC 1 line
              and the trigger for the second pulse is expected on the SYNC 2 line.
        """
        return super().trigger_mode

    def _get_trigger_mode(self) -> trigger_modes.TriggerMode:
        val = self.bps202._get_trigger_mode()
        if val == 0:
            return trigger_modes.Continuous(
                frequency=self.bps202._get_pulse_frequency()
            )
        elif val == 1:
            return trigger_modes.EdgeTrigger(
                slope="rising", level=self.bps202._get_trigger_level()
            )
        elif val == 2:
            return BPSDoubleTrigger()
        elif val == 3:
            return ProbeTriggerSingle()
        elif val == 4:
            return ProbeTriggerDual()
        else:
            raise RuntimeError(f"BPS202 is in unknown trigger mode {val}")

    def _set_trigger_mode(self, value: trigger_modes.TriggerMode) -> None:
        trig_type = type(value)

        if trig_type is trigger_modes.Continuous:
            if isinstance(value, trigger_modes.Continuous):
                if (
                    value.frequency < self.bps202._get_pulse_frequency_minimum()
                    or value.frequency > self.bps202._get_pulse_frequency_maximum()
                ):
                    raise ValueError(
                        f"Frequency {value.frequency} is outside the supported range of "
                        f"{self.bps202._get_pulse_frequency_minimum()} to "
                        f"{self.bps202._get_pulse_frequency_maximum()}"
                    )
                self.bps202._set_pulse_frequency(value.frequency)
            self.bps202._set_trigger_mode(0)
        elif trig_type is trigger_modes.EdgeTrigger:
            self.bps202._set_trigger_mode(1)
        elif trig_type is BPSDoubleTrigger:
            if self.num_pulses == 1:
                logging.warning(
                    "BPS202 is in single pulse mode, BPS_DOUBLE_TRIGGER mode will be equivalent to normal RisingEdge triggger. "
                    "Set num_pulses to 2 to enable double pulses."
                )
            logging.warning(
                "Setting BPS202 to double trigger mode means that two trigger pulses are required on the BPS202 SYNC line."
                "The `pulsegen.pulse_distance` parameter is ignored in this mode."
            )
            self.bps202._set_trigger_mode(2)
        elif trig_type is ProbeTriggerSingle:
            logging.warning(
                "Setting BPS202 to probe trigger single cable mode means that the EM pulses are directly triggered on the probe."
                "The BPS202 pulse generator is not used in this mode."
            )
            self.bps202._set_trigger_mode(3)
        elif trig_type is ProbeTriggerDual:
            logging.warning(
                "Setting BPS202 to probe trigger dual cable mode means that the EM pulses are directly triggered on the probe."
                "The BPS202 pulse generator is not used in this mode."
            )
            self.bps202._set_trigger_mode(4)

    # ---------------------------------------------------------------------------- #
    #                                Number of pulses                              #
    # ---------------------------------------------------------------------------- #
    def _get_num_pulses(self) -> int:
        if self.bps202._get_pulse_mode() == 1:
            return 2
        elif self.bps202._get_pulse_mode() == 0:
            return 1
        else:
            raise ValueError("Invalid pulse mode")

    def _set_num_pulses(self, value: int) -> None:
        if value == 1:
            self.bps202._set_pulse_mode(0)
        elif value == 2:
            self.bps202._set_pulse_mode(1)

        self._num_pulses = value

    # ---------------------------------------------------------------------------- #
    #                                Pulse distance                                #
    # ---------------------------------------------------------------------------- #
    def _get_pulse_distance(self) -> float | list[float]:
        steps = self.bps202._get_delta_trigger_delay()
        print("current_steps: ", steps)
        return float(steps * 0.7 - 29 * 0.7)

    def _set_pulse_distance(self, value: float | list[float]) -> None:
        if isinstance(value, list):
            value = value[0]
        else:
            closest_steps = int(round(value / 0.7 + 29))
            closest_steps = min(closest_steps, self.delta_trigger_delay_maximum)
            closest_steps = max(closest_steps, self.delta_trigger_delay_minimum)
            logging.debug(
                f"Rounding pulse distance of {value} ns to {closest_steps} steps (approx. {closest_steps * 0.7 - 29 * 0.7} ns)."
                " Actual delay should be measured!"
            )
            self.bps202._set_delta_trigger_delay(closest_steps)

    # ---------------------------------------------------------------------------- #
    #                                Pulse frequency                               #
    # ---------------------------------------------------------------------------- #
    def _get_pulse_frequency(self) -> float:
        return self.bps202._get_pulse_frequency()

    def _set_pulse_frequency(self, value: float) -> None:
        self.bps202._set_pulse_frequency(value)


@dataclass()
class BPSDoubleTrigger(trigger_modes.TriggerMode):
    """Two rising edges on the BPS SYNC line are required to trigger two EM pulses."""


@dataclass()
class ProbeTriggerSingle(trigger_modes.TriggerMode):
    """Trigger the EM pulses directly on the probe using a single cable."""


@dataclass()
class ProbeTriggerDual(trigger_modes.TriggerMode):
    """Trigger the EM pulses directly on the probe using a dual cable setup."""
