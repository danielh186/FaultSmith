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

__doc_title__ = "ChipSHOUTER"

import logging
import time
from typing import Any, override

from chipshouter import ChipSHOUTER

from ..drivers.fault_injectors.emfi import EMFI_Injector
from ..drivers.power.usb_power import USBPower
from .abstract.device_base import requires_connection
from .abstract.tty_device import TTYDevice


class ChipShouter(TTYDevice, USBPower, EMFI_Injector):
    """Device controller for the ChipSHOUTER (CW520) EM Fault Injection platform."""

    #: ChipSHOUTER instance of official library
    _cs: ChipSHOUTER

    #: Devfs path of the ChipSHOUTER tty. Default: None.
    _tty: str

    #: Minimum voltage (150 V)
    _min_voltage: int = 150

    #: Maximum voltage (500 V)
    _max_voltage: int = 500

    #: Default intended state
    _default_state: dict[str, Any] = {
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
        """Initialize a new ChipShouter instance and resolve the serial port.

        The method inspects either a direct ``/dev/tty*`` path
        or a substring of a device's serial id (from ``/dev/serial/by-id``).

        Args:
            tty_or_id: Device path or USB serial ID. Defaults to
                "NewAE_ChipSHOUTER_Serial".
        """
        self.state = self._default_state.copy()

        TTYDevice.__init__(self, tty_or_id)  # resolves tty_or_id to self._tty
        USBPower.__init__(self, self._tty)
        EMFI_Injector.__init__(self)

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #
    @override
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
    @override
    def disconnect(self) -> None:
        """Disarm and disconnect from the ChipShouter device."""
        self.disarm()
        self._cs.disconnect()
        del self._cs

    @property
    @override
    def is_connected(self) -> bool:
        return bool(getattr(self, "_cs", None) and getattr(self._cs, "status", False))

    @requires_connection
    @override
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

        self._apply_state(self._default_state)

    # ---------------------------------------------------------------------------- #
    #                          EMFI_Injector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @property
    @override
    def pulse_polarity(self) -> int:
        return 0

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

        if self._cs.voltage.set != value:
            raise RuntimeError(f"Failed to set voltage to {value}!")

    @requires_connection
    @override
    def arm(self, timeout: float = 10) -> None:
        """Prepare the injector to fire a pulse.

        This method should put the hardware in a ready state such that a
        subsequent trigger (hardware or software) will cause a single
        injection event.

        Args:
            timeout: Timeout in seconds. Defaults to 10.

        Raises:
            RuntimeError: If the hardware cannot be armed (for example, because
                voltage is out of range or a safety interlock is active).
        """
        self.state["armed"] = True
        voltage_setpoint = self._cs.voltage.set
        if self._has_faults:
            raise RuntimeError(
                "Arming failed due to ChipSHOUTER faults"
                # f"   state: {self._cs.state}"
                # f"   faults_current: {self._cs.faults_current}"
                # f"   faults_latched={self._cs.faults_latched}"
            )

        if self.is_armed:
            # Rearming when already armed causes `fault_trigger_glitch` error
            return
        else:  # TODO changed from elif state == "disarmed"
            # Always arm at min_voltage and then set the actual desired voltage
            # https://github.com/newaetech/ChipSHOUTER/issues/5
            self._cs.voltage = self._min_voltage
            self._cs.armed = True

        # Wait till CS is armed
        self._wait_armed(timeout=timeout)

        # Set actual desired voltage and wait for it to stabilize
        self.voltage = voltage_setpoint

    @requires_connection
    @override
    def disarm(self) -> None:
        self.state["armed"] = False
        self._cs.pulse = False
        self._cs.armed = False

    @property
    @requires_connection
    @override
    def is_armed(self) -> bool:
        return self._cs.armed

    # ---------------------------------------------------------------------------- #
    #                            Device-specific methods                           #
    # ---------------------------------------------------------------------------- #
    @property
    @requires_connection
    def hwtrig_mode(self) -> bool:
        """The hardware trigger polarity on the SMB connector.

        When configured as active low (False), ensure the pin is externally
        driven high during operation to prevent false triggers.

        Returns:
            True for active-high, False for active-low.

        Raises:
            RuntimeError: If setting the hardware trigger polarity fails.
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
        """The hardware trigger termination on the SMB connector.

        If the hardware trigger is unused, enabling high-impedance (True) is
        recommended to reduce noise on the trigger input that may cause unintended
        glitches.

        Returns:
            True for high-impedance (≈1.8 kΩ), False for 50 Ω termination.

        Raises:
            RuntimeError: If setting the hardware trigger termination fails.
        """
        return self._cs.hwtrig_term

    @hwtrig_term.setter
    @requires_connection
    def hwtrig_term(self, value: bool) -> None:
        self.state["hwtrig_term"] = value
        self._cs.hwtrig_term = value

        if self._cs.hwtrig_term != value:
            raise RuntimeError(f"Failed to set hwtrig_term to {value}!")

    @property
    @requires_connection
    def mute(self) -> bool:
        """The current mute state of the buzzer.

        Returns:
            True if muted, False otherwise.
        """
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
        to cool if necessary. This can take some time if no active cooling is used.

        Args:
            timeout: Timeout in seconds. Defaults to 20.0.

        Raises:
            RuntimeError: If faults cannot be cleared.
        """
        deadline = time.perf_counter() + timeout

        print("Clearing faults:")
        print(f"   state: {self._cs.state}")
        print(f"   faults_current: {self._cs.faults_current}")
        print(f"   faults_latched: {self._cs.faults_latched}")

        consecutive_clean_iterations = 0
        while time.perf_counter() < deadline:
            if self._temps_too_high:
                logging.warning("Temp too high, waiting...")
                consecutive_clean_iterations = 0
            elif not self._has_faults:
                consecutive_clean_iterations += 1
                return
            else:
                self._cs.faults_current = 0  # clear faults
                consecutive_clean_iterations = 0  # reset counter
            time.sleep(1)

        raise RuntimeError(
            "Failed to clear faults within timeout! "
            f"   state: {self._cs.state}"
            f"   faults_current: {self._cs.faults_current}"
            f"   faults_latched: {self._cs.faults_latched}"
        )

    # ---------------------------------------------------------------------------- #
    #                               Private Helpers                                #
    # ---------------------------------------------------------------------------- #
    @property
    @requires_connection
    def _has_faults(self) -> bool:
        """The current fault state of the device.

        Returns:
            True if faults are present, False otherwise.
        """
        if self._cs.faults_current:
            return True
        if self._cs.state == "fault":
            return True
        else:
            return False

    @property
    @requires_connection
    def _temps_too_high(self, threshold: int = 65) -> bool:
        """Check if any internal temperature is above threshold.

        Args:
            threshold: Degrees Celsius. Defaults to 65.

        Returns:
            True if unsafe temperature detected, False otherwise.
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
    def _apply_state(self, state_dict: dict[str, Any]) -> None:
        """Apply the provided state to the hardware.

        Args:
            state_dict: Dictionary containing state key-value pairs to apply.
        """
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

    @requires_connection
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
            timeout: Timeout in seconds. Defaults to 10.0.
            tolerance: Tolerance in volts. If a single float is provided, it
                is used as the symmetric +/- tolerance. If a tuple is provided,
                it should be (low_tolerance, high_tolerance). Defaults to 10.0.
            poll_rate: Polling interval in seconds. Defaults to 0.1.
            consecutive_measurements_target: Number of consecutive in-tolerance
                measurements before the voltage is considered stabilized.
                Defaults to 3.
            target_voltage: The expected target voltage. If None, it is
                automatically retrieved from the device. If known it is more
                efficient to pass it in to avoid polling from the device.
                Defaults to None.

        """
        if self._has_faults:
            raise RuntimeError(
                "Voltage will not stabilize because ChipSHOUTER experienced faults!"
            )
        if not self.is_armed:
            raise RuntimeError(
                "Voltage will not stabilize because ChipSHOUTER is not armed!"
            )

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

    @requires_connection
    def _wait_armed(self, timeout: float = 3.0) -> None:
        """Wait until the device is armed.

        Args:
            timeout: Timeout in seconds. Defaults to 3.0.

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
    def _wait_for_safe(self, timeout: float = 1.0) -> bool:
        """Wait until the device reports trigger-safe, or timeout expires.

        Args:
            timeout: Timeout in seconds. Defaults to 1.0.

        Returns:
            True if safe, False if timeout reached.
        """
        deadline = time.time() + timeout
        while not self._cs.trigger_safe and time.time() < deadline:
            time.sleep(0.1)
        return self._cs.trigger_safe

    # ---------------------------------------------------------------------------- #
    #                                Error Handling                                #
    # ---------------------------------------------------------------------------- #
    def _handle_error(
        self,
        error: Exception,
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Handle errors from the ChipSHOUTER device.

        If an exception is raised from any of the ChipSHOUTER device methods,
        this handler tries to recover from it by:
        - Waiting for the device to cool down if it is overheated.
        - Resetting the device.
        - Restoring the device's configuration and state.
        - Re-calling the method which failed with the same arguments.

        For each raised exception, the recovery process is tried up to 3 times.

        Note:
            The calling of this method is handled automatically by the
            :class:`~faultsmith.devices.abstract.device_base.Device` parent class.

        Args:
            error: The exception to handle.
            func_name: Name of the function that failed. Defaults to None.
            func_args: Positional arguments passed to the failed function.
                Defaults to ().
            func_kwargs: Keyword arguments passed to the failed function.
                Defaults to None.

        Returns:
            The return value of the re-called original method if recovery is successful.

        Raises:
            Exception: Re-raises the error if recovery fails or is recursive.
        """
        target_state = self.state.copy()

        def recover_by_resetting(attempt: int) -> None:
            try:
                if self._temps_too_high:
                    logging.warning(
                        "ChipSHOUTER temperature too high. Waiting up to 5 minutes to cool down."
                    )
                    deadline = time.perf_counter() + 300
                    while self._temps_too_high and time.perf_counter() < deadline:
                        time.sleep(5)
            except Exception as e:
                logging.debug(f"Failed to check temperature during recovery: {e}")

            logging.warning(
                f"Recovery attempt {attempt + 1}/3: Resetting ChipSHOUTER and reapplying state."
            )
            self.connect()  # includes reset
            self._apply_state(target_state)

        max_recovery_attempts = 3

        result = self._execute_recovery(
            recover_by_resetting,
            func_name,
            func_args,
            func_kwargs,
            max_recovery_attempts,
        )

        logging.warning(
            f"ChipSHOUTER recovered by resetting from the following device error out of function '{func_name}' with args {func_args} and kwargs {func_kwargs}: {error}"
        )
        return result
