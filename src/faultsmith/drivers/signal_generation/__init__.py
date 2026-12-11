# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract interfaces and trigger mode definitions for signal generation."""

from __future__ import annotations

__doc_title__ = "Signal Generation"

from .pulse_generator import MultiplePulsesMixin as MultiplePulsesMixin
from .pulse_generator import MutablePulseWidthMixin as MutablePulseWidthMixin
from .pulse_generator import PulseGenerator as PulseGenerator
from .pulse_generator import PulseGeneratorCapabilities as PulseGeneratorCapabilities
from .pulse_generator import TriggerDelayMixin as TriggerDelayMixin
from .pulse_generator import TriggerModeMixin as TriggerModeMixin
from .trigger_modes import Continuous as Continuous
from .trigger_modes import EdgeTrigger as EdgeTrigger
from .trigger_modes import FallingEdgeTrigger as FallingEdgeTrigger
from .trigger_modes import NthEdgeTrigger as NthEdgeTrigger
from .trigger_modes import RisingEdgeTrigger as RisingEdgeTrigger
from .trigger_modes import TriggerMode as TriggerMode
from .trigger_modes import TriggerModeSpec as TriggerModeSpec
from .trigger_modes import UARTTrigger as UARTTrigger
