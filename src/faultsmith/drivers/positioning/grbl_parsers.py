"""Parsers and dataclasses for handling GRBL and grblHAL controller protocols.

This module provides typed data structures and parsing functions for translating
raw textual responses from a GRBL controller (such as status reports, parameter
listings, and parser states) into structured Python objects.
"""

from dataclasses import dataclass, field
from typing import Final, Optional


@dataclass
class GRBLStatus:
    """Data structure representing the real-time status of the GRBL controller.

    Attributes:
        mpos: Machine position coordinates `[X, Y, Z]` if reported.
        wco: Work Coordinate Offset coordinates `[X, Y, Z]` if reported.
        state: Current operational state (e.g., 'Idle', 'Run', 'Hold', 'Alarm').
        planner_buffer_available: Number of blocks available in the planner buffer.
        rx_buffer_available: Number of bytes available in the serial receive buffer.
        current_feedrate: Current actual feed rate.
        current_spindle_speed: Current actual spindle speed.
        override_feed: Feed rate override percentage.
        override_rapid: Rapid motion override percentage.
        override_spindle: Spindle speed override percentage.
    """

    mpos: Optional[list[float]] = None
    wco: Optional[list[float]] = None
    state: Optional[str] = None
    planner_buffer_available: Optional[int] = None
    rx_buffer_available: Optional[int] = None
    current_feedrate: Optional[float] = None
    current_spindle_speed: Optional[float] = None
    override_feed: Optional[int] = None
    override_rapid: Optional[int] = None
    override_spindle: Optional[int] = None


@dataclass
class GRBLParserState:
    """Parsed G-code parser state returned by the $G command.

    Each field corresponds to one modal group. Only one code per group
    is active at a time, except `coolant` which can hold both M7 and M8
    simultaneously.

    Example controller response::

        [GC:G0 G54 G17 G21 G90 G94 G49 G98 G50 M5 M9 T0 F0 S0.]

    Attributes:
        motion_mode: G-code Modal group 1 (Motion) - e.g., G0, G1, G2, G3, G38.x, G80.
        plane: G-code Modal group 2 (Plane selection) - e.g., G17, G18, G19.
        distance_mode: G-code Modal group 3 (Distance mode) - e.g., G90, G91.
        arc_distance_mode: G-code Modal group 4 (Arc distance mode) - grblHAL extension, e.g., G91.1.
        feed_rate_mode: G-code Modal group 5 (Feed-rate mode) - e.g., G93, G94, G95.
        units: G-code Modal group 6 (Units) - e.g., G20 (inch), G21 (mm).
        tool_length_offset: G-code Modal group 8 (Tool length offset) - e.g., G43, G43.1, G49.
        cutter_comp: G-code Modal group 9 (Cutter radius comp) - e.g., G40, G41, G42.
        canned_cycle_return_mode: G-code Modal group 10 (Return mode) - e.g., G98, G99.
        scaling_mode: G-code Modal group 11 (Scaling) - e.g., G50, G51.
        coordinate_system: G-code Modal group 12 (Coordinate system) - e.g., G54 to G59.3.
        program_mode: M-code Modal group 4 (Stopping/flow) - e.g., M0, M1, M2, M30.
        spindle_mode: M-code Modal group 7 (Spindle) - e.g., M3, M4, M5.
        coolant: M-code Modal group 8 (Coolant) - subset of {M7, M8, M9}.
        tool: Non-modal, currently active tool number (T<n>).
        feedrate: Non-modal, current configured feedrate (F<n>).
        spindle_speed: Non-modal, current configured spindle speed (S<n>).
    """

    # G-code Modal group 1 – Motion
    motion_mode: Optional[str] = None  # G0, G1, G2, G3, G38.x, G80

    # G-code Modal group 2 – Plane selection
    plane: Optional[str] = None  # G17 | G18 | G19

    # G-code Modal group 3 – Distance mode
    distance_mode: Optional[str] = None  # G90 | G91

    # G-code Modal group 4 – Arc distance mode (grblHAL)
    arc_distance_mode: Optional[str] = None  # G91.1

    # G-code Modal group 5 – Feed-rate mode
    feed_rate_mode: Optional[str] = None  # G93 | G94 | G95

    # G-code Modal group 6 – Units
    units: Optional[str] = None  # G20 (inch) | G21 (mm)

    # G-code Modal group 8 – Tool length offset
    tool_length_offset: Optional[str] = None  # G43 | G43.1 | G49

    # G-code Modal group 9 – Cutter radius compensation
    cutter_comp: Optional[str] = None  # G40 | G41 | G42

    # G-code Modal group 10 - Return mode in canned cycles
    canned_cycle_return_mode: Optional[str] = None  # G98 | G99

    # G-code Modal group 11 - Scaling
    scaling_mode: Optional[str] = None  # G50 | G51

    # G-code Modal group 12 – Coordinate system
    coordinate_system: Optional[str] = None  # G54 … G59.3

    # M-code Modal group 4 – Stopping / program flow
    program_mode: Optional[str] = None  # M0 | M1 | M2 | M30

    # M-code Modal group 7 – Spindle
    spindle_mode: Optional[str] = None  # M3 | M4 | M5

    # M-code Modal group 8 – Coolant (M7 + M8 can be active simultaneously)
    coolant: set[str] = field(default_factory=set)  # subset of {M7, M8, M9}

    # Non-modal values
    tool: Optional[int] = None  # T<n>
    feedrate: Optional[float] = None  # F<n>
    spindle_speed: Optional[float] = None  # S<n>


@dataclass
class GRBLParameters:
    """Parsed G-code parameters returned by the $# command (current WCOs).

    Each work coordinate system (WCS) field holds an [X, Y, Z] offset list.
    TLO (Tool Length Offset) is a single float.
    PRB (last probe position) is an [X, Y, Z] list; probe_success is its flag.

    Fields not present in the controller response remain None.

    Attributes:
        G54: Work Coordinate System setup 1 `[X, Y, Z]`.
        G55: Work Coordinate System setup 2 `[X, Y, Z]`.
        G56: Work Coordinate System setup 3 `[X, Y, Z]`.
        G57: Work Coordinate System setup 4 `[X, Y, Z]`.
        G58: Work Coordinate System setup 5 `[X, Y, Z]`.
        G59: Work Coordinate System setup 6 `[X, Y, Z]`.
        G59_1: Work Coordinate System setup 7 `[X, Y, Z]`.
        G59_2: Work Coordinate System setup 8 `[X, Y, Z]`.
        G59_3: Work Coordinate System setup 9 `[X, Y, Z]`.
        G28: Coordinate offset for G28 reference position `[X, Y, Z]`.
        G30: Coordinate offset for G30 reference position `[X, Y, Z]`.
        G92: Coordinate offset for G92 coordinate system `[X, Y, Z]`.
        TLO: Tool length offset. Often 3-axis `[X, Y, Z]` in grblHAL, or scalar in classic GRBL.
        PRB: Last probe position coordinates `[X, Y, Z]`.
        probe_success: True if the last probe operation was successful, False otherwise.
        HOME: Home position coordinates `[X, Y, Z]` (grblHAL specific).
        home_valid: True if the reported home position is valid, False otherwise.
    """

    # Work Coordinate System offsets (G54-G59.3)
    G54: Optional[list[float]] = None
    G55: Optional[list[float]] = None
    G56: Optional[list[float]] = None
    G57: Optional[list[float]] = None
    G58: Optional[list[float]] = None
    G59: Optional[list[float]] = None
    G59_1: Optional[list[float]] = None  # G59.1
    G59_2: Optional[list[float]] = None  # G59.2
    G59_3: Optional[list[float]] = None  # G59.3

    # Reference / offset parameters
    G28: Optional[list[float]] = None
    G30: Optional[list[float]] = None
    G92: Optional[list[float]] = None

    # Tool length offset (often 3-axis [X, Y, Z] in grblHAL, or single Z scalar)
    TLO: Optional[list[float]] = None

    # Last probe position and success flag
    PRB: Optional[list[float]] = None
    probe_success: Optional[bool] = None

    # Home position and valid flag
    HOME: Optional[list[float]] = None
    home_valid: Optional[bool] = None


# WCS G-codes indexed by coordinate_system number (0 = machine, 1-9 = WCS)
WCS_CODES: Final[list[str]] = [
    "",  # 0 - machine (G53, non-modal, applied per-move)
    "G54",  # 1
    "G55",  # 2
    "G56",  # 3
    "G57",  # 4
    "G58",  # 5
    "G59",  # 6
    "G59.1",  # 7
    "G59.2",  # 8
    "G59.3",  # 9
]


def parse_status_report(status_line: str) -> GRBLStatus:
    """Parse a GRBL real-time status report and return a GRBLStatus dataclass.

    GRBL status reports are enclosed in angle brackets and contain multiple fields separated by pipes.
    This method extracts the following information:

    * Machine State: The current operational state (e.g., 'Idle', 'Run', 'Hold', 'Alarm').
    * Position (MPos): The current X, Y, and Z coordinates. The controller should be
        configured to report machine position instead of work position ($10=511).
    * Buffer State (Bf): Contains two values. The first is the number of available blocks in the
        planner buffer. The second is the number of available bytes in the serial receive buffer.
    * Real-time Feed and Speed (FS or F): The current actual feed rate and spindle speed.
        Depending on GRBL settings, this might just be 'F' for feed rate alone.
    * Overrides (Ov): The current override percentages applied to the feed rate, rapid motion,
        and spindle speed, in that order.

    Args:
        status_line (str): Raw status report string from the controller.
            Example: '<Idle|MPos:2.000,-3.000,0.000|Bf:100,1023|FS:0,0|Ov:100,100,100>'

    Returns:
        GRBLStatus: Populated dataclass containing the parsed status, or None if parsing fails.

    Raises:
        ValueError: If the status line is unexpectedly empty or malformed.
        RuntimeError: If the controller reports WPos instead of MPos (as $10 should be set to 511).
    """
    clean_line = status_line.strip("<>")
    parts = clean_line.split("|")

    if not parts or not parts[0]:
        raise ValueError(f"Invalid status line: `{status_line}`")

    status = GRBLStatus()
    status.state = parts[0]

    for i in range(1, len(parts)):
        part = parts[i]
        # Parse Position (MPos or WPos)
        if part.startswith("MPos:") or part.startswith("WPos:"):
            status.mpos = [float(c) for c in part.split(":")[1].split(",")]

        elif part.startswith("WPos:"):
            raise RuntimeError(
                "Controller returned WPos instead of MPos, which is unsupported. "
                "Set $10 to report machine position."
            )

        # Parse Buffer State
        elif part.startswith("Bf:"):
            buffers = part.split(":")[1].split(",")
            if len(buffers) >= 2:
                status.planner_buffer_available = int(buffers[0])
                status.rx_buffer_available = int(buffers[1])

        # Parse Real-time Feed and Speed
        elif part.startswith("FS:"):
            fs_vals = part.split(":")[1].split(",")
            if len(fs_vals) >= 2:
                status.current_feedrate = float(fs_vals[0])
                status.current_spindle_speed = float(fs_vals[1])

        elif part.startswith("F:"):
            status.current_feedrate = float(part.split(":")[1])

        # Parse Overrides
        elif part.startswith("Ov:"):
            ov_vals = part.split(":")[1].split(",")
            if len(ov_vals) >= 3:
                status.override_feed = int(ov_vals[0])
                status.override_rapid = int(ov_vals[1])
                status.override_spindle = int(ov_vals[2])

        # Parse Work Coordinate Offset (if present)
        elif part.startswith("WCO:"):
            status.wco = [float(c) for c in part.split(":")[1].split(",")]

    return status


def parse_parameters(lines: list[str]) -> GRBLParameters:
    """Parse all bracketed parameter lines from a $# response.

    Accepts the full list of response lines (as collected before the 'ok'
    terminator) and returns a fully populated GRBLParameters object.

    Each line is expected in one of these formats:
        [G54:0.000,0.000,0.000]     -> three-axis WCS/reference offset
        [TLO:0.000]                 -> scalar tool length offset
        [PRB:0.000,0.000,0.000:1]  -> probe position + success flag

    Lines that are not bracketed parameter lines (e.g. empty lines) are
    silently ignored.

    Args:
        lines (list[str]): Response lines collected from the controller,
            e.g. ['[G54:0.000,0.000,0.000]', '[TLO:0.000]', ...].

    Returns:
        GRBLParameters: Fully populated dataclass. Fields not present in
            the response remain None.
    """
    params = GRBLParameters()

    for line in lines:
        if not (line.startswith("[") and line.endswith("]")):
            continue

        content = line.strip("[]")
        if ":" not in content:
            continue

        key, value_str = content.split(":", 1)

        # Normalise key: 'G59.1' -> 'G59_1' to match dataclass field names
        field_name = key.replace(".", "_")

        if key == "PRB":
            # Format: 'x,y,z:flag'
            coords_part, _, flag_part = value_str.rpartition(":")
            params.PRB = [float(v) for v in coords_part.split(",")]
            params.probe_success = flag_part.strip() == "1"

        elif key == "HOME":
            # Format: 'x,y,z:flag' (grblHAL extension)
            coords_part, _, flag_part = value_str.rpartition(":")
            params.HOME = [float(v) for v in coords_part.split(",")]
            params.home_valid = flag_part.strip() == "1"

        elif key == "TLO":
            # Format: 'x,y,z' string in grblHAL, or scalar in classic GRBL
            raw = value_str.lstrip("XYZxyz")
            params.TLO = [float(v) for v in raw.split(",")]

        else:
            # Format: 'x,y,z'
            if hasattr(params, field_name):
                setattr(params, field_name, [float(v) for v in value_str.split(",")])

    return params


def parse_parser_state(line: str) -> GRBLParserState:
    """Parse the single '[GC:...]' line returned by $G.

    Token classification rules (mirrors GRBL modal-group table):

    =========== ===========================================================
    Token(s)    Field
    =========== ===========================================================
    G0..G3,     motion_mode
    G38.x, G80
    G54..G59.3  coordinate_system
    G17..G19    plane
    G20, G21    units
    G90, G91    distance_mode
    G91.1       arc_distance_mode
    G93..G95    feed_rate_mode
    G40..G42    cutter_comp
    G43, G43.1, tool_length_offset
    G49
    G98, G99    canned_cycle_return_mode
    G50, G51    scaling_mode
    M0..M2, M30 program_mode
    M3..M5      spindle_mode
    M7, M8, M9  coolant  (set - M7 & M8 may coexist)
    T<n>        tool  (int)
    F<n>        feedrate  (float)
    S<n>        spindle_speed  (float)
    =========== ===========================================================

    Args:
        line (str): Raw bracketed line, e.g. '[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]'.

    Returns:
        GRBLParserState: Populated dataclass.

    Raises:
        ValueError: If the line is not a valid [GC:...] response.
    """
    content = line.strip("[]")
    if not content.startswith("GC:"):
        raise ValueError(f"Expected a '[GC:...]' line, got: `{line}`")

    tokens = content.removeprefix("GC:").split()
    state = GRBLParserState()

    _MOTION = {"G0", "G1", "G2", "G3", "G80"}
    _COORD_SYS = {"G54", "G55", "G56", "G57", "G58", "G59", "G59.1", "G59.2", "G59.3"}
    _PLANE = {"G17", "G18", "G19"}
    _UNITS = {"G20", "G21"}
    _DIST = {"G90", "G91"}
    _FEED_RATE = {"G93", "G94", "G95"}
    _CUTTER_COMP = {"G40", "G41", "G42"}
    _TLO = {"G43", "G43.1", "G49"}
    _CANNED_RET = {"G98", "G99"}
    _SCALING = {"G50", "G51"}
    _PROGRAM = {"M0", "M1", "M2", "M30"}
    _SPINDLE = {"M3", "M4", "M5"}
    _COOLANT = {"M7", "M8", "M9"}

    for tok in tokens:
        upper = tok.upper()

        if upper in _MOTION or upper.startswith("G38."):
            state.motion_mode = upper
        elif upper in _COORD_SYS:
            state.coordinate_system = upper
        elif upper in _PLANE:
            state.plane = upper
        elif upper in _UNITS:
            state.units = upper
        elif upper == "G91.1":
            state.arc_distance_mode = upper
        elif upper in _DIST:
            state.distance_mode = upper
        elif upper in _FEED_RATE:
            state.feed_rate_mode = upper
        elif upper in _CUTTER_COMP:
            state.cutter_comp = upper
        elif upper in _TLO:
            state.tool_length_offset = upper
        elif upper in _CANNED_RET:
            state.canned_cycle_return_mode = upper
        elif upper in _SCALING:
            state.scaling_mode = upper
        elif upper in _PROGRAM:
            state.program_mode = upper
        elif upper in _SPINDLE:
            state.spindle_mode = upper
        elif upper in _COOLANT:
            state.coolant.add(upper)
        elif upper.startswith("T"):
            state.tool = int(upper.removeprefix("T"))
        elif upper.startswith("F"):
            state.feedrate = float(upper.removeprefix("F"))
        elif upper.startswith("S"):
            state.spindle_speed = float(upper.removeprefix("S"))

    return state
