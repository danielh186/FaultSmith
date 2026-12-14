# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""SCPI exception types and instrument error-queue entries.

This module defines :class:`SCPIError` for transport and protocol framing
faults, :class:`SCPICommandError` for non-zero entries reported by an
instrument's ``SYST:ERR?`` queue, and :class:`SCPIErrorEntry` as the parsed
representation of a single queue entry.
"""

from __future__ import annotations

__doc_title__ = "SCPI Errors"

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class SCPIErrorEntry:
    """Single entry from an instrument's ``SYST:ERR?`` error queue."""

    #: Numeric SCPI error code (``0`` indicates no error).
    code: int

    #: Human-readable error message reported by the instrument.
    message: str

    @property
    def is_error(self) -> bool:
        """Whether this entry represents an actual error (non-zero code)."""
        return self.code != 0

    def __str__(self) -> str:
        """Format the entry as ``<code>: <message>``.

        Returns:
            Human-readable string representation.
        """
        return f"{self.code}: {self.message}"


class SCPIError(OSError):
    """Raised when a SCPI transport or protocol framing operation fails."""


class SCPICommandError(SCPIError):
    """Raised when an instrument reports one or more errors in ``SYST:ERR?``."""

    #: One or more non-zero error entries drained from the instrument.
    errors: tuple[SCPIErrorEntry, ...]

    def __init__(
        self,
        errors: Sequence[SCPIErrorEntry],
        message: str | None = None,
    ) -> None:
        """Initialize an :class:`SCPICommandError`.

        Args:
            errors: Non-empty sequence of :class:`SCPIErrorEntry` items.
            message: Optional custom summary message. Defaults to a joined list
                of all error entries.

        Raises:
            ValueError: If ``errors`` is empty.
        """
        entries = tuple(errors)
        if not entries:
            raise ValueError("SCPICommandError requires at least one error entry.")
        self.errors = entries
        summary = message or "; ".join(str(entry) for entry in entries)
        super().__init__(summary)


__all__ = [
    "SCPICommandError",
    "SCPIError",
    "SCPIErrorEntry",
]
