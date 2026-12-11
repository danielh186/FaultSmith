# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and mixins for EM fault injection (EMFI) devices.

This module defines :class:`EMFIInjector`, the common interface for
Electromagnetic Fault Injection (EMFI) devices in FaultSmith. It standardizes
arming, disarming, hardware capability discovery via
:class:`EMFIInjectorCapabilities`, voltage configuration with bounds
enforcement, and pulse polarity reporting via :class:`PulsePolarity`.

Devices that support configuring pulse polarity at runtime should additionally
inherit from :class:`PulsePolarityMixin`, placing it *before*
:class:`EMFIInjector` in the base class list so its read/write property
overrides the base class's read-only property:

.. code-block:: python

    from typing import override

    from faultsmith.devices.abstract import Device
    from faultsmith.drivers.fault_injectors import (
        EMFIInjector,
        EMFIInjectorCapabilities,
        PulsePolarity,
        PulsePolarityMixin,
    )


    class ExampleEMFIInjector(Device, PulsePolarityMixin, EMFIInjector):
        def __init__(self) -> None:
            super().__init__(id="example-emfi")
            self._armed = False
            self._voltage = 100.0
            self._polarity = PulsePolarity.POSITIVE

        @override
        def connect(self) -> None:
            pass

        @override
        def disconnect(self) -> None:
            self.disarm()

        @property
        @override
        def is_connected(self) -> bool:
            return True

        @override
        def arm(self) -> None:
            self._armed = True

        @override
        def disarm(self) -> None:
            self._armed = False

        @property
        @override
        def is_armed(self) -> bool:
            return self._armed

        @property
        @override
        def capabilities(self) -> EMFIInjectorCapabilities:
            return EMFIInjectorCapabilities(
                min_voltage=50.0,
                max_voltage=500.0,
                supported_polarities=(
                    PulsePolarity.POSITIVE,
                    PulsePolarity.NEGATIVE,
                ),
            )

        @override
        def _get_voltage(self) -> float:
            return self._voltage

        @override
        def _set_voltage(self, value: float) -> None:
            self._voltage = value

        @override
        def _get_pulse_polarity(self) -> PulsePolarity:
            return self._polarity

        @override
        def _set_pulse_polarity(self, value: PulsePolarity) -> None:
            self._polarity = value
"""

from __future__ import annotations

__doc_title__ = "EMFI"

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import override

from faultsmith.core import validate_finite_real, validate_non_negative_finite


class PulsePolarity(StrEnum):
    """Output pulse polarity of an EMFI injector."""

    #: Positive output pulse polarity.
    POSITIVE = "positive"
    #: Negative output pulse polarity.
    NEGATIVE = "negative"


@dataclass(frozen=True)
class EMFIInjectorCapabilities:
    """Frozen hardware capabilities and physical limits of an EMFI injector."""

    #: Minimum supported output voltage in volts (finite, >= 0).
    min_voltage: float

    #: Maximum supported output voltage in volts (finite, > ``min_voltage``).
    max_voltage: float

    #: Supported output pulse polarities (non-empty tuple).
    supported_polarities: tuple[PulsePolarity, ...] = (PulsePolarity.POSITIVE,)

    #: Output voltage step resolution in volts (finite, > 0), or ``None`` if continuous.
    voltage_step: float | None = None

    def __post_init__(self) -> None:
        """Validate voltage bounds, step resolution, and supported polarities."""
        for field_name in ("min_voltage", "max_voltage"):
            validate_non_negative_finite(getattr(self, field_name), field_name)
        if self.min_voltage >= self.max_voltage:
            raise ValueError(
                f"min_voltage ({self.min_voltage}) must be < "
                f"max_voltage ({self.max_voltage})."
            )
        if self.voltage_step is not None:
            if isinstance(self.voltage_step, bool) or not isinstance(
                self.voltage_step, (int, float)
            ):
                raise TypeError(
                    "voltage_step must be a real number or None, "
                    f"got {type(self.voltage_step).__name__}."
                )
            if not math.isfinite(self.voltage_step) or self.voltage_step <= 0:
                raise ValueError(
                    "voltage_step must be a finite positive number, "
                    f"got {self.voltage_step!r}."
                )
            if self.voltage_step > self.max_voltage - self.min_voltage:
                raise ValueError(
                    f"voltage_step ({self.voltage_step}) must not exceed voltage "
                    f"span ({self.max_voltage - self.min_voltage})."
                )
        if not isinstance(self.supported_polarities, tuple):
            raise TypeError(
                "supported_polarities must be a tuple, "
                f"got {type(self.supported_polarities).__name__}."
            )
        if len(self.supported_polarities) == 0:
            raise ValueError("supported_polarities must not be empty.")
        for polarity in self.supported_polarities:
            if not isinstance(polarity, PulsePolarity):
                raise TypeError(
                    "Each entry in supported_polarities must be a PulsePolarity "
                    f"enum member, got {polarity!r}."
                )


class EMFIInjector(ABC):
    """Abstract base class for EM fault injection devices.

    Concrete implementations report their limits via :attr:`capabilities` and
    provide hardware-specific control for arming, disarming, and configuring
    output voltage via :meth:`_get_voltage` and :meth:`_set_voltage`. The
    public :attr:`voltage` property enforces type, finiteness, and
    :attr:`capabilities` voltage bounds before delegating to
    :meth:`_set_voltage`.
    """

    @abstractmethod
    def arm(self) -> None:
        """Prepare the injector to fire a pulse.

        Put the hardware in a ready state so that a subsequent hardware or
        software trigger causes an injection event.
        """

    @abstractmethod
    def disarm(self) -> None:
        """Disable the firing mechanism and place the injector in a safe state.

        Ensure the injector cannot fire until :meth:`arm` is called again.
        Calling :meth:`disarm` when already disarmed must be safe and
        idempotent.
        """

    @property
    @abstractmethod
    def is_armed(self) -> bool:
        """Whether the firing mechanism is currently armed (read-only).

        Returns:
            True if the firing mechanism is armed, False otherwise.
        """

    @property
    @abstractmethod
    def capabilities(self) -> EMFIInjectorCapabilities:
        """Hardware capabilities and limits of this EMFI injector (read-only).

        Returns:
            A frozen :class:`EMFIInjectorCapabilities` instance.
        """

    @property
    def voltage(self) -> float:
        """Output voltage setpoint in volts.

        Setting this property validates that the value is a finite real number
        within :attr:`capabilities` voltage bounds before calling
        :meth:`_set_voltage`.

        Returns:
            The current voltage setpoint in volts.

        Raises:
            TypeError: If the assigned value is a ``bool`` or not a real number.
            ValueError: If the assigned value is non-finite or outside
                ``[capabilities.min_voltage, capabilities.max_voltage]``.
        """
        return self._get_voltage()

    @voltage.setter
    def voltage(self, value: float) -> None:
        validate_finite_real(value, "voltage", allow_negative=True)

        caps = self.capabilities
        if value < caps.min_voltage or value > caps.max_voltage:
            raise ValueError(
                f"Voltage {value} V is outside valid range "
                f"[{caps.min_voltage}, {caps.max_voltage}] V."
            )
        self._set_voltage(float(value))

    @abstractmethod
    def _get_voltage(self) -> float:
        """Read the current output voltage setpoint from hardware.

        Returns:
            The current voltage setpoint in volts.
        """

    @abstractmethod
    def _set_voltage(self, value: float) -> None:
        """Write a validated output voltage setpoint to hardware.

        Args:
            value: Validated voltage setpoint in volts within
                ``[capabilities.min_voltage, capabilities.max_voltage]``.
        """

    @property
    @abstractmethod
    def pulse_polarity(self) -> PulsePolarity:
        """Output pulse polarity of the injector.

        Returns:
            The active :class:`PulsePolarity`.
        """


class PulsePolarityMixin(EMFIInjector):
    """Mixin for EMFI injectors that support configuring pulse polarity.

    Inherit from this mixin *before* :class:`EMFIInjector` in the base class
    list and implement :meth:`_get_pulse_polarity` and
    :meth:`_set_pulse_polarity`.
    """

    @property
    @override
    def pulse_polarity(self) -> PulsePolarity:
        """Output pulse polarity of the injector.

        Returns:
            The active :class:`PulsePolarity`.

        Raises:
            TypeError: If the assigned value is not a :class:`PulsePolarity`
                enum member.
            ValueError: If the assigned polarity is not in
                :attr:`capabilities.supported_polarities`.
        """
        return self._get_pulse_polarity()

    @pulse_polarity.setter
    def pulse_polarity(self, value: PulsePolarity) -> None:
        if not isinstance(value, PulsePolarity):
            raise TypeError(
                "pulse_polarity must be a PulsePolarity enum member, "
                f"got {type(value).__name__}."
            )
        supported = self.capabilities.supported_polarities
        if value not in supported:
            raise ValueError(
                f"Pulse polarity {value!r} is not supported by this hardware. "
                f"Supported polarities: {list(supported)}"
            )
        self._set_pulse_polarity(value)

    @abstractmethod
    def _get_pulse_polarity(self) -> PulsePolarity:
        """Read the current pulse polarity from hardware.

        Returns:
            The active :class:`PulsePolarity`.
        """

    @abstractmethod
    def _set_pulse_polarity(self, value: PulsePolarity) -> None:
        """Write a validated pulse polarity to hardware.

        Args:
            value: Validated :class:`PulsePolarity` to apply.
        """
