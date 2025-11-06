"""Drivers for EM fault injection (EMFI)."""

from abc import ABC, abstractmethod


class EMFI_Injector(ABC):
    """Abstract base class for EM fault injection hardware drivers.

    Concrete implementations should provide a hardware-specific interface to
    arm and disarm the injector and to control the output voltage.

    Properties:
        voltage_range (int): asdf
    """

    def __init__(self):
        """Initialize the base injector.

        Concrete subclasses may extend this to initialize hardware state,
        open device handles, or configure default parameters.
        """
        super().__init__()

    @property
    @abstractmethod
    def voltage_range(self) -> tuple[int, int]:
        """Minimum and maximum voltage the device can glitch at."""
        pass

    @property
    @abstractmethod
    def voltage(self) -> int:
        """Get the configured output voltage of the injector.

        Returns:
            int: The voltage (V) the capacitors will charge to when arming.
        """
        pass

    @voltage.setter
    @abstractmethod
    def voltage(self, value: int):
        """Set the output voltage of the injector.

        Args:
            value (int): The target voltage to set on the injector. The unit
                and valid range are hardware-specific and should be documented
                by the concrete implementation.

        Raises:
            ValueError: If `value` is out of the valid range for the hardware.
        """
        pass

    @abstractmethod
    def arm(self):
        """Prepare the injector to fire a pulse.

        This method should put the hardware in a ready state such that a
        subsequent trigger (hardware or software) will cause a single
        injection event.

        Raises:
            RuntimeError: If the hardware cannot be armed (for example, because
                voltage is out of range or a safety interlock is active).
        """
        pass

    @abstractmethod
    def disarm(self):
        """Disable the firing mechanism and put the injector into a safe state.

        This method should ensure the injector cannot fire until `arm()` is
        called again.

        Raises:
            RuntimeError: If the hardware cannot be disarmed for some reason.
        """
        pass
