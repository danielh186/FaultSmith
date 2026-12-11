# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.signal_generation.pulse_generator`."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, override

import pytest

from faultsmith.drivers.signal_generation import (
    Continuous,
    EdgeTrigger,
    FallingEdgeTrigger,
    MultiplePulsesMixin,
    MutablePulseWidthMixin,
    NthEdgeTrigger,
    PulseGenerator,
    PulseGeneratorCapabilities,
    RisingEdgeTrigger,
    TriggerDelayMixin,
    TriggerMode,
    TriggerModeMixin,
    TriggerModeSpec,
    UARTTrigger,
)
from tests.contracts.pulse_generator_contract import (
    MultiplePulsesContractTests,
    MutablePulseWidthContractTests,
    PulseGeneratorContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
)


class _ReadOnlyFakePulseGenerator(PulseGenerator):
    """Minimal pulse generator with fixed hardware parameters."""

    def __init__(self) -> None:
        self._armed = False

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
            supported_trigger_modes=(RisingEdgeTrigger,),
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

    @property
    @override
    def trigger_delay(self) -> float:
        return 0.0

    @property
    @override
    def trigger_mode(self) -> TriggerMode:
        return RisingEdgeTrigger()


class _FullFakePulseGenerator(
    MutablePulseWidthMixin,
    MultiplePulsesMixin,
    TriggerDelayMixin,
    TriggerModeMixin,
    PulseGenerator,
):
    """Configurable fake pulse generator implementing all capability mixins."""

    def __init__(self, *, supports_individual: bool = True) -> None:
        self._armed = False
        self._supports_individual = supports_individual
        self._pulse_width: float | tuple[float, ...] = 20.0
        self._num_pulses = 1
        self._pulse_distance: float | tuple[float, ...] = 50.0
        self._trigger_delay = 10.0
        self._trigger_mode: TriggerMode = RisingEdgeTrigger()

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
            min_pulse_width=5.0,
            max_pulse_width=100.0,
            pulse_width_resolution=1.0,
            supports_individual_pulse_widths=self._supports_individual,
            max_num_pulses=4,
            min_pulse_distance=10.0,
            max_pulse_distance=500.0,
            supports_individual_pulse_distances=self._supports_individual,
            min_trigger_delay=0.0,
            max_trigger_delay=1000.0,
            trigger_delay_resolution=0.5,
            supported_trigger_modes=(
                RisingEdgeTrigger,
                EdgeTrigger(slope="falling", coupling="DC"),
                TriggerModeSpec(Continuous, {"frequency": lambda f: 1.0 <= f <= 500.0}),
                TriggerModeSpec(NthEdgeTrigger, {"slope": "rising"}),
            ),
        )

    @override
    def _get_pulse_width(self) -> float | Sequence[float]:
        return self._pulse_width

    @override
    def _set_pulse_width(self, value: float | tuple[float, ...]) -> None:
        self._pulse_width = value

    @override
    def _get_num_pulses(self) -> int:
        return self._num_pulses

    @override
    def _set_num_pulses(self, value: int) -> None:
        self._num_pulses = value

    @override
    def _get_pulse_distance(self) -> float | Sequence[float]:
        return self._pulse_distance

    @override
    def _set_pulse_distance(self, value: float | tuple[float, ...]) -> None:
        self._pulse_distance = value

    @override
    def _get_trigger_delay(self) -> float:
        return self._trigger_delay

    @override
    def _set_trigger_delay(self, value: float) -> None:
        self._trigger_delay = value

    @override
    def _get_trigger_mode(self) -> TriggerMode:
        return self._trigger_mode

    @override
    def _set_trigger_mode(self, value: TriggerMode) -> None:
        self._trigger_mode = value


class TestReadOnlyPulseGeneratorContract(PulseGeneratorContractTests):
    """Run base pulse generator contract tests on a read-only fake."""

    @pytest.fixture
    def pulse_generator(self) -> _ReadOnlyFakePulseGenerator:
        """Return a fresh read-only fake pulse generator."""
        return _ReadOnlyFakePulseGenerator()

    def test_fixed_properties_reject_assignment(
        self, pulse_generator: _ReadOnlyFakePulseGenerator
    ) -> None:
        """Verify read-only properties raise ``AttributeError`` when set."""
        target: Any = pulse_generator
        for attr, val in (
            ("pulse_width", 20.0),
            ("num_pulses", 2),
            ("pulse_distance", 10.0),
            ("trigger_delay", 5.0),
            ("trigger_mode", RisingEdgeTrigger()),
        ):
            with pytest.raises(AttributeError):
                setattr(target, attr, val)


class TestFullPulseGeneratorContract(
    PulseGeneratorContractTests,
    MutablePulseWidthContractTests,
    MultiplePulsesContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
):
    """Run all pulse generator and mixin contract tests on a full-featured fake."""

    @pytest.fixture
    def pulse_generator(self) -> _FullFakePulseGenerator:
        """Return a fresh full-featured fake pulse generator."""
        return _FullFakePulseGenerator()


class _QuantizedFakePulseGenerator(_FullFakePulseGenerator):
    """Fake pulse generator that rounds timing writes to hardware step sizes."""

    @property
    @override
    def capabilities(self) -> PulseGeneratorCapabilities:
        return PulseGeneratorCapabilities(
            min_pulse_width=0.0,
            max_pulse_width=99.5,
            pulse_width_resolution=0.5,
            max_num_pulses=2,
            min_pulse_distance=0.0,
            max_pulse_distance=100.1,
            pulse_distance_resolution=0.7,
            min_trigger_delay=0.0,
            max_trigger_delay=655.35,
            trigger_delay_resolution=0.01,
            supported_trigger_modes=(RisingEdgeTrigger,),
        )

    @staticmethod
    def _quantize(value: float, step: float) -> float:
        return round(value / step) * step

    @override
    def _set_pulse_width(self, value: float | tuple[float, ...]) -> None:
        if isinstance(value, tuple):
            self._pulse_width = tuple(self._quantize(v, 0.5) for v in value)
        else:
            self._pulse_width = self._quantize(value, 0.5)

    @override
    def _set_pulse_distance(self, value: float | tuple[float, ...]) -> None:
        if isinstance(value, tuple):
            self._pulse_distance = tuple(self._quantize(v, 0.7) for v in value)
        else:
            self._pulse_distance = self._quantize(value, 0.7)

    @override
    def _set_trigger_delay(self, value: float) -> None:
        self._trigger_delay = self._quantize(value, 0.01)


class TestQuantizedPulseGeneratorContract(
    PulseGeneratorContractTests,
    MutablePulseWidthContractTests,
    MultiplePulsesContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
):
    """Verify contract tests accept drivers that round to declared resolution."""

    @pytest.fixture
    def pulse_generator(self) -> _QuantizedFakePulseGenerator:
        """Return a fresh quantized fake pulse generator."""
        return _QuantizedFakePulseGenerator()


class TestPulseGeneratorCapabilities:
    """Validation tests for :class:`PulseGeneratorCapabilities`."""

    def test_default_capabilities(self) -> None:
        """Verify default capability values are valid and capabilities are hashable."""
        caps = PulseGeneratorCapabilities()
        assert caps.max_num_pulses == 1
        assert caps.supported_trigger_modes == ()

        spec = TriggerModeSpec(EdgeTrigger, {"slope": "rising"})
        caps_with_spec = PulseGeneratorCapabilities(supported_trigger_modes=(spec,))
        assert hash(caps_with_spec) == hash(
            PulseGeneratorCapabilities(
                supported_trigger_modes=(
                    TriggerModeSpec(EdgeTrigger, {"slope": "rising"}),
                )
            )
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"min_pulse_width": -1.0},
            {"max_pulse_width": math.nan},
            {"pulse_width_resolution": math.inf},
            {"pulse_distance_resolution": -0.5},
            {"min_pulse_width": 20.0, "max_pulse_width": 10.0},
            {"min_pulse_distance": 50.0, "max_pulse_distance": 10.0},
            {"min_trigger_delay": 100.0, "max_trigger_delay": 50.0},
            {"max_num_pulses": 0},
        ],
    )
    def test_invalid_capability_values_raise(self, kwargs: dict[str, Any]) -> None:
        """Verify invalid numeric capability fields raise ``ValueError``."""
        with pytest.raises(ValueError):
            PulseGeneratorCapabilities(**kwargs)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"min_pulse_width": True},
            {"max_num_pulses": True},
            {"max_num_pulses": 2.5},
            {"supported_trigger_modes": [RisingEdgeTrigger]},
            {"supported_trigger_modes": (int,)},
            {"supported_trigger_modes": ("rising",)},
        ],
    )
    def test_invalid_capability_types_raise(self, kwargs: dict[str, Any]) -> None:
        """Verify wrong types in capability fields raise ``TypeError``."""
        with pytest.raises(TypeError):
            PulseGeneratorCapabilities(**kwargs)


class TestPulseGeneratorMixinEdgeCases:
    """Detailed validation tests for pulse generator mixin setters."""

    def test_individual_pulse_widths_and_distances(self) -> None:
        """Verify sequence values are validated against bounds and ``num_pulses``."""
        gen = _FullFakePulseGenerator(supports_individual=True)

        # Single-pulse mode rejects individual pulse distances
        with pytest.raises(ValueError, match="require num_pulses >= 2"):
            gen.pulse_distance = [15.0]

        gen.num_pulses = 3
        gen.pulse_width = [10, 20.5, 50]
        assert gen.pulse_width == (10.0, 20.5, 50.0)

        gen.pulse_distance = [15.0, 25.0]
        assert gen.pulse_distance == (15.0, 25.0)

        # Mismatched sequence lengths are rejected
        with pytest.raises(ValueError, match="Expected 3 pulse width"):
            gen.pulse_width = [10.0, 20.0]
        with pytest.raises(ValueError, match="Expected 2 pulse distance"):
            gen.pulse_distance = [15.0, 25.0, 35.0]

        # Resizing num_pulses works without resetting sequences to scalars first
        gen.num_pulses = 2
        gen.pulse_width = [10.0, 20.0]
        gen.pulse_distance = [15.0]
        assert gen.pulse_width == (10.0, 20.0)
        assert gen.pulse_distance == (15.0,)

        with pytest.raises(ValueError, match="must not be empty"):
            gen.pulse_width = []
        with pytest.raises(ValueError, match="out of bounds"):
            gen.pulse_width = [10.0, 500.0]

        target: Any = gen
        with pytest.raises(TypeError, match="real number"):
            target.pulse_width = "10"
        with pytest.raises(TypeError, match="real number"):
            target.pulse_width = True
        with pytest.raises(TypeError, match="real number"):
            target.pulse_width = [10.0, True]

    def test_individual_sequences_rejected_when_unsupported(self) -> None:
        """Verify sequences raise ``ValueError`` when individual mode is disabled."""
        gen = _FullFakePulseGenerator(supports_individual=False)
        with pytest.raises(ValueError, match="individual pulse widths"):
            gen.pulse_width = [10.0, 20.0]
        with pytest.raises(ValueError, match="individual pulse distances"):
            gen.pulse_distance = [20.0, 30.0]

    def test_trigger_mode_matching_rules_and_error_message(self) -> None:
        """Verify class, exact-instance, and spec matching plus error formatting."""
        gen = _FullFakePulseGenerator()

        # Class matcher: RisingEdgeTrigger
        mode1 = RisingEdgeTrigger(source="ext1")
        gen.trigger_mode = mode1
        assert gen.trigger_mode == mode1

        # Exact instance matcher: EdgeTrigger(slope="falling", coupling="DC")
        mode2 = EdgeTrigger(slope="falling", coupling="DC")
        gen.trigger_mode = mode2
        assert gen.trigger_mode == mode2

        # Exact instance rejects subclass or differing fields
        with pytest.raises(ValueError, match="not supported"):
            gen.trigger_mode = FallingEdgeTrigger()
        with pytest.raises(ValueError, match="not supported"):
            gen.trigger_mode = EdgeTrigger(slope="falling", coupling="AC")

        # Spec matcher with callable validator
        mode3 = Continuous(frequency=250.0)
        gen.trigger_mode = mode3
        assert gen.trigger_mode == mode3

        with pytest.raises(ValueError, match=r"Continuous\(frequency=<validator>\)"):
            gen.trigger_mode = Continuous(frequency=999.0)

        # Spec matcher with exact field constraint + wildcard fields
        mode4 = NthEdgeTrigger(count=5, slope="rising", level=1.8)
        gen.trigger_mode = mode4
        assert gen.trigger_mode == mode4

        with pytest.raises(ValueError, match="not supported"):
            gen.trigger_mode = NthEdgeTrigger(count=5, slope="falling")

        # Completely unsupported mode lists all supported entries clearly
        with pytest.raises(ValueError) as exc_info:
            gen.trigger_mode = UARTTrigger(pattern=0x55)
        msg = str(exc_info.value)
        assert "RisingEdgeTrigger" in msg
        assert "EdgeTrigger(" in msg
        assert "Continuous(frequency=<validator>)" in msg
        assert "NthEdgeTrigger(slope='rising')" in msg

    def test_class_and_spec_matchers_reject_subclasses(self) -> None:
        """Verify class and spec matchers do not silently accept subclasses."""

        class _EdgeOnlyPulseGenerator(_FullFakePulseGenerator):
            @property
            @override
            def capabilities(self) -> PulseGeneratorCapabilities:
                return PulseGeneratorCapabilities(
                    supported_trigger_modes=(
                        EdgeTrigger,
                        TriggerModeSpec(EdgeTrigger, {"slope": "rising"}),
                    ),
                )

        gen = _EdgeOnlyPulseGenerator()
        gen.trigger_mode = EdgeTrigger(slope="rising")
        with pytest.raises(ValueError, match="not supported"):
            gen.trigger_mode = NthEdgeTrigger(count=5, slope="rising")
        with pytest.raises(ValueError, match="not supported"):
            gen.trigger_mode = RisingEdgeTrigger()
