# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Positioning stage interfaces, 3D geometry, and GRBL protocol parsers."""

from __future__ import annotations

from .geometry import (
    BoundingBox,
    OptionalPoint3D,
    PlannedSegment,
    Point3D,
    intersect_segment_aabb,
    is_segment_unsafe,
    plan_move_segments,
    validate_axis_sequence,
    validate_optional_point3d,
    validate_point3d,
)
from .grbl_parsers import (
    WCS_CODES,
    GRBLParameters,
    GRBLParserState,
    GRBLSettings,
    GRBLStatus,
    parse_parameters,
    parse_parser_state,
    parse_settings,
    parse_status_report,
)
from .xyz_stage import (
    AlarmError,
    NotHomedError,
    OutOfTravelError,
    PositioningError,
    SafetyZoneError,
    StageState,
    XYZStage,
    XYZStageCapabilities,
    XYZStageConfig,
)

__all__ = [
    "AlarmError",
    "BoundingBox",
    "GRBLParameters",
    "GRBLParserState",
    "GRBLSettings",
    "GRBLStatus",
    "NotHomedError",
    "OptionalPoint3D",
    "OutOfTravelError",
    "PlannedSegment",
    "Point3D",
    "PositioningError",
    "SafetyZoneError",
    "StageState",
    "WCS_CODES",
    "XYZStage",
    "XYZStageCapabilities",
    "XYZStageConfig",
    "intersect_segment_aabb",
    "is_segment_unsafe",
    "parse_parameters",
    "parse_parser_state",
    "parse_settings",
    "parse_status_report",
    "plan_move_segments",
    "validate_axis_sequence",
    "validate_optional_point3d",
    "validate_point3d",
]
