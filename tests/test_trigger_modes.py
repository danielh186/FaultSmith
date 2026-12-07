# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for trigger modes."""

import pytest

from faultsmith.drivers.signal_generation.pulse_generator import (
    PulseGenerator,
    PulseGeneratorCapabilities,
)
from faultsmith.drivers.signal_generation.trigger_modes import (
    Continuous,
    EdgeTrigger,
    RisingEdgeTrigger,
    TriggerMode,
)


class DummyPulseGenerator(PulseGenerator):
    """Dummy pulse generator for testing."""

    def __init__(self, capabilities: PulseGeneratorCapabilities) -> None:
        """Initialize the dummy pulse generator.

        Args:
            capabilities: The capabilities to use.
        """
        self._caps = capabilities
        self._trigger_mode: TriggerMode = Continuous(frequency=1000)

    def arm(self) -> None:
        """Arm the dummy generator."""
        pass

    def disarm(self) -> None:
        """Disarm the dummy generator."""
        pass

    @property
    def is_armed(self) -> bool:
        """Return armed status."""
        return False

    @property
    def _capabilities(self) -> PulseGeneratorCapabilities:
        """Return the capabilities."""
        return self._caps

    def _get_pulse_width(self) -> float | list[float]:
        """Return pulse width."""
        return 10.0

    def _get_trigger_mode(self) -> TriggerMode:
        """Return active trigger mode."""
        return self._trigger_mode

    def _set_trigger_mode(self, value: TriggerMode) -> None:
        """Set the active trigger mode.

        Args:
            value: The trigger mode to set.
        """
        self._trigger_mode = value

    def _get_trigger_delay(self) -> float:
        """Return trigger delay."""
        return 0.0


def test_rising_edge_trigger_defaults() -> None:
    """Test the default values of RisingEdgeTrigger."""
    trigger = RisingEdgeTrigger()
    assert trigger.slope == "rising"
    assert trigger.coupling == "DC"
    assert trigger.source is None
    assert trigger.holdoff is None
    assert trigger.level is None
    assert isinstance(trigger, EdgeTrigger)


def test_rising_edge_trigger_custom() -> None:
    """Test RisingEdgeTrigger with custom arguments."""
    trigger = RisingEdgeTrigger(source="ext1", level=1.5, coupling="AC")
    assert trigger.slope == "rising"
    assert trigger.source == "ext1"
    assert trigger.coupling == "AC"
    assert trigger.level == 1.5
    assert trigger.holdoff is None
    assert isinstance(trigger, EdgeTrigger)


def test_pulse_generator_trigger_mode_type_validation() -> None:
    """Test validation of trigger mode types."""
    caps = PulseGeneratorCapabilities(
        supported_trigger_modes=[Continuous, RisingEdgeTrigger]
    )
    pg = DummyPulseGenerator(caps)

    # These should pass (RisingEdgeTrigger auto-instantiates or instantiates successfully)
    pg.trigger_mode = Continuous(frequency=100.0)
    pg.trigger_mode = RisingEdgeTrigger

    # This should fail because EdgeTrigger itself is not supported
    with pytest.raises(ValueError) as excinfo:
        pg.trigger_mode = EdgeTrigger(slope="falling")
    assert "is not supported by this hardware" in str(excinfo.value)


def test_pulse_generator_trigger_mode_parameter_validation() -> None:
    """Test validation of trigger mode parameters using template instances."""
    # Define a template instance with slope forced to rising
    caps = PulseGeneratorCapabilities(
        supported_trigger_modes=[
            Continuous,
            EdgeTrigger(slope="rising"),
        ]
    )
    pg = DummyPulseGenerator(caps)

    # Setting a matching EdgeTrigger should work
    pg.trigger_mode = EdgeTrigger()
    assert pg.trigger_mode.slope == "rising"

    # Setting an EdgeTrigger with slope="falling" should fail
    with pytest.raises(ValueError) as excinfo:
        pg.trigger_mode = EdgeTrigger(slope="falling")
    assert "is not supported by this hardware" in str(excinfo.value)

    # Setting to a supported class type should work
    pg.trigger_mode = Continuous(frequency=500.0)

    # Live updates: setting supported EdgeTrigger then changing to unsupported parameters
    pg.trigger_mode = EdgeTrigger(slope="rising")
    with pytest.raises(ValueError) as excinfo:
        pg.trigger_mode.slope = "falling"
    assert "is not supported by this hardware" in str(excinfo.value)
