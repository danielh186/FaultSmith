# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Capability mixins for FaultSmith hardware devices.

Mixins in this module define optional hardware capabilities (such as
:class:`Resettable`) that concrete
:class:`~faultsmith.devices.abstract.device_base.Device` subclasses can inherit
alongside their primary base class.
"""

from __future__ import annotations

__doc_title__ = "Device Mixins"

from abc import ABC, abstractmethod


class Resettable(ABC):
    """Mixin for devices that support a hardware or software reset."""

    @abstractmethod
    def reset(self) -> None:
        """Reset the device to a known default state."""


__all__ = ["Resettable"]
