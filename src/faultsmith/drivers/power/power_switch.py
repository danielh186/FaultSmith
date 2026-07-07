# Copyright (c) 2026 Daniel Hahn, All Rights Reserved
"""Abstract interface for power switch devices.

This module defines the :class:`PowerSwitch` abstract base class.
Other power control drivers, such as the USB-based
:class:`~faultsmith.drivers.power.usb_power.USBPower`, inherit from this
class to present a uniform API for power control.
"""

__doc_title__ = "Power Switch"

import time
from abc import ABC, abstractmethod


class PowerSwitch(ABC):
    """Abstract base class for controllable power switches.

    This class serves as the abstract base class for power switches. It provides
    common high-level operations like power cycling and a unified property
    :meth:`is_on` to check or set the power state.

    Subclasses must implement :meth:`power_on`, :meth:`power_off`, and the
    :meth:`is_on` getter property.
    """

    @abstractmethod
    def power_on(self) -> None:
        """Turn the power switch on."""
        pass

    @abstractmethod
    def power_off(self) -> None:
        """Turn the power switch off."""
        pass

    def power_cycle(self, delay: float = 1.0) -> None:
        """Cycle the power by turning it off and then on.

        Args:
            delay: The time to wait in seconds before turning the power back on.
                Defaults to 1.0.
        """
        self.power_off()
        time.sleep(delay)
        self.power_on()

    @property
    @abstractmethod
    def is_on(self) -> bool | None:
        """The current power state of the switch.

        Returns:
            True if the power is currently on, False if it is off.
            None if the state cannot be determined or queried.
        """
        pass

    @is_on.setter
    def is_on(self, value: bool) -> None:
        if value:
            self.power_on()
        else:
            self.power_off()
