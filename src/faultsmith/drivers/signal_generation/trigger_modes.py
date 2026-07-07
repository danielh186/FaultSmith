# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Define trigger modes for pulse generator hardware drivers.

This module provides a collection of generic trigger modes that can be used
interchangeably across different devices like
:class:`~faultsmith.drivers.signal_generation.pulse_generator.PulseGenerator`,
TODO: Oscilloscope, etc.

Devices that require very specific trigger modes may implement their own trigger modes
in the drivers themselves, such as the
:class:`~faultsmith.devices.langer_bps_204.BPSProbeTriggerDual` class in the
:mod:`~faultsmith.devices.langer_bps_204` module.

Available Trigger Modes:
    .. autosummary::
        :nosignatures:

        Continuous
        EdgeTrigger
        RisingEdgeTrigger
        FallingEdgeTrigger
        NthEdgeTrigger
        UARTTrigger

Examples:
    .. code-block:: python

        from faultsmith.drivers.signal_generation.trigger_modes import(
            Continuous,
            EdgeTrigger,
        )

        # Continuous/free-running configuration
        continuous_mode = Continuous(frequency=100.0)

        # External signal edge trigger configuration
        external_edge = EdgeTrigger(source="ext1", slope="rising", level=1.2)
"""

from dataclasses import dataclass, field
from typing import Callable, Literal


@dataclass
class TriggerMode:
    """Base configuration class for trigger modes.

    This class intercepts changes to its public fields using custom attribute
    assignment. When any public attribute is modified, it fires the internal
    ``_on_change`` callback. This allows owner classes (like
    :class:`~faultsmith.drivers.signal_generation.pulse_generator.PulseGenerator`)
    to dynamically validate and apply parameter changes to the hardware at runtime
    without needing a full reassignment.
    """

    # Internal callback to notify owners (like PulseGenerator) of changes.
    _on_change: Callable[["TriggerMode"], None] | None = field(
        default=None, init=False, repr=False
    )

    def __setattr__(self, name: str, value: object) -> None:
        """Set an attribute and trigger the on_change callback if needed.

        Args:
            name: The name of the attribute to set.
            value: The value to set the attribute to.
        """
        super().__setattr__(name, value)
        # Notify the listener if a public field was changed
        if not name.startswith("_") and hasattr(self, "_on_change") and self._on_change:
            self._on_change(self)


@dataclass
class Continuous(TriggerMode):
    """Continuous, free-running trigger with configurable frequency.

    In this mode, the pulse generator triggers itself periodically at the
    specified frequency.
    """

    #: Frequency of the continuous trigger in Hz.
    frequency: float


@dataclass
class EdgeTrigger(TriggerMode):
    """Trigger on edge of external signal.

    In this mode, the pulse generator monitors an external signal source and fires
    on detection of a signal edge (rising or falling) meeting the configured thresholds.
    """

    #: Source of the edge trigger (e.g. oscilloscope channel or digital input).
    source: int | str | None = None
    #: Slope of the edge trigger.
    slope: Literal["rising", "falling"] = "rising"
    #: Coupling of the edge trigger.
    coupling: Literal["DC", "AC"] = "DC"
    #: Holdoff time in seconds.
    holdoff: float | None = None
    #: Trigger level in volts.
    level: float | None = None


@dataclass
class RisingEdgeTrigger(EdgeTrigger):
    """Trigger on rising edge of external signal.

    This is a convenience subclass of :class:`EdgeTrigger` where the slope is
    implicitly fixed to ``"rising"``.
    """

    #: Slope of the edge trigger.
    slope: Literal["rising"] = "rising"


@dataclass
class FallingEdgeTrigger(EdgeTrigger):
    """Trigger on falling edge of external signal.

    This is a convenience subclass of :class:`EdgeTrigger` where the slope is
    implicitly fixed to ``"falling"``.
    """

    #: Slope of the edge trigger.
    slope: Literal["falling"] = "falling"


@dataclass
class NthEdgeTrigger(EdgeTrigger):
    """Trigger on the Nth edge of external signal.

    This mode waits for a specific count of matching edge events before triggering.
    """

    #: Number of edges to trigger on.
    count: int = 1


@dataclass
class UARTTrigger(TriggerMode):
    """Protocol-aware serial UART data trigger mode.

    This mode monitors a serial RX line and fires the pulse generator when a
    matching byte pattern is detected at the configured baudrate.
    """

    #: Byte pattern to trigger on.
    pattern: int
    #: Baudrate of the serial communication.
    baudrate: int = 115200
    #: Number of bits of the UART payload.
    bits: int = 8
    #: Trigger source (e.g. "default", "ext1", "ext2").
    source: str = "default"
