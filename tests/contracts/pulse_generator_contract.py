# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for pulse generator implementations."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import FrozenInstanceError, dataclass
from typing import Any

import pytest

from faultsmith.drivers.signal_generation.pulse_generator import (
    MultiplePulsesMixin,
    MutablePulseWidthMixin,
    PulseGenerator,
    PulseGeneratorCapabilities,
    TriggerDelayMixin,
    TriggerModeMixin,
)
from faultsmith.drivers.signal_generation.trigger_modes import TriggerMode


@dataclass(frozen=True)
class _UnsupportedTriggerMode(TriggerMode):
    """Sentinel trigger mode guaranteed not to be supported by any driver."""


class PulseGeneratorContractTests:
    """Compliance suite that every :class:`PulseGenerator` must satisfy.

    Subclasses must provide a ``pulse_generator`` pytest fixture returning a
    ready :class:`PulseGenerator` instance.
    """

    def test_capabilities_is_frozen_and_read_only(
        self, pulse_generator: PulseGenerator
    ) -> None:
        """Verify ``capabilities`` returns a frozen dataclass and is read-only.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        assert isinstance(caps, PulseGeneratorCapabilities)

        target_caps: Any = caps
        with pytest.raises(FrozenInstanceError):
            target_caps.max_num_pulses = 999

        target: Any = pulse_generator
        with pytest.raises(AttributeError):
            target.capabilities = caps

    def test_is_armed_is_read_only(self, pulse_generator: PulseGenerator) -> None:
        """Verify ``is_armed`` cannot be assigned directly.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        target: Any = pulse_generator
        with pytest.raises(AttributeError):
            target.is_armed = True

    def test_arm_and_disarm_transitions(self, pulse_generator: PulseGenerator) -> None:
        """Verify ``arm`` and ``disarm`` toggle ``is_armed`` cleanly.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        pulse_generator.disarm()
        assert pulse_generator.is_armed is False

        pulse_generator.disarm()
        assert pulse_generator.is_armed is False

        pulse_generator.arm()
        assert pulse_generator.is_armed is True

        pulse_generator.disarm()
        assert pulse_generator.is_armed is False

    def test_read_only_getters_return_valid_types(
        self, pulse_generator: PulseGenerator
    ) -> None:
        """Verify all base read-only properties return values of valid types.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        assert isinstance(pulse_generator.pulse_width, (int, float, Sequence))
        assert not isinstance(pulse_generator.num_pulses, bool)
        assert isinstance(pulse_generator.num_pulses, int)
        assert pulse_generator.num_pulses >= 1
        assert isinstance(pulse_generator.pulse_distance, (int, float, Sequence))
        assert not isinstance(pulse_generator.trigger_delay, bool)
        assert isinstance(pulse_generator.trigger_delay, (int, float))
        assert isinstance(pulse_generator.trigger_mode, TriggerMode)


class MutablePulseWidthContractTests:
    """Compliance suite for pulse generators with :class:`MutablePulseWidthMixin`."""

    def test_set_and_get_pulse_width_within_bounds(
        self, pulse_generator: MutablePulseWidthMixin
    ) -> None:
        """Verify setting scalar ``pulse_width`` within capabilities persists.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        mid = (caps.min_pulse_width + caps.max_pulse_width) / 2.0
        pulse_generator.pulse_width = mid
        tol = caps.pulse_width_resolution / 2.0 + 1e-9
        assert pulse_generator.pulse_width == pytest.approx(mid, abs=tol)

    def test_out_of_bounds_and_non_finite_pulse_width_raises(
        self, pulse_generator: MutablePulseWidthMixin
    ) -> None:
        """Verify out-of-bounds or non-finite ``pulse_width`` raises ``ValueError``.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        for bad in (
            caps.min_pulse_width - 1.0,
            caps.max_pulse_width + 1.0,
            math.nan,
            math.inf,
            -math.inf,
        ):
            with pytest.raises(ValueError):
                pulse_generator.pulse_width = bad


class MultiplePulsesContractTests:
    """Compliance suite for pulse generators with :class:`MultiplePulsesMixin`."""

    def test_set_and_get_num_pulses(self, pulse_generator: MultiplePulsesMixin) -> None:
        """Verify setting ``num_pulses`` within ``[1, max_num_pulses]`` persists.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        pulse_generator.num_pulses = 1
        assert pulse_generator.num_pulses == 1

        pulse_generator.num_pulses = caps.max_num_pulses
        assert pulse_generator.num_pulses == caps.max_num_pulses

    def test_invalid_num_pulses_raises(
        self, pulse_generator: MultiplePulsesMixin
    ) -> None:
        """Verify out-of-range or boolean ``num_pulses`` is rejected.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        for bad in (0, -1, caps.max_num_pulses + 1):
            with pytest.raises(ValueError):
                pulse_generator.num_pulses = bad

        target: Any = pulse_generator
        with pytest.raises(TypeError):
            target.num_pulses = True

    def test_set_and_get_pulse_distance(
        self, pulse_generator: MultiplePulsesMixin
    ) -> None:
        """Verify setting scalar ``pulse_distance`` within capabilities persists.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        mid = (caps.min_pulse_distance + caps.max_pulse_distance) / 2.0
        pulse_generator.pulse_distance = mid
        tol = caps.pulse_distance_resolution / 2.0 + 1e-9
        assert pulse_generator.pulse_distance == pytest.approx(mid, abs=tol)

    def test_out_of_bounds_pulse_distance_raises(
        self, pulse_generator: MultiplePulsesMixin
    ) -> None:
        """Verify out-of-bounds or non-finite ``pulse_distance`` raises ``ValueError``.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        for bad in (
            caps.min_pulse_distance - 1.0,
            caps.max_pulse_distance + 1.0,
            math.nan,
            math.inf,
        ):
            with pytest.raises(ValueError):
                pulse_generator.pulse_distance = bad


class TriggerDelayContractTests:
    """Compliance suite for pulse generators with :class:`TriggerDelayMixin`."""

    def test_set_and_get_trigger_delay(
        self, pulse_generator: TriggerDelayMixin
    ) -> None:
        """Verify setting ``trigger_delay`` within capabilities persists.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        mid = (caps.min_trigger_delay + caps.max_trigger_delay) / 2.0
        pulse_generator.trigger_delay = mid
        tol = caps.trigger_delay_resolution / 2.0 + 1e-9
        assert pulse_generator.trigger_delay == pytest.approx(mid, abs=tol)

    def test_out_of_bounds_trigger_delay_raises(
        self, pulse_generator: TriggerDelayMixin
    ) -> None:
        """Verify out-of-bounds or non-finite ``trigger_delay`` raises ``ValueError``.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        caps = pulse_generator.capabilities
        for bad in (
            caps.min_trigger_delay - 1.0,
            caps.max_trigger_delay + 1.0,
            math.nan,
            math.inf,
            -math.inf,
        ):
            with pytest.raises(ValueError):
                pulse_generator.trigger_delay = bad


class TriggerModeContractTests:
    """Compliance suite for pulse generators with :class:`TriggerModeMixin`."""

    @pytest.mark.parametrize("bad_mode", [TriggerMode, "rising", 42, None])
    def test_invalid_trigger_mode_type_raises(
        self, pulse_generator: TriggerModeMixin, bad_mode: Any
    ) -> None:
        """Verify assigning a class or non-``TriggerMode`` raises ``TypeError``.

        Args:
            pulse_generator: Pulse generator instance under test.
            bad_mode: Invalid trigger mode object to assign.
        """
        target: Any = pulse_generator
        with pytest.raises(TypeError):
            target.trigger_mode = bad_mode

    def test_unsupported_trigger_mode_raises(
        self, pulse_generator: TriggerModeMixin
    ) -> None:
        """Verify assigning an unsupported ``TriggerMode`` raises ``ValueError``.

        Args:
            pulse_generator: Pulse generator instance under test.
        """
        with pytest.raises(ValueError, match="not supported"):
            pulse_generator.trigger_mode = _UnsupportedTriggerMode()
