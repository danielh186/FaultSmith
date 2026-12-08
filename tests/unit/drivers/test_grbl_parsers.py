# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.positioning.grbl_parsers`."""

import pytest

from faultsmith.drivers.positioning.grbl_parsers import (
    parse_parameters,
    parse_parser_state,
    parse_status_report,
)


def test_parse_status_report_full() -> None:
    """Verify full GRBL status report parsing including MPos, Bf, FS, Ov, and WCO."""
    line = (
        "<Idle|MPos:2.000,-3.500,0.125|Bf:100,1023|"
        "FS:500,12000|Ov:100,90,80|WCO:1.000,2.000,3.000>"
    )
    status = parse_status_report(line)
    assert status.state == "Idle"
    assert status.mpos == [2.0, -3.5, 0.125]
    assert status.planner_buffer_available == 100
    assert status.rx_buffer_available == 1023
    assert status.current_feedrate == 500.0
    assert status.current_spindle_speed == 12000.0
    assert status.override_feed == 100
    assert status.override_rapid == 90
    assert status.override_spindle == 80
    assert status.wco == [1.0, 2.0, 3.0]


def test_parse_status_report_empty_raises() -> None:
    """Verify empty status lines raise :class:`ValueError`."""
    with pytest.raises(ValueError, match="Invalid status line"):
        parse_status_report("<>")


def test_parse_parameters_mixed_lines() -> None:
    """Verify ``$#`` parameter parsing for WCS, TLO, PRB, and HOME lines."""
    lines = [
        "[G54:1.000,2.000,3.000]",
        "[G59.1:-0.500,0.000,4.250]",
        "[TLO:0.100]",
        "[PRB:10.0,20.0,-5.0:1]",
        "[HOME:0.0,0.0,0.0:7]",
        "not a bracketed line",
    ]
    params = parse_parameters(lines)
    assert params.G54 == [1.0, 2.0, 3.0]
    assert params.G59_1 == [-0.5, 0.0, 4.25]
    assert params.TLO == [0.1]
    assert params.PRB == [10.0, 20.0, -5.0]
    assert params.probe_success is True
    assert params.HOME == [0.0, 0.0, 0.0]
    assert params.home_valid is True


def test_parse_parser_state_valid() -> None:
    """Verify ``$G`` parser state token classification."""
    state = parse_parser_state(
        "[GC:G0 G54 G17 G21 G90 G94 G49 G98 G50 M5 M7 M8 T2 F150 S1000]"
    )
    assert state.motion_mode == "G0"
    assert state.coordinate_system == "G54"
    assert state.plane == "G17"
    assert state.units == "G21"
    assert state.distance_mode == "G90"
    assert state.feed_rate_mode == "G94"
    assert state.tool_length_offset == "G49"
    assert state.canned_cycle_return_mode == "G98"
    assert state.scaling_mode == "G50"
    assert state.spindle_mode == "M5"
    assert state.coolant == {"M7", "M8"}
    assert state.tool == 2
    assert state.feedrate == 150.0
    assert state.spindle_speed == 1000.0


def test_parse_parser_state_invalid_raises() -> None:
    """Verify non-``[GC:...]`` strings raise :class:`ValueError`."""
    with pytest.raises(ValueError, match="Expected a '\\[GC:...\\]' line"):
        parse_parser_state("[MSG:hello]")
