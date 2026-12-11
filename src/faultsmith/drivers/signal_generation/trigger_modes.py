# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Immutable trigger mode configurations for signal generation drivers.

This module defines frozen value objects representing generic trigger modes
shared across pulse generator and signal generation drivers (such as
:class:`~faultsmith.drivers.signal_generation.pulse_generator.PulseGenerator`),
together with :class:`TriggerModeSpec` for declaring typed capability
constraints.

All :class:`TriggerMode` subclasses are frozen dataclasses: they are immutable,
hashable, and compared by value. Updating a device's trigger configuration is
always explicit (for example ``gen.trigger_mode = Continuous(frequency=200.0)``
or ``gen.trigger_mode = dataclasses.replace(mode, frequency=200.0)``), avoiding
hidden hardware I/O or partial-failure state drift.

Examples:
    .. code-block:: python

        from faultsmith.drivers.signal_generation import (
            Continuous,
            EdgeTrigger,
            TriggerModeSpec,
        )

        # Continuous/free-running configuration
        continuous_mode = Continuous(frequency=100.0)

        # External signal edge trigger configuration
        external_edge = EdgeTrigger(source="ext1", slope="rising", level=1.2)

        # Typed capability constraint with a callable range validator
        freq_spec = TriggerModeSpec(
            Continuous,
            constraints={"frequency": lambda f: 0.1 <= f <= 500.0},
        )
"""

from __future__ import annotations

__doc_title__ = "Trigger Modes"

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import Any, Literal

_VALID_SLOPES = frozenset({"rising", "falling"})
_VALID_COUPLINGS = frozenset({"DC", "AC"})


def _validate_finite_real(
    value: object, *, name: str, allow_zero: bool = True, allow_negative: bool = False
) -> None:
    """Validate that ``value`` is a finite real number (excluding ``bool``).

    Args:
        value: Value to validate.
        name: Parameter name for error messages.
        allow_zero: Whether ``0`` is permitted. Defaults to True.
        allow_negative: Whether negative values are permitted. Defaults to False.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int``/``float``.
        ValueError: If ``value`` is not finite or violates sign constraints.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number, got {type(value).__name__}.")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}.")
    if not allow_negative and value < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}.")
    if not allow_zero and value == 0:
        raise ValueError(f"{name} must be positive, got {value!r}.")


def _validate_positive_int(value: object, *, name: str) -> None:
    """Validate that ``value`` is a positive ``int`` (excluding ``bool``).

    Args:
        value: Value to validate.
        name: Parameter name for error messages.

    Raises:
        TypeError: If ``value`` is a ``bool`` or not an ``int``.
        ValueError: If ``value`` is less than ``1``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}.")
    if value < 1:
        raise ValueError(f"{name} must be >= 1, got {value!r}.")


@dataclass(frozen=True)
class TriggerMode:
    """Base frozen configuration class for trigger modes.

    Devices requiring hardware-specific trigger modes should subclass
    :class:`TriggerMode` as a ``@dataclass(frozen=True)``.
    """


@dataclass(frozen=True)
class Continuous(TriggerMode):
    """Continuous, free-running trigger with configurable frequency.

    In this mode, the pulse generator triggers itself periodically at the
    specified frequency.
    """

    #: Frequency of the continuous trigger in Hz (must be finite and > 0).
    frequency: float

    def __post_init__(self) -> None:
        """Validate frequency is a finite positive real number."""
        _validate_finite_real(
            self.frequency, name="frequency", allow_zero=False, allow_negative=False
        )


@dataclass(frozen=True)
class EdgeTrigger(TriggerMode):
    """Trigger on an edge of an external signal.

    In this mode, the pulse generator monitors an external signal source and
    fires on detection of a rising or falling edge meeting the configured
    thresholds.
    """

    #: Source of the edge trigger (e.g. channel index or digital input name).
    source: int | str | None = None
    #: Slope of the edge trigger (``"rising"`` or ``"falling"``).
    slope: Literal["rising", "falling"] = "rising"
    #: Coupling of the edge trigger (``"DC"`` or ``"AC"``).
    coupling: Literal["DC", "AC"] = "DC"
    #: Holdoff time in nanoseconds (must be finite and >= 0 when set).
    holdoff: float | None = None
    #: Trigger threshold level in volts (must be finite when set).
    level: float | None = None

    def __post_init__(self) -> None:
        """Validate edge trigger parameters."""
        if isinstance(self.source, bool) or (
            self.source is not None and not isinstance(self.source, (int, str))
        ):
            raise TypeError(
                f"source must be int, str, or None, got {type(self.source).__name__}."
            )
        if self.slope not in _VALID_SLOPES:
            raise ValueError(
                f"slope must be one of {sorted(_VALID_SLOPES)}, got {self.slope!r}."
            )
        if self.coupling not in _VALID_COUPLINGS:
            raise ValueError(
                f"coupling must be one of {sorted(_VALID_COUPLINGS)}, "
                f"got {self.coupling!r}."
            )
        if self.holdoff is not None:
            _validate_finite_real(
                self.holdoff, name="holdoff", allow_zero=True, allow_negative=False
            )
        if self.level is not None:
            _validate_finite_real(
                self.level, name="level", allow_zero=True, allow_negative=True
            )


@dataclass(frozen=True)
class RisingEdgeTrigger(EdgeTrigger):
    """Trigger on the rising edge of an external signal.

    Convenience subclass of :class:`EdgeTrigger` with :attr:`slope` fixed to
    ``"rising"``.
    """

    #: Slope of the edge trigger (fixed to ``"rising"``).
    slope: Literal["rising"] = "rising"

    def __post_init__(self) -> None:
        """Validate that slope is ``'rising'`` in addition to base checks."""
        super().__post_init__()
        if self.slope != "rising":
            raise ValueError(
                f"RisingEdgeTrigger requires slope='rising', got {self.slope!r}."
            )


@dataclass(frozen=True)
class FallingEdgeTrigger(EdgeTrigger):
    """Trigger on the falling edge of an external signal.

    Convenience subclass of :class:`EdgeTrigger` with :attr:`slope` fixed to
    ``"falling"``.
    """

    #: Slope of the edge trigger (fixed to ``"falling"``).
    slope: Literal["falling"] = "falling"

    def __post_init__(self) -> None:
        """Validate that slope is ``'falling'`` in addition to base checks."""
        super().__post_init__()
        if self.slope != "falling":
            raise ValueError(
                f"FallingEdgeTrigger requires slope='falling', got {self.slope!r}."
            )


@dataclass(frozen=True)
class NthEdgeTrigger(EdgeTrigger):
    """Trigger on the Nth matching edge of an external signal.

    Waits for :attr:`count` matching edge events before firing.
    """

    #: Number of matching edges to wait for before triggering (>= 1).
    count: int = 1

    def __post_init__(self) -> None:
        """Validate edge count in addition to base edge trigger checks."""
        super().__post_init__()
        _validate_positive_int(self.count, name="count")


@dataclass(frozen=True)
class UARTTrigger(TriggerMode):
    """Protocol-aware serial UART data trigger mode.

    Monitors a serial RX line and fires when a matching byte pattern is
    detected at the configured baudrate.
    """

    #: Byte/word pattern to trigger on (non-negative integer fitting in ``bits``).
    pattern: int
    #: Baudrate of the serial communication in bits per second (>= 1).
    baudrate: int = 115200
    #: Number of data bits in the UART payload (>= 1).
    bits: int = 8
    #: Trigger source identifier (e.g. ``"default"``, ``"ext1"``).
    source: str = "default"

    def __post_init__(self) -> None:
        """Validate UART trigger parameters."""
        _validate_positive_int(self.baudrate, name="baudrate")
        _validate_positive_int(self.bits, name="bits")
        if isinstance(self.pattern, bool) or not isinstance(self.pattern, int):
            raise TypeError(
                f"pattern must be an int, got {type(self.pattern).__name__}."
            )
        max_pattern = (1 << self.bits) - 1
        if self.pattern < 0 or self.pattern > max_pattern:
            raise ValueError(
                f"pattern {self.pattern} is out of range [0, {max_pattern}] "
                f"for {self.bits}-bit UART payload."
            )
        if not isinstance(self.source, str):
            raise TypeError(f"source must be a str, got {type(self.source).__name__}.")


@dataclass(frozen=True)
class TriggerModeSpec:
    """Typed matcher describing a supported :class:`TriggerMode` and constraints.

    Use :class:`TriggerModeSpec` inside
    :attr:`~faultsmith.drivers.signal_generation.pulse_generator.PulseGeneratorCapabilities.supported_trigger_modes`
    when hardware restricts specific fields of a trigger mode while leaving
    other fields unconstrained (wildcards).

    Each entry in :attr:`constraints` maps a public field name of
    :attr:`mode_type` either to:

    * an **exact expected value** (matched via ``==``), or
    * a **callable predicate** ``Callable[[Any], bool]`` evaluated against the
      field value.
    """

    #: Exact trigger mode class that candidate instances must match.
    mode_type: type[TriggerMode]
    #: Mapping from public field names to exact values or predicate callables.
    constraints: Mapping[str, Any] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        """Validate ``mode_type`` and ``constraints`` keys, and freeze the mapping."""
        if not (
            isinstance(self.mode_type, type) and issubclass(self.mode_type, TriggerMode)
        ):
            raise TypeError(
                f"mode_type must be a TriggerMode subclass, got {self.mode_type!r}."
            )
        if not isinstance(self.constraints, Mapping):
            raise TypeError(
                f"constraints must be a mapping, got {type(self.constraints).__name__}."
            )

        valid_fields = {
            f.name for f in fields(self.mode_type) if not f.name.startswith("_")
        }
        unknown = sorted(set(self.constraints) - valid_fields)
        if unknown:
            raise ValueError(
                f"Unknown constraint field(s) {unknown} for "
                f"{self.mode_type.__name__}; valid fields are {sorted(valid_fields)}."
            )

        object.__setattr__(
            self, "constraints", MappingProxyType(dict(self.constraints))
        )

    def matches(self, value: TriggerMode) -> bool:
        """Return whether ``value`` satisfies this trigger mode specification.

        Args:
            value: Candidate :class:`TriggerMode` instance to check.

        Returns:
            True if ``type(value) is self.mode_type`` and ``value`` meets all
            field constraints, False otherwise.
        """
        if type(value) is not self.mode_type:
            return False

        for field_name, expected in self.constraints.items():
            actual = getattr(value, field_name)
            if callable(expected):
                try:
                    if not expected(actual):
                        return False
                except (TypeError, ValueError):
                    return False
            elif actual != expected:
                return False
        return True

    def describe(self) -> str:
        """Return a human-readable summary of this specification.

        Callable validators are formatted as ``<validator>`` so error messages
        remain concise and readable.

        Returns:
            Formatted specification string.
        """
        if not self.constraints:
            return self.mode_type.__name__
        parts = [
            f"{name}={'<validator>' if callable(expected) else repr(expected)}"
            for name, expected in self.constraints.items()
        ]
        return f"{self.mode_type.__name__}({', '.join(parts)})"
