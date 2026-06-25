# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""ChipSHOUTER device integration.

This device provides support for the ChipSHOUTER (CW520) EM Fault Injection platform.

The internal pulse generator and pattern trigger are not supported because of their very
limited capabilities. Using the external hardware trigger (SMB connector) is required.
A cheap and effective way is to use the :mod:`faultsmith.devices.pico_pulsegen`
pulse and delay generator based on a Raspberry Pi Pico.

Key Capabilities
----------------
* **No Polarity Control**: Different coils required for positive and negative pulses.
* **No Double Pulse**: Only single pulse injection supported.
* **External Trigger Required**: No internal pulse generator available.

Performance Stats
-----------------
* **Voltage:** 150 - 500 V.
* **Charge Rate** 30-40 V/ms
* **Probes:** 1 mm, 4 mm (CW / CCW)
* **Probe Pulse Length:** Non-constant, depends on probe and voltage
  (check manual for details)
* **Hardware Input Trigger Delay:** 75 ns
"""

__doc_title__ = "ChipShouter"

import logging
import time
from typing import override

from chipshouter import ChipSHOUTER

from ..drivers.fault_injectors.emfi import EMFI_Injector
from ..drivers.power.usb_power import USBPower
from .abstract.device_base import requires_connection
from .abstract.tty_device import TTYDevice


class ChipShouter(  # noqa: D101 (undocumented-public-class)
    TTYDevice, USBPower, EMFI_Injector
):
    #: ChipSHOUTER instance of official library
    _cs: ChipSHOUTER

    #: Devfs path of the ChipSHOUTER tty. Default: None.
    _tty: str

    #: Minimum voltage (150 V)
    _min_voltage: int = 150

    #: Maximum voltage (500 V)
    _max_voltage: int = 500

    #: Default configuration (set when :meth:`reset` is called)
    default_configuration: dict = {
        "voltage": 160,
        "absent_temp": 60,  # Allow of skipping temp checks for max. 60s
        "emode": False,  # Set Pin 12 to "arm"
        "hwtrig_mode": True,  # active-high SMB hardware trigger
        "hwtrig_term": False,  # high-impedance termination
        "mute": True,  # mute buzzer
        "arm_timeout": 3,  # disarm after 3 minutes of inactivity
        "pat_enable": False,  # disable pattern trigger
    }

    def __init__(self, tty_or_id: str = "NewAE_ChipSHOUTER_Serial") -> None:
        """Initialize ChipShouter instance and resolve the serial port.

        The method inspects either a direct ``/dev/tty*`` path
        or a substring of a device's serial id (from ``/dev/serial/by-id``).

        Args:
            tty_or_id (str, optional): Device path or USB serial ID.
        """
        TTYDevice.__init__(self, tty_or_id)  # resolves tty_or_id to self._tty
        USBPower.__init__(self, self._tty)
        EMFI_Injector.__init__(self)

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    def connect(self) -> None:
        """Connect to the ChipShouter and issue a hardware :meth:`reset`.

        Raises:
            RuntimeError: If connection fails or status flag is invalid.
        """
        self._cs = ChipSHOUTER(self._tty)
        # Check connection status
        if not self._cs.status:
            raise RuntimeError("Failed to connect!")
        self._id = self._cs.id  # Get id
        logging.debug(f"Connected to ChipSHOUTER with id: {self._id}")

        self.reset()  # Perform hardware reset and restore default settings

    @requires_connection
    def disconnect(self) -> None:
        """Disconnect from the ChipShouter device and disarm if necessary."""
        self.disarm()
        self._cs.disconnect()
        del self._cs

    @property
    @override
    def is_connected(self) -> bool:
        return bool(getattr(self, "_cs", None) and getattr(self._cs, "status", False))

    @requires_connection
    def reset(self) -> None:
        """Perform hardware reset and restore default configuration.

        Default configuration:
            * Voltage: 160 V
            * Absent temp: 60 s
            * emode (Pin 12 functionality): False (arm)
            * Hardware trigger mode: True (active-high)
            * Hardware trigger termination: False (high-impedance)
            * Mute: True (buzzer disabled)
            * Arm timeout: 3 min
            * Pattern trigger: False (disabled)
        """
        self._cs.reset = True
        time.sleep(0.5)

        for key, value in self.default_configuration.items():
            setattr(self._cs, key, value)

    # ---------------------------------------------------------------------------- #
    #                          EMFI_Injector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @property
    @override
    def voltage_range(self) -> tuple[int, int]:
        return (self._min_voltage, self._max_voltage)

    @property
    @override
    def voltage(self) -> int:
        return self._cs.voltage.set

    @voltage.setter
    @requires_connection
    def voltage(self, value: int) -> None:
        if value < 0:
            raise ValueError("Voltage cannot be negative")
        if value > self._max_voltage:
            raise ValueError(f"{value} exceeds maximum voltage of {self._max_voltage}")
        if value < self._min_voltage:
            logging.warning(
                f"ChipShouter specifies minimum voltage of {self._min_voltage}."
                " Lower voltages may still work but without guarantee."
            )

        self._cs.voltage = value

        if self._cs.voltage.set != value:  # type: ignore
            raise RuntimeError(f"Failed to set voltage to {value}!")

        # If ChipShouter is armed, wait till measured voltage stabilizes at setpoint
        # ==> Commented out because voltage is not very precise anyways...
        # if self.is_armed:
        #     self._wait_voltage_stabilized(timeout = 10.0, tolerance = 20.0)

    @requires_connection
    def arm(self, timeout: float = 10) -> None:
        """Arm the device for EMFI output.

        Args:
            timeout (float): Timeout in seconds. Defaults to 10.

        Raises:
            RuntimeError: On device fault or failure to arm.
        """  # noqa: DOC502
        voltage_setpoint = self._cs.voltage.set
        state = self._cs.state
        if state == "armed":
            # Force rearm to prevent timeout
            self._cs.armed = True
        elif state == "disarmed":
            # Always arm at min_voltage and then set the actual desired voltage
            # https://github.com/newaetech/ChipSHOUTER/issues/5
            self._cs.voltage = self._min_voltage
            self._cs.armed = True
        elif state == "fault":
            raise RuntimeError(
                f"Arming failed because of faults! "
                f"(current={self._cs.faults_current}, latched={self._cs.faults_latched})"
            )

        # Wait till CS is armed
        self._wait_armed(timeout=timeout)

        # Set actual desired voltage and wait for it to stabilize
        self.voltage = voltage_setpoint

    @requires_connection
    def disarm(self) -> None:
        """Disarm the EMFI output."""
        self._cs.pulse = False
        self._cs.armed = False

    @property
    @requires_connection
    def is_armed(self) -> bool:
        """True if ChipSHOUTER is armed."""
        return self._cs.armed

    # ---------------------------------------------------------------------------- #
    #                            Device-specific methods                           #
    # ---------------------------------------------------------------------------- #

    @property
    @requires_connection
    def mute(self) -> bool:
        """Mute the buzzer (True) or enable it (False)."""
        return self._cs.mute

    @mute.setter
    @requires_connection
    def mute(self, value: bool) -> None:
        self._cs.mute = value

    @requires_connection
    def clear_faults(self, timeout: float = 20.0) -> None:
        """Attempt to clear device faults.

        Repeatedly attempts to clear over-temperature faults, waiting for the device
        to cool if necessary. This can take some time if no active cooling is used

        Args:
            timeout (float): Timeout in seconds. Defaults to 20.0.

        Raises:
            RuntimeError: If faults cannot be cleared
        """
        deadline = time.perf_counter() + timeout
        logging.error(
            f"ChipShouter Faults: current={self._cs.faults_current},"
            f" latched={self._cs.faults_latched}. Clearing..."
        )

        if self._temps_too_high():
            logging.warning("Temp too high, waiting...")
            while self._temps_too_high():
                if time.perf_counter() > deadline:
                    raise RuntimeError("Failed to clear overtemp fault within timeout!")
                time.sleep(1)

        logging.warning("Trying to clear ChipShouter overtemp fault ")
        while "fault_overtemp" in (self._cs.faults_current or []):
            if time.perf_counter() > deadline:
                raise RuntimeError("Failed to clear overtemp fault within timeout!")
            self._cs.faults_current = 0
            time.sleep(1)

        # Wait one second before checking if faults are cleared
        time.sleep(1)
        faults = self._cs.faults_current
        if faults:
            raise RuntimeError(f"Failed to clear faults: {faults}!")

    # Trigger polarity (hwtrig_mode)
    @property
    @requires_connection
    def hwtrig_mode(self) -> bool:
        """Hardware trigger polarity (on the SMB connector).

        ``True`` = Active-High, ``False`` = Active-Low. When configured as active low,
        ensure the pin is externally driven high during operation to prevent false
        triggers.
        """
        return self._cs.hwtrig_mode

    @hwtrig_mode.setter
    def hwtrig_mode(self, value: bool) -> None:
        self._cs.hwtrig_mode = value

        if self._cs.hwtrig_mode != value:
            raise RuntimeError(f"Failed to set hwtrig_mode to {value}!")

    @property
    @requires_connection
    def hwtrig_term(self) -> bool:
        """Hardware trigger termination (on the SMB connector).

        ``True`` = high-impedance (≈1.8 kΩ), ``False`` = 50 Ω termination.

        If the hardware trigger is unused, enabling termination (``True``) is
        recommended to reduce noise on the trigger input that may cause unintended
        glitches.
        """
        return self._cs.hwtrig_term

    @hwtrig_term.setter
    @requires_connection
    def hwtrig_term(self, value: bool) -> None:
        self._cs.hwtrig_term = value

        if self._cs.hwtrig_term != value:
            raise RuntimeError(f"Failed to set hwtrig_term to {value}!")

    # ---------------------------------------------------------------------------- #
    #                               Private Helpers                                #
    # ---------------------------------------------------------------------------- #
    def _wait_voltage_stabilized(
        self, timeout: float = 10.0, tolerance: float = 10.0
    ) -> None:
        """Wait until the measured voltage stabilizes at the setpoint.

        Args:
            timeout (float): Timeout in seconds.
            tolerance (float): Tolerance in volts.

        Raises:
            RuntimeError: If the measured voltage does not stabilize within timeout.
        """
        deadline = time.perf_counter() + timeout
        consecutive_measurements = 0
        while time.perf_counter() < deadline:
            if abs(self._cs.voltage.measured - self.voltage) <= tolerance:
                consecutive_measurements += 1
            else:
                consecutive_measurements = 0
            if consecutive_measurements >= 3:
                return
            time.sleep(0.1)
        raise RuntimeError(
            f"Set voltage {self.voltage} did not stabilize within {timeout} seconds!"
        )

    def _wait_armed(self, timeout: float = 3.0) -> None:
        """Wait until the device is armed.

        Args:
            timeout (float): Timeout in seconds.

        Raises:
            RuntimeError: If the device does not arm within the timeout period.
        """
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if self._cs.state == "armed":
                return
            time.sleep(0.1)
        raise RuntimeError(f"Failed to arm within {timeout} seconds!")

    @requires_connection
    def _temps_too_high(self, threshold: int = 65) -> bool:
        """Check if any internal temperature is above threshold.

        Args:
            threshold (int, optional): Degrees Celsius. Defaults to 65°C.

        Returns:
            bool: True if unsafe temperature detected.
        """
        return any(
            temp > threshold
            for temp in [
                self._cs.temperature_diode,
                self._cs.temperature_mosfet,
                self._cs.temperature_xformer,
            ]
        )

    @requires_connection
    def _wait_for_safe(self, timeout: float = 1.0) -> bool:
        """Wait until the device reports trigger-safe, or timeout expires.

        Args:
            timeout (float): Seconds.

        Returns:
            bool: True if safe, False if timeout reached.
        """
        deadline = time.time() + timeout
        while not self._cs.trigger_safe and time.time() < deadline:
            time.sleep(0.1)
        return self._cs.trigger_safe
