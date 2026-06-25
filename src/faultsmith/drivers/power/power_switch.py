from abc import ABC, abstractmethod


class PowerSwitch(ABC):
    """Abstract base class for power switches."""

    @property
    @abstractmethod
    def is_on(self) -> bool | None:
        """Check if the power switch is on.

        Returns:
            bool: True if the power switch is on, False otherwise.
            None: If the power switch does not support getting the state.
        """
        pass

    @is_on.setter
    def is_on(self, value: bool) -> None:
        pass

    def power_on(self) -> None:
        """Turn the power switch on."""
        self.is_on = True

    def power_off(self) -> None:
        """Turn the power switch off."""
        self.is_on = False
