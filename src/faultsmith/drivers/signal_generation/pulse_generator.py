# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and capability mixins for pulse generator drivers.

This module defines a capability-based interface for pulse generating hardware.
Because different instruments expose different levels of runtime adjustability,
the interface separates read-only inspection on :class:`PulseGenerator` from
opt-in setter mixins that validate values against
:attr:`~PulseGenerator.capabilities`.

Capabilities Discovery
----------------------
Every pulse generator exposes its hardware limits through the read-only
:attr:`~PulseGenerator.capabilities` property, returning a frozen
:class:`PulseGeneratorCapabilities` instance describing supported widths,
pulse counts, delays, and trigger modes.

Interface Architecture & Mixins
-------------------------------
1. **Read-Only Base Properties**: :class:`PulseGenerator` defines abstract
   read-only properties (:attr:`~PulseGenerator.pulse_width`,
   :attr:`~PulseGenerator.num_pulses`, :attr:`~PulseGenerator.pulse_distance`,
   :attr:`~PulseGenerator.trigger_delay`, :attr:`~PulseGenerator.trigger_mode`)
   so callers can always query active parameters even when fixed by hardware.
2. **Setter Mixins**: Drivers with runtime-configurable parameters inherit the
   matching mixin(s) *before* :class:`PulseGenerator` in the base class list so
   the read/write properties override the base read-only properties:

   * :class:`MutablePulseWidthMixin` — enables setting :attr:`pulse_width`.
   * :class:`MultiplePulsesMixin` — enables setting :attr:`num_pulses` and
     :attr:`pulse_distance`.
   * :class:`TriggerDelayMixin` — enables setting :attr:`trigger_delay`.
   * :class:`TriggerModeMixin` — enables setting :attr:`trigger_mode`.

   Each mixin validates inputs against :attr:`~PulseGenerator.capabilities`
   before delegating hardware I/O to private abstract ``_get_*`` / ``_set_*``
   methods.

Examples:
    .. code-block:: python

        from typing import override

        from faultsmith.drivers.signal_generation import (
            Continuous,
            EdgeTrigger,
            PulseGenerator,
            PulseGeneratorCapabilities,
            RisingEdgeTrigger,
            TriggerDelayMixin,
            TriggerMode,
            TriggerModeMixin,
            TriggerModeSpec,
        )


        class CustomPulseGenerator(TriggerDelayMixin, TriggerModeMixin, PulseGenerator):
            def __init__(self) -> None:
                self._armed = False
                self._delay = 0.0
                self._mode: TriggerMode = RisingEdgeTrigger()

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
            def capabilities(self) -> PulseGeneratorCapabilities:
                return PulseGeneratorCapabilities(
                    min_pulse_width=10.0,
                    max_pulse_width=10.0,
                    min_trigger_delay=0.0,
                    max_trigger_delay=1000.0,
                    trigger_delay_resolution=1.0,
                    supported_trigger_modes=(
                        RisingEdgeTrigger,
                        TriggerModeSpec(EdgeTrigger, {"slope": "rising"}),
                        TriggerModeSpec(
                            Continuous,
                            {"frequency": lambda f: 0.1 <= f <= 500.0},
                        ),
                    ),
                )

            @property
            @override
            def pulse_width(self) -> float:
                return 10.0

            @property
            @override
            def num_pulses(self) -> int:
                return 1

            @property
            @override
            def pulse_distance(self) -> float:
                return 0.0

            @override
            def _get_trigger_delay(self) -> float:
                return self._delay

            @override
            def _set_trigger_delay(self, value: float) -> None:
                self._delay = value

            @override
            def _get_trigger_mode(self) -> TriggerMode:
                return self._mode

            @override
            def _set_trigger_mode(self, value: TriggerMode) -> None:
                self._mode = value
"""

from __future__ import annotations

__doc_title__ = "Pulse Generator"

import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import override

from .trigger_modes import TriggerMode, TriggerModeSpec

type TriggerModeMatcher = type[TriggerMode] | TriggerMode | TriggerModeSpec


def _validate_non_negative_finite(value: object, *, name: str) -> None:
    """Validate that a capability bound/resolution is a finite non-negative number.

    Args:
        value: Value to validate.
        name: Field name for error messages.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int``/``float``.
        ValueError: If ``value`` is negative or not finite.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number, got {type(value).__name__}.")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number, got {value!r}.")


def _validate_real_in_bounds(
    value: object, *, name: str, min_value: float, max_value: float
) -> float:
    """Validate that ``value`` is a finite real number in ``[min_value, max_value]``.

    Args:
        value: Candidate parameter value.
        name: Human-readable parameter name for error messages.
        min_value: Inclusive lower bound.
        max_value: Inclusive upper bound.

    Returns:
        The validated value converted to ``float``.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int``/``float``.
        ValueError: If ``value`` is not finite or outside the allowed bounds.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number, got {type(value).__name__}.")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}.")
    if value < min_value or value > max_value:
        raise ValueError(f"{name} {value} is out of bounds [{min_value}, {max_value}].")
    return float(value)


def _validate_scalar_or_sequence(
    value: object,
    *,
    name: str,
    min_value: float,
    max_value: float,
    supports_individual: bool,
    expected_length: Callable[[], int],
) -> float | tuple[float, ...]:
    """Validate a scalar or sequence timing parameter against capability bounds.

    Args:
        value: Candidate scalar or sequence of timing values.
        name: Human-readable parameter name for error messages.
        min_value: Inclusive lower bound.
        max_value: Inclusive upper bound.
        supports_individual: Whether sequences of individual values are allowed.
        expected_length: Zero-argument callable returning the required sequence
            length (invoked only when ``value`` is a non-empty sequence).

    Returns:
        A validated ``float`` or ``tuple[float, ...]``.

    Raises:
        TypeError: If ``value`` (or any sequence element) is not a real number,
            or if a ``str``/``bytes`` is passed.
        ValueError: If a sequence is passed when ``supports_individual`` is
            False, if the sequence is empty or has the wrong length, or if any
            value is non-finite or outside ``[min_value, max_value]``.
    """
    if isinstance(value, (str, bytes, bytearray)):
        raise TypeError(
            f"{name} must be a real number or sequence of real numbers, "
            f"got {type(value).__name__}."
        )
    if isinstance(value, Sequence):
        if not supports_individual:
            raise ValueError(f"Device does not support setting individual {name}s.")
        if len(value) == 0:
            raise ValueError(f"{name} sequence must not be empty.")
        required = expected_length()
        if required == 0:
            raise ValueError(f"Individual {name}s require num_pulses >= 2.")
        if len(value) != required:
            raise ValueError(f"Expected {required} {name} value(s), got {len(value)}.")
        return tuple(
            _validate_real_in_bounds(
                item, name=name, min_value=min_value, max_value=max_value
            )
            for item in value
        )
    return _validate_real_in_bounds(
        value, name=name, min_value=min_value, max_value=max_value
    )


def _format_matcher(matcher: TriggerModeMatcher) -> str:
    """Format a trigger mode matcher for inclusion in error messages.

    Args:
        matcher: Class, exact instance, or :class:`TriggerModeSpec`.

    Returns:
        Human-readable representation of ``matcher``.
    """
    if isinstance(matcher, type):
        return matcher.__name__
    if isinstance(matcher, TriggerModeSpec):
        return matcher.describe()
    return repr(matcher)


@dataclass(frozen=True)
class PulseGeneratorCapabilities:
    """Frozen hardware capabilities and physical limits of a pulse generator.

    When a resolution field is greater than ``0.0``, concrete drivers are
    responsible for rounding requested timing values to the nearest supported
    hardware step, and getters return the resulting quantized hardware value.
    """

    #: Minimum supported pulse width in nanoseconds.
    min_pulse_width: float = 0.0

    #: Maximum supported pulse width in nanoseconds.
    max_pulse_width: float = 0.0

    #: Resolution step size of the pulse width in nanoseconds.
    pulse_width_resolution: float = 0.0

    #: True if the device allows setting different widths for individual pulses.
    supports_individual_pulse_widths: bool = False

    #: Maximum number of pulses that can be generated per trigger event (>= 1).
    max_num_pulses: int = 1

    #: Minimum supported distance between pulses in nanoseconds.
    min_pulse_distance: float = 0.0

    #: Maximum supported distance between pulses in nanoseconds.
    max_pulse_distance: float = 0.0

    #: Resolution step size of the pulse distance in nanoseconds.
    pulse_distance_resolution: float = 0.0

    #: True if the device allows setting different distances between individual pulses.
    supports_individual_pulse_distances: bool = False

    #: Minimum supported trigger delay in nanoseconds.
    min_trigger_delay: float = 0.0

    #: Maximum supported trigger delay in nanoseconds.
    max_trigger_delay: float = 0.0

    #: Resolution step size of the trigger delay in nanoseconds.
    trigger_delay_resolution: float = 0.0

    #: Supported trigger mode classes, instances, or :class:`TriggerModeSpec` rules.
    supported_trigger_modes: tuple[TriggerModeMatcher, ...] = ()

    def __post_init__(self) -> None:
        """Validate capability invariants and matcher entries."""
        for field_name in (
            "min_pulse_width",
            "max_pulse_width",
            "pulse_width_resolution",
            "min_pulse_distance",
            "max_pulse_distance",
            "pulse_distance_resolution",
            "min_trigger_delay",
            "max_trigger_delay",
            "trigger_delay_resolution",
        ):
            _validate_non_negative_finite(getattr(self, field_name), name=field_name)

        if self.min_pulse_width > self.max_pulse_width:
            raise ValueError(
                f"min_pulse_width ({self.min_pulse_width}) must be <= "
                f"max_pulse_width ({self.max_pulse_width})."
            )
        if self.min_pulse_distance > self.max_pulse_distance:
            raise ValueError(
                f"min_pulse_distance ({self.min_pulse_distance}) must be <= "
                f"max_pulse_distance ({self.max_pulse_distance})."
            )
        if self.min_trigger_delay > self.max_trigger_delay:
            raise ValueError(
                f"min_trigger_delay ({self.min_trigger_delay}) must be <= "
                f"max_trigger_delay ({self.max_trigger_delay})."
            )
        if isinstance(self.max_num_pulses, bool) or not isinstance(
            self.max_num_pulses, int
        ):
            raise TypeError(
                "max_num_pulses must be an int, "
                f"got {type(self.max_num_pulses).__name__}."
            )
        if self.max_num_pulses < 1:
            raise ValueError(
                f"max_num_pulses must be >= 1, got {self.max_num_pulses!r}."
            )
        if not isinstance(self.supported_trigger_modes, tuple):
            raise TypeError(
                "supported_trigger_modes must be a tuple, "
                f"got {type(self.supported_trigger_modes).__name__}."
            )
        for entry in self.supported_trigger_modes:
            is_valid_class = isinstance(entry, type) and issubclass(entry, TriggerMode)
            if not (
                is_valid_class or isinstance(entry, (TriggerMode, TriggerModeSpec))
            ):
                raise TypeError(
                    "Each entry in supported_trigger_modes must be a TriggerMode "
                    "subclass, TriggerMode instance, or TriggerModeSpec, "
                    f"got {entry!r}."
                )


class PulseGenerator(ABC):
    """Abstract base class for pulse generator hardware drivers.

    Concrete drivers subclass :class:`PulseGenerator`, report their hardware
    limits via :attr:`capabilities`, and optionally inherit capability mixins
    (:class:`MutablePulseWidthMixin`, :class:`MultiplePulsesMixin`,
    :class:`TriggerDelayMixin`, :class:`TriggerModeMixin`) to expose validated
    runtime setters.
    """

    @abstractmethod
    def arm(self) -> None:
        """Prepare the generator to fire on the next trigger event."""

    @abstractmethod
    def disarm(self) -> None:
        """Disable pulse generation and place the hardware in a safe state.

        Calling :meth:`disarm` when already disarmed must be safe and
        idempotent.
        """

    @property
    @abstractmethod
    def is_armed(self) -> bool:
        """Whether pulse generation is currently armed (read-only).

        Returns:
            True if armed, False otherwise.
        """

    @property
    @abstractmethod
    def capabilities(self) -> PulseGeneratorCapabilities:
        """Hardware capabilities and limits of this pulse generator (read-only).

        Returns:
            A frozen :class:`PulseGeneratorCapabilities` instance.
        """

    @property
    @abstractmethod
    def pulse_width(self) -> float | Sequence[float]:
        """Width(s) of the generated pulse(s) in nanoseconds.

        Returns:
            Pulse width in nanoseconds, or a sequence of widths when individual
            pulse widths are configured.
        """

    @property
    @abstractmethod
    def num_pulses(self) -> int:
        """Number of pulses generated per trigger event.

        Returns:
            The active pulse count.
        """

    @property
    @abstractmethod
    def pulse_distance(self) -> float | Sequence[float]:
        """Distance(s) between consecutive pulses in nanoseconds.

        Returns:
            Pulse distance in nanoseconds, or a sequence of distances when
            individual pulse distances are configured.
        """

    @property
    @abstractmethod
    def trigger_delay(self) -> float:
        """Delay between trigger input and the first pulse in nanoseconds.

        Returns:
            Trigger delay in nanoseconds.
        """

    @property
    @abstractmethod
    def trigger_mode(self) -> TriggerMode:
        """Active trigger mode configuration.

        Returns:
            The active :class:`TriggerMode` instance.
        """


class MutablePulseWidthMixin(PulseGenerator):
    """Mixin for pulse generators that support configuring :attr:`pulse_width`.

    Inherit *before* :class:`PulseGenerator` and implement
    :meth:`_get_pulse_width` and :meth:`_set_pulse_width`.
    """

    @property
    @override
    def pulse_width(self) -> float | Sequence[float]:
        """Width(s) of the generated pulse(s) in nanoseconds.

        Returns:
            Pulse width in nanoseconds, or a sequence of widths.

        Raises:
            TypeError: If the assigned value (or any element) is not a real
                number, or if a ``str``/``bytes`` is assigned.
            ValueError: If a sequence is assigned when individual pulse widths
                are unsupported, if the sequence is empty or does not match
                :attr:`num_pulses`, or if any width is non-finite or outside
                ``[min_pulse_width, max_pulse_width]``.
        """
        return self._get_pulse_width()

    @pulse_width.setter
    def pulse_width(self, value: float | Sequence[float]) -> None:
        caps = self.capabilities
        validated = _validate_scalar_or_sequence(
            value,
            name="pulse width",
            min_value=caps.min_pulse_width,
            max_value=caps.max_pulse_width,
            supports_individual=caps.supports_individual_pulse_widths,
            expected_length=lambda: self.num_pulses,
        )
        self._set_pulse_width(validated)

    @abstractmethod
    def _get_pulse_width(self) -> float | Sequence[float]:
        """Read the current pulse width(s) from hardware.

        Returns:
            Pulse width in nanoseconds, or a sequence of widths.
        """

    @abstractmethod
    def _set_pulse_width(self, value: float | tuple[float, ...]) -> None:
        """Write validated pulse width(s) in nanoseconds to hardware.

        Args:
            value: Validated pulse width or tuple of widths in nanoseconds.
        """


class MultiplePulsesMixin(PulseGenerator):
    """Mixin for pulse generators supporting multiple pulses per trigger event.

    Inherit *before* :class:`PulseGenerator` and implement
    :meth:`_get_num_pulses`, :meth:`_set_num_pulses`,
    :meth:`_get_pulse_distance`, and :meth:`_set_pulse_distance`.

    When configuring per-pulse sequences, set :attr:`num_pulses` first and then
    assign :attr:`pulse_width` (length ``num_pulses``) and
    :attr:`pulse_distance` (length ``num_pulses - 1``).
    """

    @property
    @override
    def num_pulses(self) -> int:
        """Number of pulses generated per trigger event.

        Returns:
            The active pulse count.

        Raises:
            TypeError: If the assigned value is a ``bool`` or not an ``int``.
            ValueError: If the assigned value is outside
                ``[1, capabilities.max_num_pulses]``.
        """
        return self._get_num_pulses()

    @num_pulses.setter
    def num_pulses(self, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"num_pulses must be an int, got {type(value).__name__}.")
        max_pulses = self.capabilities.max_num_pulses
        if value < 1 or value > max_pulses:
            raise ValueError(
                f"Number of pulses {value} is out of bounds [1, {max_pulses}]."
            )
        self._set_num_pulses(value)

    @property
    @override
    def pulse_distance(self) -> float | Sequence[float]:
        """Distance(s) between consecutive pulses in nanoseconds.

        Returns:
            Pulse distance in nanoseconds, or a sequence of distances.

        Raises:
            TypeError: If the assigned value (or any element) is not a real
                number, or if a ``str``/``bytes`` is assigned.
            ValueError: If a sequence is assigned when individual pulse
                distances are unsupported or :attr:`num_pulses` is ``1``, if
                the sequence is empty or does not have length
                ``num_pulses - 1``, or if any distance is non-finite or outside
                ``[min_pulse_distance, max_pulse_distance]``.
        """
        return self._get_pulse_distance()

    @pulse_distance.setter
    def pulse_distance(self, value: float | Sequence[float]) -> None:
        caps = self.capabilities
        validated = _validate_scalar_or_sequence(
            value,
            name="pulse distance",
            min_value=caps.min_pulse_distance,
            max_value=caps.max_pulse_distance,
            supports_individual=caps.supports_individual_pulse_distances,
            expected_length=lambda: self.num_pulses - 1,
        )
        self._set_pulse_distance(validated)

    @abstractmethod
    def _get_num_pulses(self) -> int:
        """Read the current pulse count from hardware.

        Returns:
            The active pulse count.
        """

    @abstractmethod
    def _set_num_pulses(self, value: int) -> None:
        """Write a validated pulse count to hardware.

        Drivers that support individual pulse widths or distances must reset,
        adapt, or reject any stored per-pulse sequences that no longer match
        ``value``.

        Args:
            value: Validated pulse count in ``[1, capabilities.max_num_pulses]``.
        """

    @abstractmethod
    def _get_pulse_distance(self) -> float | Sequence[float]:
        """Read the current pulse distance(s) from hardware.

        Returns:
            Pulse distance in nanoseconds, or a sequence of distances.
        """

    @abstractmethod
    def _set_pulse_distance(self, value: float | tuple[float, ...]) -> None:
        """Write validated pulse distance(s) in nanoseconds to hardware.

        Args:
            value: Validated pulse distance or tuple of distances in nanoseconds.
        """


class TriggerDelayMixin(PulseGenerator):
    """Mixin for pulse generators that support configuring :attr:`trigger_delay`.

    Inherit *before* :class:`PulseGenerator` and implement
    :meth:`_get_trigger_delay` and :meth:`_set_trigger_delay`.
    """

    @property
    @override
    def trigger_delay(self) -> float:
        """Delay between trigger input and the first pulse in nanoseconds.

        Returns:
            Trigger delay in nanoseconds.

        Raises:
            TypeError: If the assigned value is a ``bool`` or not a real number.
            ValueError: If the assigned value is non-finite or outside
                ``[min_trigger_delay, max_trigger_delay]``.
        """
        return self._get_trigger_delay()

    @trigger_delay.setter
    def trigger_delay(self, value: float) -> None:
        caps = self.capabilities
        validated = _validate_real_in_bounds(
            value,
            name="trigger delay",
            min_value=caps.min_trigger_delay,
            max_value=caps.max_trigger_delay,
        )
        self._set_trigger_delay(validated)

    @abstractmethod
    def _get_trigger_delay(self) -> float:
        """Read the current trigger delay in nanoseconds from hardware.

        Returns:
            Trigger delay in nanoseconds.
        """

    @abstractmethod
    def _set_trigger_delay(self, value: float) -> None:
        """Write a validated trigger delay in nanoseconds to hardware.

        Args:
            value: Validated trigger delay in nanoseconds.
        """


class TriggerModeMixin(PulseGenerator):
    """Mixin for pulse generators that support configuring :attr:`trigger_mode`.

    Inherit *before* :class:`PulseGenerator` and implement
    :meth:`_get_trigger_mode` and :meth:`_set_trigger_mode`.
    """

    @property
    @override
    def trigger_mode(self) -> TriggerMode:
        """Active trigger mode configuration.

        Returns:
            The active :class:`TriggerMode` instance.

        Raises:
            TypeError: If the assigned value is a :class:`TriggerMode` class or
                not a :class:`TriggerMode` instance.
            ValueError: If the assigned mode is not permitted by
                :attr:`capabilities`.
        """
        return self._get_trigger_mode()

    @trigger_mode.setter
    def trigger_mode(self, value: TriggerMode) -> None:
        if isinstance(value, type) and issubclass(value, TriggerMode):
            raise TypeError(
                "trigger_mode requires a TriggerMode instance "
                f"(e.g., {value.__name__}(...)), not the class itself."
            )
        if not isinstance(value, TriggerMode):
            raise TypeError(
                "trigger_mode must be a TriggerMode instance, "
                f"got {type(value).__name__}."
            )
        self._validate_trigger_mode(value)
        self._set_trigger_mode(value)

    def _validate_trigger_mode(self, value: TriggerMode) -> None:
        """Validate ``value`` against :attr:`capabilities.supported_trigger_modes`.

        Matching rules:

        1. **Class entry** (e.g. ``Continuous``): matches any instance of that
           exact class (``type(value) is matcher``); subclasses must be listed
           explicitly.
        2. **Spec entry** (:class:`TriggerModeSpec`): delegates to
           :meth:`~TriggerModeSpec.matches` (unspecified fields act as
           wildcards).
        3. **Exact instance entry** (e.g. ``EdgeTrigger(slope="rising")``):
           matches only instances of the exact same class with equal field
           values.

        Args:
            value: The :class:`TriggerMode` instance to validate.

        Raises:
            ValueError: If ``value`` does not match any supported trigger mode.
        """
        supported = self.capabilities.supported_trigger_modes
        for matcher in supported:
            if isinstance(matcher, type):
                if type(value) is matcher:
                    return
            elif isinstance(matcher, TriggerModeSpec):
                if matcher.matches(value):
                    return
            elif type(value) is type(matcher) and value == matcher:
                return

        supported_names = [_format_matcher(m) for m in supported]
        raise ValueError(
            f"Trigger mode {value!r} is not supported by this hardware. "
            f"Supported modes: {supported_names}"
        )

    @abstractmethod
    def _get_trigger_mode(self) -> TriggerMode:
        """Read the current trigger mode from hardware.

        Returns:
            The active :class:`TriggerMode` instance.
        """

    @abstractmethod
    def _set_trigger_mode(self, value: TriggerMode) -> None:
        """Write a validated trigger mode to hardware.

        Args:
            value: Validated :class:`TriggerMode` instance.
        """
