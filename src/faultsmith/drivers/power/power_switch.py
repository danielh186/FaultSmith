# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract interface for controllable power switches.

This module defines :class:`PowerSwitch`, the common interface implemented by
power control drivers such as :class:`~faultsmith.drivers.power.usb_power.USBPower`,
:class:`GuardedPowerSwitch` for wrapping a switch with device safety hooks, and
:class:`PowerControlError` for backend and hardware failures.

Keeping ``device.power`` as a uniform :class:`PowerSwitch` attribute across all
devices—wrapping the underlying switch in :class:`GuardedPowerSwitch` whenever
a device needs a shutdown or startup sequence (such as disarming high voltage
before cutting power)—gives callers one consistent API without bypassing safety:

.. code-block:: python

    from faultsmith.devices.abstract import Device
    from faultsmith.drivers.misc.usb_utils import USBPort
    from faultsmith.drivers.power import GuardedPowerSwitch, PowerSwitch, USBPower


    class SafeHVDevice(Device):
        def __init__(
            self, port: USBPort, *, power: PowerSwitch | None = None
        ) -> None:
            super().__init__(id=port.name)
            self.power: PowerSwitch = GuardedPowerSwitch(
                power or USBPower(port),
                before_off=self._prepare_power_off,
            )

        def _prepare_power_off(self) -> None:
            if self.is_connected:
                self.disarm()
                self.disconnect()


    # Usage:
    port = USBPort.find(vendor_id="0403", product_id="6001")
    with SafeHVDevice(port) as dev:
        dev.power.power_cycle(delay=1.0)

Call graph for ``dev.power.power_cycle(delay=1.0)``:

.. code-block:: text

    PowerSwitch.power_cycle(delay=1.0)
    ├── GuardedPowerSwitch.power_off()
    │   ├── SafeHVDevice._prepare_power_off()
    │   │   ├── SafeHVDevice.disarm()
    │   │   └── SafeHVDevice.disconnect()
    │   └── USBPower.power_off()          # uhubctl -l <hub> -p <port> -a off
    ├── time.sleep(1.0)
    └── GuardedPowerSwitch.power_on()
        └── USBPower.power_on()           # uhubctl -l <hub> -p <port> -a on
"""

from __future__ import annotations

__doc_title__ = "Power Switch"

import math
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import override


class PowerControlError(OSError):
    """Raised when a power control operation fails or the backend is unavailable."""


class PowerSwitch(ABC):
    """Abstract base class for controllable power switches.

    Subclasses must implement :meth:`power_on`, :meth:`power_off`, and the
    read-only :attr:`is_powered` property. :meth:`power_cycle` is provided in
    terms of :meth:`power_off` and :meth:`power_on`.
    """

    @abstractmethod
    def power_on(self) -> None:
        """Turn the power switch on.

        Raises:
            PowerControlError: If the power switch cannot be turned on.
        """

    @abstractmethod
    def power_off(self) -> None:
        """Turn the power switch off.

        Raises:
            PowerControlError: If the power switch cannot be turned off.
        """

    def power_cycle(self, delay: float = 1.0) -> None:
        """Cycle power by turning it off, waiting ``delay`` seconds, and turning it on.

        Args:
            delay: Time in seconds to wait while powered off before turning
                power back on. Must be finite and non-negative. Defaults to
                ``1.0``.

        Raises:
            ValueError: If ``delay`` is negative or not finite.
            PowerControlError: If turning power off or back on fails.
        """
        if not math.isfinite(delay) or delay < 0:
            raise ValueError(
                f"delay must be a finite non-negative number, got {delay!r}."
            )
        self.power_off()
        if delay > 0:
            time.sleep(delay)
        self.power_on()

    @property
    @abstractmethod
    def is_powered(self) -> bool | None:
        """Whether the switch is currently supplying power.

        Returns ``True`` if powered on, ``False`` if powered off, or ``None``
        if the state cannot be determined.
        """


class GuardedPowerSwitch(PowerSwitch):
    """Wrap a :class:`PowerSwitch` with optional before/after lifecycle hooks.

    Use this to keep a uniform ``device.power`` interface while enforcing
    device-specific safety or connection steps (such as disarming and
    disconnecting before cutting power). If a ``before_*`` hook raises, the
    underlying switch operation is aborted; if the switch operation raises, the
    corresponding ``after_*`` hook is not called.
    """

    #: Underlying power switch controlled by this wrapper.
    _switch: PowerSwitch

    #: Optional callback invoked before ``power_off()``.
    _before_off: Callable[[], None] | None

    #: Optional callback invoked after ``power_off()`` succeeds.
    _after_off: Callable[[], None] | None

    #: Optional callback invoked before ``power_on()``.
    _before_on: Callable[[], None] | None

    #: Optional callback invoked after ``power_on()`` succeeds.
    _after_on: Callable[[], None] | None

    def __init__(
        self,
        switch: PowerSwitch,
        *,
        before_off: Callable[[], None] | None = None,
        after_off: Callable[[], None] | None = None,
        before_on: Callable[[], None] | None = None,
        after_on: Callable[[], None] | None = None,
    ) -> None:
        """Initialize a guarded wrapper around ``switch``.

        Args:
            switch: Underlying :class:`PowerSwitch` to delegate to.
            before_off: Optional zero-argument hook run before turning power
                off. Defaults to ``None``.
            after_off: Optional zero-argument hook run after turning power off
                succeeds. Defaults to ``None``.
            before_on: Optional zero-argument hook run before turning power on.
                Defaults to ``None``.
            after_on: Optional zero-argument hook run after turning power on
                succeeds. Defaults to ``None``.
        """
        self._switch = switch
        self._before_off = before_off
        self._after_off = after_off
        self._before_on = before_on
        self._after_on = after_on

    @property
    def wrapped(self) -> PowerSwitch:
        """Underlying :class:`PowerSwitch` instance."""
        return self._switch

    @override
    def power_on(self) -> None:
        """Run ``before_on``, power on :attr:`wrapped`, then run ``after_on``."""
        if self._before_on is not None:
            self._before_on()
        self._switch.power_on()
        if self._after_on is not None:
            self._after_on()

    @override
    def power_off(self) -> None:
        """Run ``before_off``, power off :attr:`wrapped`, then run ``after_off``."""
        if self._before_off is not None:
            self._before_off()
        self._switch.power_off()
        if self._after_off is not None:
            self._after_off()

    @property
    @override
    def is_powered(self) -> bool | None:
        """Whether :attr:`wrapped` is currently supplying power."""
        return self._switch.is_powered


__all__ = [
    "GuardedPowerSwitch",
    "PowerControlError",
    "PowerSwitch",
]
