import time
from abc import ABC, abstractmethod
from typing import Optional


class DigitalOutput(ABC):
    @abstractmethod
    def write(self, value: bool) -> None:
        pass

    def is_on(self) -> bool:
        raise NotImplementedError(
            "DigitalOutput does not support reading the pin state"
        )


class TargetResetter(ABC):
    """Abstraction for a target reset signal."""

    def __init__(self, inverted: bool = True) -> None:
        """Args:
        inverted (bool): Whether the reset signal is inverted.
            If True, :meth:`hold_reset` will write False to the pin and
            :meth:`release_reset` will write True to the pin.
        """
        self.inverted = inverted

    @abstractmethod
    def hold_reset(self) -> None:
        pass

    @abstractmethod
    def release_reset(self) -> None:
        pass

    def reset(self, hold_time: float = 0.2) -> None:
        """Reset the target device by holding the reset line for a specified duration.

        This default implementation might not be accurate on some devices. Because the
        duration is waited in software on the host, the actual time the reset line is
        held might be longer or shorter depending on the device's response time.

        Args:
            hold_time (float): Duration in seconds to hold the reset line.
                Defaults to 0.2 seconds.
        """
        self.hold_reset()
        time.sleep(hold_time)
        self.release_reset()


class GPIOTargetResetter(TargetResetter, DigitalOutput):
    """Abstraction for a target reset signal."""

    def __init__(
        self, digital_output: Optional[DigitalOutput] = None, inverted: bool = True
    ) -> None:
        """Args:
        digital_output (DigitalOutput): The digital output to use for the reset signal.
        inverted (bool): Whether the reset signal is inverted.
            If True, :meth:`hold_reset` will write False to the pin and
            :meth:`release_reset` will write True to the pin.
        """
        self.inverted = inverted
        self._output = digital_output

    def hold_reset(self) -> None:
        if self.inverted:
            self._output.write(False)
        else:
            self.write(True)

    def release_reset(self) -> None:
        if self.inverted:
            self.write(True)
        else:
            self.write(False)

    def reset(self, hold_time: float = 0.2) -> None:
        """Reset the target device by holding the reset line for a specified
        duration and then releasing it.

        Args:
            hold_time (float): Duration in seconds to hold the reset line.
                Defaults to 0.2 seconds.
        """
        self.hold_reset()
        time.sleep(hold_time)
        self.release_reset()
