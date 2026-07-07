# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class for EM fault injection (EMFI) devices.

This module provides the base interface for all Electromagnetic Fault Injection
(EMFI) devices in the FaultSmith framework. By inheriting from the
:class:`EMFI_Injector` base class, developers can seamlessly integrate new
EMFI hardware. The base class enforces a uniform interface for arming,
disarming, and controlling the output voltage of the injector.

If configurable pulse polarity is supported, inherit from :class:`PulsePolarityMixin`.
Place it *before* :class:`EMFI_Injector` in the inheritance list for correct
method resolution order (MRO).
e.g.: ``class MyDevice(PulsePolarityMixin, EMFI_Injector)``

Examples:
    A basic EMFI injector implementation that does not support configurable
    polarity:

    .. code-block:: python

        from faultsmith.devices.abstract.device_base import Device
        from faultsmith.drivers.fault_injectors.emfi import EMFI_Injector

        class MyBasicInjector(Device, EMFI_Injector):
            def arm(self) -> None:
                pass
            def disarm(self) -> None:
                pass
            @property
            def is_armed(self) -> bool:
                return False
            @property
            def voltage_range(self) -> tuple[float | int, float | int]:
                return 0, 100
            @property
            def voltage(self) -> int | float:
                return 0
            @voltage.setter
            def voltage(self, value: int | float) -> None:
                pass
            @property
            def pulse_polarity(self) -> int:
                return 0

    An advanced EMFI injector that supports pulse polarity configuration:

    .. code-block:: python

        from faultsmith.devices.abstract.device_base import Device
        from faultsmith.drivers.fault_injectors.emfi import (
            EMFI_Injector,
            PulsePolarityMixin,
        )

        class MyAdvancedInjector(Device, PulsePolarityMixin, EMFI_Injector):
            # ... implement EMFI_Injector methods ...
            @property
            def pulse_polarity(self) -> int:
                return 0
            @pulse_polarity.setter
            def pulse_polarity(self, value: int) -> None:
                pass

For real-world reference implementations, see:
    * :class:`~faultsmith.devices.chipshouter.ChipShouter` (Basic EMFI)
    * :class:`~faultsmith.devices.langer_bps_204.LangerBPS204` (With Polarity Mixin)
"""

__doc_title__ = "EMFI"

from abc import ABC, abstractmethod


class EMFI_Injector(ABC):
    """Abstract base class for EM fault injection devices.

    Concrete implementations should provide a hardware-specific interface to
    arm and disarm the injector and to control the output voltage.
    """

    @abstractmethod
    def arm(self) -> None:
        """Prepare the injector to fire a pulse.

        Put the hardware in a ready state such that a subsequent trigger
        (hardware or software) will cause a single injection event.
        """
        pass

    @abstractmethod
    def disarm(self) -> None:
        """Disable the firing mechanism and put the injector into a safe state.

        Ensure the injector cannot fire until :meth:`arm` is called again.
        """
        pass

    @property
    @abstractmethod
    def is_armed(self) -> bool:
        """The current armed state of the firing mechanism.

        Returns:
            True if firing mechanism is armed, False otherwise.
        """
        pass

    @property
    @abstractmethod
    def voltage_range(self) -> tuple[float | int, float | int]:
        """The minimum and maximum voltage the device can glitch at.

        Returns:
            A tuple containing the minimum and maximum voltage.
        """
        pass

    @property
    @abstractmethod
    def voltage(self) -> int | float:
        """The voltage setpoint (V) for EMFI output.

        Returns:
            The current voltage setpoint.
        """
        pass

    @voltage.setter
    @abstractmethod
    def voltage(self, value: int | float) -> None:
        pass

    @property
    @abstractmethod
    def pulse_polarity(self) -> int:
        """The default fixed polarity of the pulses the injector generates.

        Returns:
            The polarity of the pulses. 0 for positive, 1 for negative.
        """
        pass


class PulsePolarityMixin(EMFI_Injector):
    """Mixin for EMFI injectors that support configuring pulse polarity."""

    @property
    @abstractmethod
    def pulse_polarity(self) -> int:
        """The polarity of the pulses the injector will generate.

        Returns:
            The polarity of the pulses. 0 for positive, 1 for negative.
        """
        pass

    @pulse_polarity.setter
    @abstractmethod
    def pulse_polarity(self, value: int) -> None:
        pass
