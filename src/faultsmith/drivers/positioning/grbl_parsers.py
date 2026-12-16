# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Pure parsers and immutable dataclasses for GRBL and grblHAL protocols.

This module translates raw textual responses from GRBL and grblHAL controllers
into frozen, strongly typed Python dataclasses:

* :func:`parse_status_report` — Real-time ``?`` status lines (``<Idle|...>``).
* :func:`parse_parameters` — ``$#`` parameter listings (WCS offsets, probe, home).
* :func:`parse_parser_state` — ``$G`` active modal G-code state (``[GC:...]``).
* :func:`parse_settings` — ``$$`` controller settings (travel, feedrate, accel).
"""

from __future__ import annotations

__doc_title__ = "GRBL Parsers"

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

from .geometry import Point3D

#: WCS G-codes indexed by coordinate system number (``0`` = machine, ``1..9`` = WCS).
WCS_CODES: Final[tuple[str, ...]] = (
    "",  # 0 - machine coordinates (G53, non-modal)
    "G54",  # 1
    "G55",  # 2
    "G56",  # 3
    "G57",  # 4
    "G58",  # 5
    "G59",  # 6
    "G59.1",  # 7
    "G59.2",  # 8
    "G59.3",  # 9
)

_MOTION_CODES: Final[frozenset[str]] = frozenset({"G0", "G1", "G2", "G3", "G80"})
_COORD_SYS_CODES: Final[frozenset[str]] = frozenset(WCS_CODES[1:])
_PLANE_CODES: Final[frozenset[str]] = frozenset({"G17", "G18", "G19"})
_UNIT_CODES: Final[frozenset[str]] = frozenset({"G20", "G21"})
_DISTANCE_CODES: Final[frozenset[str]] = frozenset({"G90", "G91"})
_FEED_RATE_CODES: Final[frozenset[str]] = frozenset({"G93", "G94", "G95"})
_CUTTER_COMP_CODES: Final[frozenset[str]] = frozenset({"G40", "G41", "G42"})
_TLO_CODES: Final[frozenset[str]] = frozenset({"G43", "G43.1", "G49"})
_CANNED_RET_CODES: Final[frozenset[str]] = frozenset({"G98", "G99"})
_SCALING_CODES: Final[frozenset[str]] = frozenset({"G50", "G51"})
_PROGRAM_CODES: Final[frozenset[str]] = frozenset({"M0", "M1", "M2", "M30"})
_SPINDLE_CODES: Final[frozenset[str]] = frozenset({"M3", "M4", "M5"})
_COOLANT_CODES: Final[frozenset[str]] = frozenset({"M7", "M8", "M9"})

#: Parameter keys mapped to :class:`GRBLParameters` coordinate fields.
_PARAM_COORD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "G54",
        "G55",
        "G56",
        "G57",
        "G58",
        "G59",
        "G59_1",
        "G59_2",
        "G59_3",
        "G28",
        "G30",
        "G92",
    }
)


def _parse_float(raw: str, context: str) -> float:
    """Parse a finite float from ``raw`` with contextual error reporting.

    Args:
        raw: Numeric substring to parse.
        context: Description of the field being parsed.

    Returns:
        Parsed finite ``float`` value.

    Raises:
        ValueError: If ``raw`` cannot be parsed as a finite float.
    """
    try:
        value = float(raw)
    except ValueError as err:
        raise ValueError(f"Invalid float for {context}: {raw!r}.") from err
    if not math.isfinite(value):
        raise ValueError(f"Non-finite float for {context}: {raw!r}.")
    return value


def _parse_int(raw: str, context: str) -> int:
    """Parse an integer from ``raw`` with contextual error reporting.

    Args:
        raw: Integer substring to parse.
        context: Description of the field being parsed.

    Returns:
        Parsed ``int`` value.

    Raises:
        ValueError: If ``raw`` cannot be parsed as an integer.
    """
    try:
        return int(raw)
    except ValueError as err:
        raise ValueError(f"Invalid integer for {context}: {raw!r}.") from err


def _parse_xyz(raw: str, context: str) -> Point3D:
    """Parse a comma-separated 3-axis coordinate string into a :data:`Point3D`.

    Controllers with more than 3 axes (e.g. XYZA) report additional trailing
    coordinates; this helper extracts the first three (X, Y, Z) while rejecting
    fewer than three coordinates.

    Args:
        raw: Comma-separated coordinate string (e.g. ``"1.000,-2.500,0.000"``).
        context: Description of the field being parsed.

    Returns:
        Three-element ``(x, y, z)`` tuple of finite floats.

    Raises:
        ValueError: If fewer than 3 values are present or any value is invalid.
    """
    parts = raw.split(",")
    if len(parts) < 3:
        raise ValueError(f"Expected at least 3 coordinates for {context}, got {raw!r}.")
    return (
        _parse_float(parts[0], f"{context}[X]"),
        _parse_float(parts[1], f"{context}[Y]"),
        _parse_float(parts[2], f"{context}[Z]"),
    )


@dataclass(frozen=True)
class GRBLStatus:
    """Immutable real-time status parsed from a GRBL ``?`` report."""

    #: Base state name (e.g. ``"Idle"``, ``"Run"``, ``"Hold"``, ``"Alarm"``).
    state: str

    #: Optional numeric sub-state (e.g. ``0`` for ``"Hold:0"``).
    substate: int | None = None

    #: Machine position ``(x, y, z)`` in mm, if reported via ``MPos:``.
    mpos: Point3D | None = None

    #: Work position ``(x, y, z)`` in mm, if reported via ``WPos:``.
    wpos: Point3D | None = None

    #: Work coordinate offset ``(x, y, z)`` in mm, if reported via ``WCO:``.
    wco: Point3D | None = None

    #: Available blocks in the motion planner buffer (``Bf:``).
    planner_buffer_available: int | None = None

    #: Available bytes in the serial RX buffer (``Bf:``).
    rx_buffer_available: int | None = None

    #: Current actual feedrate in mm/min (``FS:`` or ``F:``).
    current_feedrate: float | None = None

    #: Current actual spindle speed in RPM (``FS:``).
    current_spindle_speed: float | None = None

    #: Feedrate override percentage (``Ov:``).
    override_feed: int | None = None

    #: Rapid motion override percentage (``Ov:``).
    override_rapid: int | None = None

    #: Spindle speed override percentage (``Ov:``).
    override_spindle: int | None = None

    #: Active input pin flags (e.g. ``"XYZP"`` from ``Pn:``), if reported.
    pins: str | None = None

    #: Active accessory flags (e.g. ``"SFC"`` from ``A:``), if reported.
    accessories: str | None = None

    #: Active G-code line number (``Ln:``), if reported.
    line_number: int | None = None


@dataclass(frozen=True)
class GRBLParserState:
    """Immutable G-code modal parser state returned by ``$G``."""

    #: Modal group 1 — Motion (``G0``, ``G1``, ``G2``, ``G3``, ``G38.x``, ``G80``).
    motion_mode: str | None = None

    #: Modal group 2 — Plane selection (``G17``, ``G18``, ``G19``).
    plane: str | None = None

    #: Modal group 3 — Distance mode (``G90``, ``G91``).
    distance_mode: str | None = None

    #: Modal group 4 — Arc distance mode (``G91.1``).
    arc_distance_mode: str | None = None

    #: Modal group 5 — Feed-rate mode (``G93``, ``G94``, ``G95``).
    feed_rate_mode: str | None = None

    #: Modal group 6 — Units (``G20`` inches, ``G21`` mm).
    units: str | None = None

    #: Modal group 8 — Tool length offset (``G43``, ``G43.1``, ``G49``).
    tool_length_offset: str | None = None

    #: Modal group 9 — Cutter radius compensation (``G40``, ``G41``, ``G42``).
    cutter_comp: str | None = None

    #: Modal group 10 — Canned cycle return mode (``G98``, ``G99``).
    canned_cycle_return_mode: str | None = None

    #: Modal group 11 — Scaling (``G50``, ``G51``).
    scaling_mode: str | None = None

    #: Modal group 12 — Active work coordinate system (``G54``..``G59.3``).
    coordinate_system: str | None = None

    #: M-code modal group 4 — Program flow (``M0``, ``M1``, ``M2``, ``M30``).
    program_mode: str | None = None

    #: M-code modal group 7 — Spindle state (``M3``, ``M4``, ``M5``).
    spindle_mode: str | None = None

    #: M-code modal group 8 — Coolant flags (``M7`` and ``M8`` may coexist).
    coolant: frozenset[str] = field(default_factory=frozenset)

    #: Active tool number (``T<n>``).
    tool: int | None = None

    #: Modal programmed feedrate (``F<n>``).
    feedrate: float | None = None

    #: Modal programmed spindle speed (``S<n>``).
    spindle_speed: float | None = None


@dataclass(frozen=True)
class GRBLParameters:
    """Immutable G-code parameters returned by the ``$#`` command."""

    #: Work Coordinate System 1 offset ``(x, y, z)`` (``G54``).
    G54: Point3D | None = None

    #: Work Coordinate System 2 offset ``(x, y, z)`` (``G55``).
    G55: Point3D | None = None

    #: Work Coordinate System 3 offset ``(x, y, z)`` (``G56``).
    G56: Point3D | None = None

    #: Work Coordinate System 4 offset ``(x, y, z)`` (``G57``).
    G57: Point3D | None = None

    #: Work Coordinate System 5 offset ``(x, y, z)`` (``G58``).
    G58: Point3D | None = None

    #: Work Coordinate System 6 offset ``(x, y, z)`` (``G59``).
    G59: Point3D | None = None

    #: Work Coordinate System 7 offset ``(x, y, z)`` (``G59.1``).
    G59_1: Point3D | None = None

    #: Work Coordinate System 8 offset ``(x, y, z)`` (``G59.2``).
    G59_2: Point3D | None = None

    #: Work Coordinate System 9 offset ``(x, y, z)`` (``G59.3``).
    G59_3: Point3D | None = None

    #: ``G28`` stored reference position ``(x, y, z)``.
    G28: Point3D | None = None

    #: ``G30`` stored reference position ``(x, y, z)``.
    G30: Point3D | None = None

    #: ``G92`` temporary coordinate offset ``(x, y, z)``.
    G92: Point3D | None = None

    #: Tool length offset (1-element tuple in classic GRBL or multi-axis in grblHAL).
    TLO: tuple[float, ...] | None = None

    #: Last probe trigger position ``(x, y, z)``.
    PRB: Point3D | None = None

    #: Whether the last probe cycle succeeded.
    probe_success: bool | None = None

    #: Home position coordinates ``(x, y, z)`` (grblHAL extension).
    HOME: Point3D | None = None

    #: Raw axis homing bitmask from ``[HOME:x,y,z:mask]`` (bit 0=X, 1=Y, 2=Z).
    home_mask: int | None = None

    @property
    def home_valid(self) -> bool:
        """Whether all three primary axes (X, Y, Z) are homed."""
        return self.home_mask is not None and (self.home_mask & 0b111) == 0b111


@dataclass(frozen=True)
class GRBLSettings:
    """Immutable GRBL / grblHAL controller settings parsed from ``$$``."""

    #: Read-only mapping of numeric setting ID to float value (e.g. ``{130: 194.0}``).
    raw: Mapping[int, float] = field(default_factory=lambda: MappingProxyType({}))

    #: Status report options bitmask (``$10``). Bit 0 selects ``MPos`` vs ``WPos``.
    status_report_mask: int | None = None

    #: Whether homing cycle is enabled (``$22`` bit 0).
    homing_enabled: bool | None = None

    #: Maximum axis feedrates ``($110, $111, $112)`` in mm/min, if all three present.
    max_feedrate: Point3D | None = None

    #: Maximum axis accelerations ``($120-$122)`` in mm/s^2, if all present.
    max_accel: Point3D | None = None

    #: Maximum axis travel magnitudes ``($130-$132)`` in mm, if all present.
    max_travel: Point3D | None = None

    @property
    def reports_mpos(self) -> bool | None:
        """Whether ``$10`` is configured to report ``MPos`` (bit 0 set), or ``None``."""
        if self.status_report_mask is None:
            return None
        return bool(self.status_report_mask & 1)


def parse_status_report(status_line: str) -> GRBLStatus:
    """Parse a GRBL / grblHAL real-time status report (``<...>``).

    Args:
        status_line: Raw status line, for example
            ``"<Idle|MPos:2.000,-3.000,0.000|Bf:100,1023|FS:0,0|Ov:100,100,100>"``.

    Returns:
        Immutable :class:`GRBLStatus` populated from the report fields.

    Raises:
        ValueError: If the line lacks ``<...>`` framing, has an empty state,
            or contains malformed numeric fields.
    """
    stripped = status_line.strip()
    if not (stripped.startswith("<") and stripped.endswith(">")):
        raise ValueError(f"Invalid status line (expected '<...>'): {status_line!r}.")

    inner = stripped[1:-1]
    parts = inner.split("|")
    if not parts or not parts[0].strip():
        raise ValueError(f"Invalid status line (missing state): {status_line!r}.")

    raw_state = parts[0].strip()
    if ":" in raw_state:
        state_name, sub_raw = raw_state.split(":", 1)
        state = state_name.strip()
        if not state:
            raise ValueError(f"Invalid status state: {raw_state!r}.")
        substate: int | None = _parse_int(sub_raw.strip(), "state substate")
    else:
        state = raw_state
        substate = None

    mpos: Point3D | None = None
    wpos: Point3D | None = None
    wco: Point3D | None = None
    planner_buf: int | None = None
    rx_buf: int | None = None
    feedrate: float | None = None
    spindle: float | None = None
    ov_feed: int | None = None
    ov_rapid: int | None = None
    ov_spindle: int | None = None
    pins: str | None = None
    accessories: str | None = None
    line_number: int | None = None

    for part in parts[1:]:
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        if key == "MPos":
            mpos = _parse_xyz(value, "MPos")
        elif key == "WPos":
            wpos = _parse_xyz(value, "WPos")
        elif key == "WCO":
            wco = _parse_xyz(value, "WCO")
        elif key == "Bf":
            bf_vals = value.split(",")
            if len(bf_vals) >= 2:
                planner_buf = _parse_int(bf_vals[0], "Bf[planner]")
                rx_buf = _parse_int(bf_vals[1], "Bf[rx]")
        elif key == "FS":
            fs_vals = value.split(",")
            if len(fs_vals) >= 2:
                feedrate = _parse_float(fs_vals[0], "FS[feedrate]")
                spindle = _parse_float(fs_vals[1], "FS[spindle]")
        elif key == "F":
            feedrate = _parse_float(value, "F")
        elif key == "Ov":
            ov_vals = value.split(",")
            if len(ov_vals) >= 3:
                ov_feed = _parse_int(ov_vals[0], "Ov[feed]")
                ov_rapid = _parse_int(ov_vals[1], "Ov[rapid]")
                ov_spindle = _parse_int(ov_vals[2], "Ov[spindle]")
        elif key == "Pn":
            pins = value
        elif key == "A":
            accessories = value
        elif key == "Ln":
            line_number = _parse_int(value, "Ln")

    return GRBLStatus(
        state=state,
        substate=substate,
        mpos=mpos,
        wpos=wpos,
        wco=wco,
        planner_buffer_available=planner_buf,
        rx_buffer_available=rx_buf,
        current_feedrate=feedrate,
        current_spindle_speed=spindle,
        override_feed=ov_feed,
        override_rapid=ov_rapid,
        override_spindle=ov_spindle,
        pins=pins,
        accessories=accessories,
        line_number=line_number,
    )


def parse_parameters(lines: Sequence[str]) -> GRBLParameters:
    """Parse bracketed parameter lines returned by the ``$#`` command.

    Non-bracketed lines (such as blank lines or informational messages) are
    ignored.

    Args:
        lines: Sequence of response lines collected prior to ``ok``.

    Returns:
        Immutable :class:`GRBLParameters` instance.

    Raises:
        ValueError: If a recognized parameter line contains malformed numbers
            or missing delimiters.
    """
    coords: dict[str, Point3D] = {}
    tlo: tuple[float, ...] | None = None
    prb: Point3D | None = None
    probe_success: bool | None = None
    home: Point3D | None = None
    home_mask: int | None = None

    for raw_line in lines:
        line = raw_line.strip()
        if not (line.startswith("[") and line.endswith("]")):
            continue

        content = line[1:-1]
        if ":" not in content:
            continue

        key, value_str = content.split(":", 1)
        field_name = key.replace(".", "_")

        if key == "PRB":
            if ":" not in value_str:
                raise ValueError(f"Malformed PRB line (missing flag): {raw_line!r}.")
            coords_part, flag_part = value_str.rsplit(":", 1)
            prb = _parse_xyz(coords_part, "PRB")
            probe_success = flag_part.strip() == "1"
        elif key == "HOME":
            if ":" not in value_str:
                raise ValueError(f"Malformed HOME line (missing mask): {raw_line!r}.")
            coords_part, flag_part = value_str.rsplit(":", 1)
            home = _parse_xyz(coords_part, "HOME")
            home_mask = _parse_int(flag_part.strip(), "HOME mask")
        elif key == "TLO":
            raw_tlo = value_str.lstrip("XYZxyz")
            tlo = tuple(
                _parse_float(v.strip(), "TLO") for v in raw_tlo.split(",") if v.strip()
            )
        elif field_name in _PARAM_COORD_KEYS:
            coords[field_name] = _parse_xyz(value_str, key)

    return GRBLParameters(
        G54=coords.get("G54"),
        G55=coords.get("G55"),
        G56=coords.get("G56"),
        G57=coords.get("G57"),
        G58=coords.get("G58"),
        G59=coords.get("G59"),
        G59_1=coords.get("G59_1"),
        G59_2=coords.get("G59_2"),
        G59_3=coords.get("G59_3"),
        G28=coords.get("G28"),
        G30=coords.get("G30"),
        G92=coords.get("G92"),
        TLO=tlo,
        PRB=prb,
        probe_success=probe_success,
        HOME=home,
        home_mask=home_mask,
    )


def parse_parser_state(line: str) -> GRBLParserState:
    """Parse the ``[GC:...]`` modal parser state line returned by ``$G``.

    Args:
        line: Raw bracketed line, e.g.
            ``"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]"``.

    Returns:
        Immutable :class:`GRBLParserState` instance.

    Raises:
        ValueError: If ``line`` is not framed as ``[GC:...]`` or contains
            malformed ``T``/``F``/``S`` numeric tokens.
    """
    stripped = line.strip()
    if not (stripped.startswith("[GC:") and stripped.endswith("]")):
        raise ValueError(f"Expected a '[GC:...]' line, got: {line!r}.")

    tokens = stripped[4:-1].split()
    motion_mode: str | None = None
    plane: str | None = None
    distance_mode: str | None = None
    arc_distance_mode: str | None = None
    feed_rate_mode: str | None = None
    units: str | None = None
    tool_length_offset: str | None = None
    cutter_comp: str | None = None
    canned_cycle_return_mode: str | None = None
    scaling_mode: str | None = None
    coordinate_system: str | None = None
    program_mode: str | None = None
    spindle_mode: str | None = None
    coolant: set[str] = set()
    tool: int | None = None
    feedrate: float | None = None
    spindle_speed: float | None = None

    for tok in tokens:
        upper = tok.upper()
        if upper in _MOTION_CODES or upper.startswith("G38."):
            motion_mode = upper
        elif upper in _COORD_SYS_CODES:
            coordinate_system = upper
        elif upper in _PLANE_CODES:
            plane = upper
        elif upper in _UNIT_CODES:
            units = upper
        elif upper == "G91.1":
            arc_distance_mode = upper
        elif upper in _DISTANCE_CODES:
            distance_mode = upper
        elif upper in _FEED_RATE_CODES:
            feed_rate_mode = upper
        elif upper in _CUTTER_COMP_CODES:
            cutter_comp = upper
        elif upper in _TLO_CODES:
            tool_length_offset = upper
        elif upper in _CANNED_RET_CODES:
            canned_cycle_return_mode = upper
        elif upper in _SCALING_CODES:
            scaling_mode = upper
        elif upper in _PROGRAM_CODES:
            program_mode = upper
        elif upper in _SPINDLE_CODES:
            spindle_mode = upper
        elif upper in _COOLANT_CODES:
            coolant.add(upper)
        elif upper.startswith("T"):
            tool = _parse_int(upper[1:], "tool token")
        elif upper.startswith("F"):
            feedrate = _parse_float(upper[1:], "feedrate token")
        elif upper.startswith("S"):
            spindle_speed = _parse_float(upper[1:], "spindle speed token")

    return GRBLParserState(
        motion_mode=motion_mode,
        plane=plane,
        distance_mode=distance_mode,
        arc_distance_mode=arc_distance_mode,
        feed_rate_mode=feed_rate_mode,
        units=units,
        tool_length_offset=tool_length_offset,
        cutter_comp=cutter_comp,
        canned_cycle_return_mode=canned_cycle_return_mode,
        scaling_mode=scaling_mode,
        coordinate_system=coordinate_system,
        program_mode=program_mode,
        spindle_mode=spindle_mode,
        coolant=frozenset(coolant),
        tool=tool,
        feedrate=feedrate,
        spindle_speed=spindle_speed,
    )


def parse_settings(lines: Sequence[str]) -> GRBLSettings:
    """Parse ``$<id>=<value>`` controller settings returned by ``$$``.

    Non-setting lines (such as blank lines or comments) are ignored. Non-numeric
    grblHAL string settings (such as network hostnames or SSIDs) are also
    skipped cleanly.

    Args:
        lines: Sequence of response lines collected prior to ``ok``.

    Returns:
        Immutable :class:`GRBLSettings` instance with both the full numeric
        mapping and typed motion/status fields.
    """
    raw_map: dict[int, float] = {}
    for raw_line in lines:
        line = raw_line.strip()
        if not line.startswith("$") or "=" not in line:
            continue
        key_str, val_str = line[1:].split("=", 1)
        if not key_str.isdigit():
            continue
        # Strip optional inline comment (e.g. "$130=194.000 (X max travel)")
        val_token = val_str.strip().split()[0] if val_str.strip() else ""
        try:
            num = float(val_token)
        except ValueError:
            continue
        if math.isfinite(num):
            raw_map[int(key_str)] = num

    def _triple(base_id: int) -> Point3D | None:
        if base_id in raw_map and (base_id + 1) in raw_map and (base_id + 2) in raw_map:
            vals = (raw_map[base_id], raw_map[base_id + 1], raw_map[base_id + 2])
            if all(v > 0 for v in vals):
                return vals
        return None

    status_mask = int(raw_map[10]) if 10 in raw_map else None
    homing_enabled = bool(int(raw_map[22]) & 1) if 22 in raw_map else None

    return GRBLSettings(
        raw=MappingProxyType(raw_map),
        status_report_mask=status_mask,
        homing_enabled=homing_enabled,
        max_feedrate=_triple(110),
        max_accel=_triple(120),
        max_travel=_triple(130),
    )


__all__ = [
    "GRBLParameters",
    "GRBLParserState",
    "GRBLSettings",
    "GRBLStatus",
    "WCS_CODES",
    "parse_parameters",
    "parse_parser_state",
    "parse_settings",
    "parse_status_report",
]
