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
from typing import Any, override
from xml.dom.minidom import Element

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

    #: Default intended state
    default_state: dict[str, Any] = {
        "voltage": 160,
        "absent_temp": 60,  # Allow of skipping temp checks for max. 60s
        "emode": False,  # Set Pin 12 to "arm"
        "hwtrig_mode": True,  # active-high SMB hardware trigger
        "hwtrig_term": False,  # high-impedance termination
        "mute": True,  # mute buzzer
        "arm_timeout": 3,  # disarm after 3 minutes of inactivity
        "pat_enable": False,  # disable pattern trigger
        "armed": False,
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

        self.state = self.default_state.copy()

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def apply_state(self, state_dict: dict[str, Any]) -> None:
        """Apply the provided state to the hardware."""
        self.state.update(state_dict)

        for key in ["absent_temp", "emode", "arm_timeout", "pat_enable"]:
            if key in state_dict:
                setattr(self._cs, key, state_dict[key])

        if state_dict.get("voltage") is not None:
            self.voltage = state_dict["voltage"]

        if state_dict.get("mute") is not None:
            self.mute = state_dict["mute"]

        if state_dict.get("hwtrig_mode") is not None:
            self.hwtrig_mode = state_dict["hwtrig_mode"]

        if state_dict.get("hwtrig_term") is not None:
            self.hwtrig_term = state_dict["hwtrig_term"]

        if state_dict.get("armed"):
            self.arm()
        else:
            self.disarm()

    def _handle_error(
        self,
        error: Exception,
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        # Prevent infinite recursion if a wrapped method (e.g. connect) fails during recovery
        if getattr(self, "_is_recovering", False):
            raise error

        error_type = type(error).__name__
        error_msg = str(error)
        print(f"Device error from function {func_name}: {error_msg}")
        print(f"func_args: {func_args}")
        print(f"func_kwargs: {func_kwargs}")


        # TODO: JUST ALWAYS RESET (suboptimal but actually reliable...)
        target_state = self.state.copy()
            
        def recover_by_resetting(attempt: int) -> None:
            logging.warning(
                f"Final recovery attempt: Reconnecting and resetting chipshouter and reapplying state (attempt {attempt + 1}/{max_recovery_attempts})."
            )
            # self.reset()
            # time.sleep(5)
            self.connect()
            self.apply_state(target_state)
            
        max_recovery_attempts = 3 # 3 attempts with full resetting

        return self._execute_recovery(
            recover_by_resetting,
            func_name,
            func_args,
            func_kwargs,
            max_recovery_attempts,
        )




        # Previous recovery attempt failed
        if func_name == "_execute_recovery":
            target_state = self.state.copy()
            
            def recover_by_resetting(attempt: int) -> None:
                logging.warning(
                    f"Final recovery attempt: Resetting chipshouter and reapplying state (attempt {attempt + 1}/{max_recovery_attempts})."
                )
                self.reset()
                time.sleep(5)
                self.connect()
                self.apply_state(target_state)
                
            max_recovery_attempts = 3 # 3 attempts with full resetting

            return self._execute_recovery(
                recover_by_resetting,
                func_name,
                func_args,
                func_kwargs,
                max_recovery_attempts,
            )
            
            
        if (
            "Reset_Exception" in error_type
            and "ChipSHOUTER unit has reset" in error_msg
        ):
            def recover_unexpected_reset(attempt: int) -> None:
                time.sleep(5)
                self.connect()
                self.apply_state(target_state)
                
            target_state = self.state.copy()
            max_recovery_attempts = 10
            logging.error("ChipSHOUTER reset unexpectedly."
                          f"Waiting 5 seconds and then reinitalize. (max {max_recovery_attempts} attempts)")

            return self._execute_recovery(
                recover_unexpected_reset,
                func_name,
                func_args,
                func_kwargs,
                max_recovery_attempts,
            )

        if "RuntimeError" in error_type and "did not stabilize" in error_msg: # TODO: replace with "if VoltageUnstableError"
            def recover_voltage_stabilize_timeout(attempt: int) -> None:
                self.disarm()

                # Wait for capacitor discharge (below 50V)
                deadline = time.perf_counter() + 15.0
                while self._cs.voltage.measured > 50 and time.perf_counter() < deadline:
                    time.sleep(0.5)

                # Rearming automatically climbs back up to the target voltage
                self.arm()

            max_recovery_attempts = 10
            logging.error(
                "Voltage failed to stabilize."
                f"Rearming. ({max_recovery_attempts})."
            )
            
            return self._execute_recovery(
                recover_voltage_stabilize_timeout,
                func_name,
                func_args,
                func_kwargs,
                max_recovery_attempts,
            )

        # if temps_to_high

        # TODO: divider: DEFAULT error handler (simply try to clear faults)  
        if self._has_faults:
            def recover_csfaults(attempt: int) -> None:
                self.clear_faults(timeout=300)
                # TODO: rearm if previously was armed
                
            max_recovery_attempts = 3
            logging.warning(
                "ChipSHOUTER has faults stored."
                f"Trying to clear for 5 minutes. ({max_recovery_attempts} attempts)"
            )
            print("reset_recovery")
            print(f"recovery_func_name: {func_name}")
            print(f"recovery_func_args: {func_args}")
            print(f"recovery_func_kwargs: {func_kwargs}")
            return self._execute_recovery(
                recover_csfaults,
                func_name,
                func_args,
                func_kwargs,
                max_recovery_attempts,
            )

        # No handler for fault -> raise it -> will probably cause script to cancel
        raise error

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
        """Perform hardware reset and restore default state.

        Default state:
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

        self.apply_state(self.default_state)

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

        self.state["voltage"] = value
        self._cs.voltage = value

        if self._cs.voltage.set != value:  # type: ignore
            raise RuntimeError(f"Failed to set voltage to {value}!")

    @requires_connection
    def arm(self, timeout: float = 10) -> None:
        """Arm the device for EMFI output.

        Args:
            timeout (float): Timeout in seconds. Defaults to 10.

        Raises:
            RuntimeError: On device fault or failure to arm.
        """  # noqa: DOC502
        self.state["armed"] = True
        voltage_setpoint = self._cs.voltage.set
        if self._has_faults:
            raise RuntimeError(
                f"Arming failed due to ChipSHOUTER faults"
                # f"   state: {self._cs.state}"
                # f"   faults_current: {self._cs.faults_current}"
                # f"   faults_latched={self._cs.faults_latched}"
            )

        if self.is_armed:
            # Rearming when already armed causes `fault_trigger_glitch` error
            return
        else: # TODO changed from elif state == "disarmed"
            # Always arm at min_voltage and then set the actual desired voltage
            # https://github.com/newaetech/ChipSHOUTER/issues/5
            self._cs.voltage = self._min_voltage
            self._cs.armed = True
            time.sleep(3)
                       
        # Wait till CS is armed
        self._wait_armed(timeout=timeout)

        # Set actual desired voltage and wait for it to stabilize
        self.voltage = voltage_setpoint

    @requires_connection
    def disarm(self) -> None:
        """Disarm the EMFI output."""
        self.state["armed"] = False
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
        self.state["mute"] = value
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

        print("Clearing faults:")
        print(f"   state: {self._cs.state}")
        print(f"   faults_current: {self._cs.faults_current}")
        print(f"   faults_latched: {self._cs.faults_latched}")

        consecutive_clean_iterations = 0
        while time.perf_counter() < deadline:
            if self._temps_too_high():
                logging.warning("Temp too high, waiting...")
                consecutive_clean_iterations = 0
            elif not self._has_faults:
                consecutive_clean_iterations += 1
                return
            else:
                self._cs.faults_current = 0 # clear faults
                consecutive_clean_iterations = 0 # reset counter
            time.sleep(1)
                
        raise RuntimeError(
            "Failed to clear faults within timeout! "
            f"   state: {self._cs.state}"
            f"   faults_current: {self._cs.faults_current}"
            f"   faults_latched: {self._cs.faults_latched}"
        )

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
        self.state["hwtrig_mode"] = value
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
        self.state["hwtrig_term"] = value
        self._cs.hwtrig_term = value

        if self._cs.hwtrig_term != value:
            raise RuntimeError(f"Failed to set hwtrig_term to {value}!")

    # ---------------------------------------------------------------------------- #
    #                               Private Helpers                                #
    # ---------------------------------------------------------------------------- #
    @property
    def _has_faults(self):
        if self._cs.faults_current:
            return True
        if self._cs.state == "fault":
            return True
        else:
            return False

    def _wait_voltage_stabilized(
        self,
        timeout: float = 10.0,
        tolerance: float | tuple[float, float] = 10.0,
        poll_rate: float = 0.1,
        consecutive_measurements_target: int = 3,
        target_voltage: int | None = None,
    ) -> None:
        """Wait until the measured voltage stabilizes at the setpoint.

        Args:
            timeout (float): Timeout in seconds.
            tolerance (float | tuple[float, float]): Tolerance in volts. If a single
                float is provided, it is used as the symmetric +/- tolerance. If a tuple
                is provided, it should be (low_tolerance, high_tolerance).
            poll_rate (float): Polling interval in seconds.
            consecutive_measurements_target (int): Number of consecutive in-tolerance
                measurements before the voltage is considered stabilized.
            target_voltage (int | None): The expected target voltage. If None, it
                is automatically retrieved from the device. If known it is more
                efficient to pass it in to avoid polling from the device.

        Raises:
            RuntimeError: If the measured voltage does not stabilize within timeout.
        """
        # TODO: check for faults!!!
        if self._has_faults:
            raise RuntimeError("Voltage will not stabilize, ChipSHOUTER experienced faults!")
        # TODO: check if armed
        if not self.is_armed:
            print("TRYING TO ARM") # TODO: error that it is not armed
            self.arm()
        
        if isinstance(tolerance, tuple):
            tol_low, tol_high = tolerance
        else:
            tol_low = tol_high = tolerance

        if target_voltage is None:
            target_voltage = self.voltage

        deadline = time.perf_counter() + timeout
        consecutive_measurements = 0
        while time.perf_counter() < deadline:
            measured = self._cs.voltage.measured
            if (target_voltage - tol_low) <= measured <= (target_voltage + tol_high):
                consecutive_measurements += 1
            else:
                consecutive_measurements = 0
            if consecutive_measurements >= consecutive_measurements_target:
                return
            time.sleep(poll_rate)
        raise RuntimeError(
            f"Set voltage {target_voltage} did not stabilize within {timeout} seconds!"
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
        # TODO: remove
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
