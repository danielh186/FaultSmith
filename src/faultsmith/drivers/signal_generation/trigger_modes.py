# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Common trigger modes for pulse generators."""

from dataclasses import dataclass, field
from typing import Callable, Literal, Optional


@dataclass
class TriggerMode:
    """Base class for trigger modes."""

    # Internal callback to notify owners (like PulseGenerator) of changes.
    _on_change: Optional[Callable[["TriggerMode"], None]] = field(
        default=None, init=False, repr=False
    )

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        # Notify the listener if a public field was changed
        if not name.startswith("_") and hasattr(self, "_on_change") and self._on_change:
            self._on_change(self)


@dataclass
class Continuous(TriggerMode):
    """Continuous trigger mode (free-running)."""

    #: Frequency of the continuous trigger in Hz.
    frequency: float


@dataclass
class EdgeTrigger(TriggerMode):
    #: Source of the edge trigger. (e.g. oscilloscope channel or digital input)
    source: Optional[int | str] = None
    #: Slope of the edge trigger.
    slope: Literal["rising", "falling"] = "rising"
    #: Coupling of the edge trigger.
    coupling: Literal["DC", "AC"] = "DC"
    #: Number of pulses to trigger on.
    count: int = 1
    #: Holdoff time in seconds.
    holdoff: Optional[float] = None
    #: Trigger level in volts.
    level: Optional[float] = None
    #: Sweep mode. (e.g. "single", "double", "triple", "quadruple")
    sweep: Optional[str] = None


@dataclass
class UARTTrigger(TriggerMode):
    """Trigger on UART data."""

    #: Byte pattern to trigger on.
    pattern: int
    #: Baudrate of the serial communication.
    baudrate: int = 115200
    #: Number of bits of the UART payload.
    bits: int = 8
    #: Trigger source (e.g. "default", "ext1", "ext2").
    source: str = "default"


# @dataclass(frozen=True)
# class HighLevel(TriggerMode):
#     """External trigger on high level."""

#     _name: ClassVar[str] = "high_level"
#     source: Optional[int | str] = None
#     # TODO: dead time


# @dataclass(frozen=True)
# class LowLevel(TriggerMode):
#     """External trigger on low level."""

#     _name: ClassVar[str] = "low_level"
#     source: Optional[int | str] = None
#     # TODO: dead time
