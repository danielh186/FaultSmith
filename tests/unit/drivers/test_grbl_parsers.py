# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.positioning.grbl_parsers`."""

from __future__ import annotations

import pytest

from faultsmith.drivers.positioning.grbl_parsers import (
    WCS_CODES,
    parse_parameters,
    parse_parser_state,
    parse_settings,
    parse_status_report,
)


class TestParseStatusReport:
    """Tests for :func:`parse_status_report`."""

    def test_full_mpos_report(self) -> None:
        """Verify full status report parsing for MPos, Bf, FS, Ov, WCO, Pn, A, Ln."""
        line = (
            "  <Idle|MPos:2.000,-3.500,0.125|Bf:100,1023|"
            "FS:500,12000|Ov:100,90,80|WCO:1.000,2.000,3.000|Pn:XZ|A:S|Ln:42>  "
        )
        status = parse_status_report(line)
        assert status.state == "Idle"
        assert status.substate is None
        assert status.mpos == (2.0, -3.5, 0.125)
        assert status.wpos is None
        assert status.planner_buffer_available == 100
        assert status.rx_buffer_available == 1023
        assert status.current_feedrate == 500.0
        assert status.current_spindle_speed == 12000.0
        assert status.override_feed == 100
        assert status.override_rapid == 90
        assert status.override_spindle == 80
        assert status.wco == (1.0, 2.0, 3.0)
        assert status.pins == "XZ"
        assert status.accessories == "S"
        assert status.line_number == 42

    def test_wpos_and_substate_and_f_only(self) -> None:
        """Verify WPos is stored separately from MPos and sub-states are split."""
        status = parse_status_report("<Hold:0|WPos:1.0,2.0,-3.0|F:250.5|UnknownField>")
        assert status.state == "Hold"
        assert status.substate == 0
        assert status.mpos is None
        assert status.wpos == (1.0, 2.0, -3.0)
        assert status.current_feedrate == 250.5
        assert status.current_spindle_speed is None

    def test_four_axis_coordinates_extract_xyz(self) -> None:
        """Verify 4-axis coordinate tuples extract the primary (X, Y, Z) axes."""
        status = parse_status_report("<Run|MPos:1.0,2.0,-3.0,45.0>")
        assert status.mpos == (1.0, 2.0, -3.0)

    def test_malformed_status_lines_raise(self) -> None:
        """Verify missing brackets, empty state, bad numbers, and short coords raise."""
        for bad in (
            "<>",
            "Idle|MPos:0,0,0",
            "<:0|MPos:0,0,0>",
            "<Hold:abc|MPos:0,0,0>",
            "<Idle|MPos:1.0,2.0>",
            "<Idle|MPos:nan,0.0,0.0>",
            "<Idle|MPos:abc,0.0,0.0>",
        ):
            with pytest.raises(ValueError):
                parse_status_report(bad)


class TestParseParameters:
    """Tests for :func:`parse_parameters`."""

    def test_mixed_parameters_and_home_mask(self) -> None:
        """Verify ``$#`` parameter parsing for WCS, TLO, PRB, and HOME bitmasks."""
        lines = [
            "[G54:1.000,2.000,3.000]",
            "[G59.1:-0.500,0.000,4.250]",
            "[G92:0.100,0.200,0.300]",
            "[TLO:0.100]",
            "[PRB:10.0,20.0,-5.0:1]",
            "[HOME:0.0,0.0,0.0:7]",
            "[UNKNOWN:1,2,3]",
            "[NO_COLON]",
            "not a bracketed line",
        ]
        params = parse_parameters(lines)
        assert params.G54 == (1.0, 2.0, 3.0)
        assert params.G59_1 == (-0.5, 0.0, 4.25)
        assert params.G92 == (0.1, 0.2, 0.3)
        assert params.TLO == (0.1,)
        assert params.PRB == (10.0, 20.0, -5.0)
        assert params.probe_success is True
        assert params.HOME == (0.0, 0.0, 0.0)
        assert params.home_mask == 7
        assert params.home_valid is True

    def test_home_mask_partial_vs_4axis(self) -> None:
        """Verify 4-axis mask ``15`` is valid while partial mask ``3`` is not."""
        assert parse_parameters(["[HOME:0,0,0:15]"]).home_valid is True
        assert parse_parameters(["[HOME:0,0,0:3]"]).home_valid is False
        assert parse_parameters([]).home_valid is False

    def test_malformed_prb_and_home_raise(self) -> None:
        """Verify PRB/HOME lines missing their flag/mask delimiter raise ValueError."""
        with pytest.raises(ValueError, match="PRB"):
            parse_parameters(["[PRB:1.0,2.0,3.0]"])
        with pytest.raises(ValueError, match="HOME"):
            parse_parameters(["[HOME:1.0,2.0,3.0]"])


class TestParseParserState:
    """Tests for :func:`parse_parser_state`."""

    def test_valid_parser_state_all_groups(self) -> None:
        """Verify ``$G`` token classification across all modal groups."""
        state = parse_parser_state(
            "[GC:G38.2 G54 G17 G21 G90 G91.1 G94 G40 G49 G98 G50 M0 M5 M7 M8 T2 F150 S1000]"
        )
        assert state.motion_mode == "G38.2"
        assert state.coordinate_system == "G54"
        assert state.plane == "G17"
        assert state.units == "G21"
        assert state.distance_mode == "G90"
        assert state.arc_distance_mode == "G91.1"
        assert state.feed_rate_mode == "G94"
        assert state.cutter_comp == "G40"
        assert state.tool_length_offset == "G49"
        assert state.canned_cycle_return_mode == "G98"
        assert state.scaling_mode == "G50"
        assert state.program_mode == "M0"
        assert state.spindle_mode == "M5"
        assert state.coolant == frozenset({"M7", "M8"})
        assert state.tool == 2
        assert state.feedrate == 150.0
        assert state.spindle_speed == 1000.0
        assert WCS_CODES[1] == "G54"

    def test_invalid_parser_state_raises(self) -> None:
        """Verify non-``[GC:...]`` lines and malformed tokens raise ValueError."""
        with pytest.raises(ValueError, match="Expected a '\\[GC:...\\]' line"):
            parse_parser_state("[MSG:hello]")
        with pytest.raises(ValueError, match="tool token"):
            parse_parser_state("[GC:Tbad]")


class TestParseSettings:
    """Tests for :func:`parse_settings`."""

    def test_parse_grblhal_settings(self) -> None:
        """Verify ``$$`` parsing extracts travel, feedrate, accel, $10, and $22."""
        lines = [
            "$10=511",
            "$22=1",
            "$70=7",
            "$74=my-wifi-ssid",
            "$110=6000.000",
            "$111=6000.000",
            "$112=1500.000",
            "$120=500.000",
            "$121=500.000",
            "$122=200.000",
            "$130=194.000 (X max travel)",
            "$131=344.000",
            "$132=64.000",
            "ok",
            "$bad=1",
        ]
        settings = parse_settings(lines)
        assert settings.status_report_mask == 511
        assert settings.reports_mpos is True
        assert settings.homing_enabled is True
        assert settings.max_feedrate == (6000.0, 6000.0, 1500.0)
        assert settings.max_accel == (500.0, 500.0, 200.0)
        assert settings.max_travel == (194.0, 344.0, 64.0)
        assert settings.raw[70] == 7.0
        assert 74 not in settings.raw

    def test_parse_settings_missing_fields(self) -> None:
        """Verify partial/empty settings leave optional fields as None."""
        settings = parse_settings(["$10=0"])
        assert settings.reports_mpos is False
        assert settings.max_travel is None
        assert settings.max_accel is None
        assert settings.max_feedrate is None

        empty = parse_settings([])
        assert empty.reports_mpos is None
        assert empty.homing_enabled is None
