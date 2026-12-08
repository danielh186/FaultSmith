# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.signal_generation.trigger_modes`."""

from faultsmith.drivers.signal_generation.trigger_modes import (
    Continuous,
    EdgeTrigger,
    TriggerMode,
)


def test_continuous_defaults_and_on_change_callback() -> None:
    """Verify public field mutation fires ``_on_change`` while private fields do not."""
    mode = Continuous(frequency=10.0)
    notifications: list[float] = []

    def _cb(updated: TriggerMode) -> None:
        assert isinstance(updated, Continuous)
        notifications.append(updated.frequency)

    mode._on_change = _cb
    assert notifications == []

    mode.frequency = 25.5
    assert notifications == [25.5]


def test_edge_trigger_defaults_and_mutation() -> None:
    """Verify ``EdgeTrigger`` defaults and callback notification on field update."""
    mode = EdgeTrigger(source="ext1")
    assert mode.source == "ext1"
    assert mode.slope == "rising"
    assert mode.coupling == "DC"

    calls = 0

    def _cb(_updated: TriggerMode) -> None:
        nonlocal calls
        calls += 1

    mode._on_change = _cb
    mode.slope = "falling"
    mode.coupling = "AC"
    assert calls == 2
