# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Exceptions and value types shared by the debugging drivers."""

from __future__ import annotations

__doc_title__ = "Debugging Types"

from dataclasses import dataclass
from enum import StrEnum


class DebugError(OSError):
    """Raised when the debug server fails, rejects a command or replies wrongly."""


class TargetState(StrEnum):
    """Execution state of a debug target."""

    #: The state has not been determined, for example before the first poll.
    UNKNOWN = "unknown"

    #: The core is executing code.
    RUNNING = "running"

    #: The core is halted and can be inspected.
    HALTED = "halted"

    #: The core is held in reset.
    RESET = "reset"

    #: The core is executing a debugger helper routine.
    DEBUG_RUNNING = "debug-running"


@dataclass(frozen=True, slots=True)
class Breakpoint:
    """A breakpoint set on a debug target."""

    #: Memory address of the breakpoint.
    address: int

    #: Length of the replaced or matched instruction in bytes.
    length: int = 2

    #: Whether it uses a hardware comparator instead of patching memory.
    hardware: bool = True
