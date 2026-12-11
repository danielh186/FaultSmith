# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.signal_generation.trigger_modes`."""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError, replace
from typing import Any

import pytest

from faultsmith.drivers.signal_generation.trigger_modes import (
    Continuous,
    EdgeTrigger,
    FallingEdgeTrigger,
    NthEdgeTrigger,
    RisingEdgeTrigger,
    TriggerModeSpec,
    UARTTrigger,
)


class TestContinuous:
    """Tests for :class:`Continuous`."""

    def test_valid_and_frozen(self) -> None:
        """Verify valid construction, equality, hashing, and immutability."""
        mode = Continuous(frequency=100.0)
        assert mode.frequency == 100.0
        assert mode == Continuous(frequency=100.0)
        assert hash(mode) == hash(Continuous(frequency=100.0))
        assert replace(mode, frequency=250.0) == Continuous(frequency=250.0)

        target: Any = mode
        with pytest.raises(FrozenInstanceError):
            target.frequency = 200.0

    @pytest.mark.parametrize("bad_freq", [0.0, -1.0, math.nan, math.inf, -math.inf])
    def test_invalid_frequency_value_raises(self, bad_freq: float) -> None:
        """Verify non-positive or non-finite frequency raises ``ValueError``."""
        with pytest.raises(ValueError, match="frequency"):
            Continuous(frequency=bad_freq)

    @pytest.mark.parametrize("bad_freq", [True, False, "100", None])
    def test_invalid_frequency_type_raises(self, bad_freq: Any) -> None:
        """Verify non-numeric or boolean frequency raises ``TypeError``."""
        with pytest.raises(TypeError, match="frequency"):
            Continuous(frequency=bad_freq)


class TestEdgeTriggers:
    """Tests for :class:`EdgeTrigger` and its subclasses."""

    def test_defaults_and_custom_fields(self) -> None:
        """Verify default values and full custom configuration."""
        default_edge = EdgeTrigger()
        assert default_edge.source is None
        assert default_edge.slope == "rising"
        assert default_edge.coupling == "DC"
        assert default_edge.holdoff is None
        assert default_edge.level is None

        custom = EdgeTrigger(
            source="ext1", slope="falling", coupling="AC", holdoff=0.0, level=-1.5
        )
        assert custom.source == "ext1"
        assert custom.slope == "falling"
        assert custom.coupling == "AC"
        assert custom.holdoff == 0.0
        assert custom.level == -1.5

        int_source = EdgeTrigger(source=1)
        assert int_source.source == 1

    @pytest.mark.parametrize("bad_source", [True, 1.5, []])
    def test_invalid_source_type_raises(self, bad_source: Any) -> None:
        """Verify invalid source types raise ``TypeError``."""
        with pytest.raises(TypeError, match="source"):
            EdgeTrigger(source=bad_source)

    def test_invalid_slope_and_coupling_raise(self) -> None:
        """Verify invalid slope or coupling values raise ``ValueError``."""
        bad_slope: Any = "both"
        with pytest.raises(ValueError, match="slope"):
            EdgeTrigger(slope=bad_slope)

        bad_coupling: Any = "GND"
        with pytest.raises(ValueError, match="coupling"):
            EdgeTrigger(coupling=bad_coupling)

    @pytest.mark.parametrize("bad_holdoff", [-0.1, math.nan, math.inf])
    def test_invalid_holdoff_raises(self, bad_holdoff: float) -> None:
        """Verify negative or non-finite holdoff raises ``ValueError``."""
        with pytest.raises(ValueError, match="holdoff"):
            EdgeTrigger(holdoff=bad_holdoff)

    @pytest.mark.parametrize("bad_level", [math.nan, math.inf, -math.inf])
    def test_invalid_level_raises(self, bad_level: float) -> None:
        """Verify non-finite level raises ``ValueError``."""
        with pytest.raises(ValueError, match="level"):
            EdgeTrigger(level=bad_level)

    def test_rising_and_falling_subclasses(self) -> None:
        """Verify convenience subclasses enforce their fixed slope."""
        rising = RisingEdgeTrigger(source="ch1", level=1.2)
        assert rising.slope == "rising"
        assert isinstance(rising, EdgeTrigger)

        falling = FallingEdgeTrigger(source="ch2")
        assert falling.slope == "falling"
        assert isinstance(falling, EdgeTrigger)

        bad_rising: Any = "falling"
        with pytest.raises(ValueError, match="RisingEdgeTrigger"):
            RisingEdgeTrigger(slope=bad_rising)

        bad_falling: Any = "rising"
        with pytest.raises(ValueError, match="FallingEdgeTrigger"):
            FallingEdgeTrigger(slope=bad_falling)

    def test_nth_edge_trigger(self) -> None:
        """Verify :class:`NthEdgeTrigger` validates ``count``."""
        nth = NthEdgeTrigger(count=3, slope="falling")
        assert nth.count == 3
        assert nth.slope == "falling"

        with pytest.raises(ValueError, match="count"):
            NthEdgeTrigger(count=0)

        bad_count: Any = True
        with pytest.raises(TypeError, match="count"):
            NthEdgeTrigger(count=bad_count)


class TestUARTTrigger:
    """Tests for :class:`UARTTrigger`."""

    def test_valid_uart_trigger(self) -> None:
        """Verify valid UART trigger parameters."""
        uart = UARTTrigger(pattern=0xA5, baudrate=9600, bits=8, source="ext1")
        assert uart.pattern == 0xA5
        assert uart.baudrate == 9600
        assert uart.bits == 8
        assert uart.source == "ext1"

    def test_invalid_uart_parameters_raise(self) -> None:
        """Verify invalid pattern, baudrate, bits, and source are rejected."""
        with pytest.raises(ValueError, match="pattern"):
            UARTTrigger(pattern=-1)
        with pytest.raises(ValueError, match="pattern"):
            UARTTrigger(pattern=256, bits=8)
        with pytest.raises(ValueError, match="baudrate"):
            UARTTrigger(pattern=0x01, baudrate=0)
        with pytest.raises(ValueError, match="bits"):
            UARTTrigger(pattern=0, bits=0)

        bad_pattern: Any = True
        with pytest.raises(TypeError, match="pattern"):
            UARTTrigger(pattern=bad_pattern)

        bad_source: Any = 123
        with pytest.raises(TypeError, match="source"):
            UARTTrigger(pattern=0x10, source=bad_source)


class TestTriggerModeSpec:
    """Tests for :class:`TriggerModeSpec`."""

    def test_matches_exact_wildcard_and_callable_constraints(self) -> None:
        """Verify exact values, unspecified wildcards, and callable validators."""
        edge_spec = TriggerModeSpec(EdgeTrigger, {"slope": "rising"})
        assert edge_spec.matches(EdgeTrigger(slope="rising", level=2.5))
        # Subclasses must not silently match a base-class spec.
        assert not edge_spec.matches(RisingEdgeTrigger(source="ext1"))
        assert not edge_spec.matches(NthEdgeTrigger(count=5, slope="rising"))
        assert not edge_spec.matches(EdgeTrigger(slope="falling"))
        assert not edge_spec.matches(Continuous(frequency=10.0))

        freq_spec = TriggerModeSpec(
            Continuous, {"frequency": lambda f: 0.1 <= f <= 500.0}
        )
        assert freq_spec.matches(Continuous(frequency=100.0))
        assert not freq_spec.matches(Continuous(frequency=1000.0))

    def test_callable_raising_value_or_type_error_returns_false(self) -> None:
        """Verify predicate raising ``TypeError``/``ValueError`` does not match."""
        spec = TriggerModeSpec(EdgeTrigger, {"level": lambda lvl: lvl > 0.0})
        assert not spec.matches(EdgeTrigger(level=None))
        assert spec.matches(EdgeTrigger(level=1.0))

    def test_constraints_mapping_is_read_only(self) -> None:
        """Verify the stored constraints mapping cannot be mutated."""
        raw = {"slope": "rising"}
        spec = TriggerModeSpec(EdgeTrigger, raw)
        raw["slope"] = "falling"
        assert spec.constraints["slope"] == "rising"

        target: Any = spec.constraints
        with pytest.raises(TypeError):
            target["slope"] = "falling"

    def test_spec_is_hashable_and_preserves_equality(self) -> None:
        """Verify specs (including callable constraints) are hashable."""
        spec1 = TriggerModeSpec(EdgeTrigger, {"slope": "rising"})
        spec2 = TriggerModeSpec(EdgeTrigger, {"slope": "rising"})
        spec_diff = TriggerModeSpec(EdgeTrigger, {"slope": "falling"})
        spec_fn = TriggerModeSpec(Continuous, {"frequency": lambda f: f > 0})

        assert spec1 == spec2
        assert hash(spec1) == hash(spec2)
        assert spec1 != spec_diff
        assert len({spec1, spec2, spec_diff, spec_fn}) == 3

    def test_describe_formatting(self) -> None:
        """Verify readable descriptions for empty, exact, and callable specs."""
        assert TriggerModeSpec(EdgeTrigger).describe() == "EdgeTrigger"
        assert (
            TriggerModeSpec(EdgeTrigger, {"slope": "rising"}).describe()
            == "EdgeTrigger(slope='rising')"
        )
        assert (
            TriggerModeSpec(Continuous, {"frequency": lambda f: f > 0}).describe()
            == "Continuous(frequency=<validator>)"
        )

    def test_invalid_spec_construction_raises(self) -> None:
        """Verify invalid ``mode_type`` or unknown constraint keys are rejected."""
        bad_type: Any = int
        with pytest.raises(TypeError, match="TriggerMode subclass"):
            TriggerModeSpec(bad_type)

        bad_constraints: Any = [("slope", "rising")]
        with pytest.raises(TypeError, match="mapping"):
            TriggerModeSpec(EdgeTrigger, bad_constraints)

        with pytest.raises(ValueError, match="Unknown constraint field"):
            TriggerModeSpec(EdgeTrigger, {"nonexistent": 1})
