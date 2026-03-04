"""ChipSHOUTER device integration.

This device provides support for ChipSHOUTER EMFI glitching.
The internal pulse generator and pattern trigger of the ChipSHOUTER
are not supported because of their very limited capabilities.
Using the external hardware trigger (SMB connector) is required.
"""

import os
import sys
import time

import timeout_decorator
from chipshouter import ChipSHOUTER
from tenacity import retry, stop_after_attempt, wait_fixed

from ..devices.device_base import Device, handle_device_errors, requires_connection
from ..drivers.fault_injectors.emfi import EMFI_Injector
from ..drivers.misc import usb_utils
from ..drivers.power.usb_power import USBPower


class ArmingTimeoutError(timeout_decorator.TimeoutError):
    """Raised when ChipShouter arming does not complete in time."""

    def __init__(
        self, message: str = "ChipShouter: Arming failed due to timeout!"
    ) -> None:
        """ArmingTimeoutError init function.

        Args:
            message (str, optional): Exception message. Defaults to
                "ChipShouter: Arming failed due to timeout!".
        """
        super().__init__(message)


class ChipShouter(EMFI_Injector, USBPower, Device):
    """Interface for controlling a ChipSHOUTER EMFI device.

    This class manages device discovery, serial connection, configuration,
    and EMFI-related functionality.

    Attributes:
        Do not interact directly with _attributes!
        Use corresponding properties instead.
        They are only used to store values to reapply them after `reset()`.

        _tty (str): Devfs path of the ChipSHOUTER tty. Default: `None`.
        _hwtrig_mode (bool): Hardware trigger mode. Default: `False`.
        _hwtrig_term (bool): Hardware trigger termination. Default: `False`.
        _mute (bool): Mute ChipSHOUTER buzzer. Default: `False`.
        _min_voltage (int): Minimum voltage. Default: `150`.
        _max_voltage (int): Maximum voltage. Default: `500`.
    """

    @handle_device_errors
    def __init__(self, tty_or_id: str = "NewAE_ChipSHOUTER_Serial") -> None:
        """Initialize ChipShouter instance and resolve the serial port.

        The method inspects either a direct `/dev/tty*` path
        or a substring of a device's serial id (from `/dev/serial/by-id`)

        The __init__ function only resolves the devfs path.
        It does NOT open a communication session or initialize the ChipSHOUTER.

        Args:
            tty_or_id (str, optional): Device path or USB serial ID.

        Raises:
            FileNotFoundError: If the device cannot be located.
        """
        Device.__init__(self, self.__class__.__name__, tty_or_id)
        USBPower.__init__(self, tty_or_id)
        EMFI_Injector.__init__(self)

        self._tty_or_id = tty_or_id

        # Resolve tty device
        if tty_or_id.startswith("/dev/tty"):
            if os.path.exists(tty_or_id):
                self._tty = tty_or_id
            else:
                raise FileNotFoundError(f"TTY device '{tty_or_id}' not found.")
        else:
            try:
                self._tty = usb_utils.find_tty_by_id(tty_or_id)
            except Exception as e:
                raise FileNotFoundError(f"ChipShouter USB: {str(e)}") from e

        # Default configuration
        self._hwtrig_mode = True
        self._hwtrig_term = False
        self._mute = True  # TODO: make configurable
        self._min_voltage = 150
        self._max_voltage = 500

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #

    @handle_device_errors
    def connect(self) -> None:
        """Connect to the ChipShouter device.

        Opens the serial interface, validates communication status,
        retrieves device metadata, and issues a hardware reset.

        Raises:
            RuntimeError: If connection fails or status flag is invalid.
        """
        self.cs = ChipSHOUTER(self._tty)
        # Check connection status
        if not self.cs.status:
            raise RuntimeError("Failed to connect!")
        self._id = self.cs.id  # Get id
        print(f"Chipshouter connected ({self._id})!")
        self.reset()  # Perform hardware reset

    @handle_device_errors
    def disconnect(self) -> None:
        """Disconnect from the ChipShouter device and disarm if necessary."""
        self.disarm()
        self.cs.disconnect()
        del self.cs

    @property
    @handle_device_errors
    def is_connected(self) -> bool:
        """bool: Whether the ChipShouter is currently connected."""
        return bool(getattr(self, "cs", None) and getattr(self.cs, "status", False))

    @handle_device_errors
    @requires_connection
    def reset(self) -> None:
        """Reset the device and restore default configuration.

        ChipShouter requires a cooldown period following reset. This method
        also sets conservative default temperatures and trigger configuration.
        """
        self.cs.reset = True
        time.sleep(0.5)

        # Default config
        self.cs.absent_temp = 60
        self.cs.emode = False  # Set Pin 12 to "arm"
        self.hwtrig_mode = self._hwtrig_mode
        self.hwtrig_term = self._hwtrig_term
        self.cs.mute = self._mute

    # ---------------------------------------------------------------------------- #
    #                          EMFI_Injector Base Methods                          #
    # ---------------------------------------------------------------------------- #
    @property
    def voltage_range(self) -> tuple[int, int]:
        """Minimum and maximum voltage the device can glitch at."""
        return (self._min_voltage, self._max_voltage)

    @property
    def voltage(self) -> int:
        """int: Voltage setpoint for EMFI output (V)."""
        return self._voltage

    @voltage.setter
    @handle_device_errors
    @requires_connection
    def voltage(self, value: int) -> None:
        """Set ChipShouter pulse voltage.

        Args:
            value (int): Voltage in volts.

        Raises:
            ValueError: If out of valid range.
            RuntimeError: If hardware fails to accept value.
        """
        if value < 0:
            raise ValueError("Voltage cannot be negative")
        if value > self._max_voltage:
            raise ValueError(f"{value} exceeds maximum voltage of {self._max_voltage}")
        if value < self._min_voltage:
            print(
                f"Warning: ChipShouter specifies minimum voltage of {self._min_voltage}. "
                "Lower voltages may still work but without guarantee."
            )

        self._voltage = value
        self.cs.voltage = value

        if self.cs.voltage != value:
            raise RuntimeError(f"Failed to set voltage to {value}!")

    @handle_device_errors
    @requires_connection
    @timeout_decorator.timeout(10, timeout_exception=ArmingTimeoutError)
    def arm(self) -> None:
        """Arm the device for EMFI output.

        Raises:
            ArmingTimeoutError: If arming does not complete within timeout.
            RuntimeError: On device fault or failure to arm.
        """
        state = self.cs.state

        if state == "armed":
            # Force rearm to prevent timeout
            self.cs.armed = True

        elif state == "disarmed":
            # Always arm at min_voltage and then set the actual desired voltage
            # https://github.com/newaetech/ChipSHOUTER/issues/5
            self.cs.voltage = self._min_voltage
            self.cs.armed = True

        elif state == "fault":
            raise RuntimeError(
                f"Arming failed because of faults! "
                f"(current={self.cs.faults_current}, latched={self.cs.faults_latched})"
            )

        # Wait till CS is armed
        print("arming.", end="")  # TODO: proper logging instead of printing
        while self.cs.state != "armed":
            time.sleep(0.1)
            print(".", end="")
            sys.stdout.flush()
        print(f"{self.cs.state}")

        # Set actual desired voltage after arming
        self.cs.voltage = self.voltage
        time.sleep(0.1)

        if state != "armed":
            raise RuntimeError("Arming failed!")

    @handle_device_errors
    @requires_connection
    def disarm(self) -> None:
        """Disarm the EMFI output."""
        self.cs.pulse = False
        self.cs.armed = False

    @handle_device_errors
    @requires_connection
    def is_armed(self) -> bool:
        """Check if ChipSHOUTER is armed.

        Returns:
            bool: True if armed
        """
        return self.cs.armed

    @handle_device_errors
    @requires_connection
    @retry(wait=wait_fixed(5), stop=stop_after_attempt(3))
    def clear_faults(self) -> None:
        """Attempt to clear device faults.

        Repeatedly attempts to clear over-temperature faults, waiting for the device
        to cool if necessary. This can take some time if no active cooling is used

        Raises:
            RuntimeError: If faults persist after retries.
        """
        print(
            f"ChipShouter Faults: current={self.cs.faults_current}, "
            f"latched={self.cs.faults_latched}. Clearing..."
        )

        # Sometimes this passes but overtemp faults still cannot be cleared
        while self._temps_too_high():
            print("Temp too high, waiting...")
            time.sleep(10)

        # Try to clear overtemp fault for 5 minutes
        overtemp_clear_try = 1
        overtemp_clear_max_tries = 30

        current_faults = self.cs.faults_current or []
        while (
            "fault_overtemp" in current_faults
            and overtemp_clear_try < overtemp_clear_max_tries
        ):
            print(
                "Trying to clear ChipShouter overtemp fault "
                f"(try {overtemp_clear_try}/{overtemp_clear_max_tries})..."
            )
            self.cs.faults_current = 0
            time.sleep(10)
            overtemp_clear_try += 1

        # Clear faults (also non-overtemp faults)
        self.cs.faults_current = 0
        # Raise error if faults persist
        current = self.cs.faults_current
        if current:
            raise RuntimeError(f"Failed to clear faults: {current}!")

    # ---------------------------------------------------------------------------- #
    #                            Device-specific methods                           #
    # ---------------------------------------------------------------------------- #

    # Trigger polarity (hwtrig_mode)
    @property
    @handle_device_errors
    @requires_connection
    def hwtrig_mode(self) -> bool:
        """Hardware trigger polarity.

        Configure the hardware trigger (SMB connector) as active high or active low.
        When configured as active low, ensure the pin is externally driven high
        during operation to prevent false triggers.

        Returns:
            bool: Hardware trigger polarity (default: ``True``).
                * ``True`` → active-high
                * ``False`` → active-low
        """
        return self.cs.hwtrig_mode

    @hwtrig_mode.setter
    def hwtrig_mode(self, value: bool) -> None:
        """Set hardware trigger polarity."""
        self._hwtrig_mode = value

        if self.cs.hwtrig_mode != value:
            raise RuntimeError(f"Failed to set hwtrig_mode to {value}!")

    @property
    @handle_device_errors
    @requires_connection
    def hwtrig_term(self) -> bool:
        """Hardware trigger termination.

        Configures the hardware trigger (SMB connector) termination as either
        high-impedance or 50-ohm or leave the input high-impedance (≈1.8 kΩ).

        If the hardware trigger is unused, enabling termination (``True``) is
        recommended to reduce noise on the trigger input that may cause unintended
        glitches.

        Retuns:
            bool: Current termination mode.
                * ``True`` → 50-ohm termination to ground
                * ``False`` → High-impedance (≈1.8 kΩ)
        """
        return self.cs.hwtrig_term

    @hwtrig_term.setter
    @handle_device_errors
    @requires_connection
    def hwtrig_term(self, value: bool) -> None:
        """Set hardware trigger termination."""
        self._hwtrig_term = value

        if self.cs.hwtrig_term != value:
            raise RuntimeError(f"Failed to set hwtrig_term to {value}!")

    # ---------------------------------------------------------------------------- #
    #                               Private Helpers                                #
    # ---------------------------------------------------------------------------- #
    @handle_device_errors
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
                self.cs.temperature_diode,
                self.cs.temperature_mosfet,
                self.cs.temperature_xformer,
            ]
        )

    @handle_device_errors
    @requires_connection
    def _wait_for_safe(self, timeout: float = 1.0) -> bool:
        """Wait until the device reports trigger-safe, or timeout expires.

        Args:
            timeout (float): Seconds.

        Returns:
            bool: True if safe, False if timeout reached.
        """
        deadline = time.time() + timeout
        while not self.cs.trigger_safe and time.time() < deadline:
            time.sleep(0.1)
        return self.cs.trigger_safe
