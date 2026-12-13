# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Pure 3D geometry, AABB safety zones, and move-segment planning utilities.

This module provides immutable 3D coordinate types, Axis-Aligned Bounding Box
(:class:`BoundingBox`) intersection tests, safe/unsafe zone coverage checks,
and upfront multi-segment trajectory planning for XYZ stages. Keeping all
geometric calculations pure and side-effect-free ensures that every segment of
a multi-step move (including Z-hops and sequential axis moves) is validated
before any motion command is sent to physical hardware.
"""

from __future__ import annotations

__doc_title__ = "Positioning Geometry"

from collections.abc import Sequence
from dataclasses import dataclass

from faultsmith.core import validate_finite_real

#: Immutable 3D Cartesian coordinate or vector ``(x, y, z)`` in millimeters.
type Point3D = tuple[float, float, float]

#: Optional 3D coordinate ``(x, y, z)`` where ``None`` skips an axis.
type OptionalPoint3D = tuple[float | None, float | None, float | None]

#: Default floating-point tolerance for geometric comparisons (in mm / parametric t).
_DEFAULT_EPS: float = 1e-9

#: Valid axis characters for sequential movement specifications.
_VALID_AXES: frozenset[str] = frozenset({"x", "y", "z"})


def validate_point3d(coords: Sequence[float], name: str = "coords") -> Point3D:
    """Validate and normalize a 3D coordinate sequence into a :data:`Point3D`.

    Args:
        coords: Three finite real numbers ``(x, y, z)``.
        name: Parameter name used in error messages. Defaults to ``"coords"``.

    Returns:
        Normalized ``(x, y, z)`` tuple of ``float`` values.

    Raises:
        TypeError: If ``coords`` is a string/bytes or contains non-numeric
            values (including ``bool``).
        ValueError: If ``coords`` does not have length 3 or contains
            non-finite values.
    """
    if isinstance(coords, (str, bytes)) or not isinstance(coords, Sequence):
        raise TypeError(
            f"{name} must be a 3-element sequence of numbers, got {type(coords).__name__}."
        )
    if len(coords) != 3:
        raise ValueError(f"{name} must have length 3, got {len(coords)}.")
    x = validate_finite_real(coords[0], f"{name}[0]", allow_negative=True)
    y = validate_finite_real(coords[1], f"{name}[1]", allow_negative=True)
    z = validate_finite_real(coords[2], f"{name}[2]", allow_negative=True)
    return (x, y, z)


def validate_optional_point3d(
    coords: Sequence[float | None], name: str = "position"
) -> OptionalPoint3D:
    """Validate a 3D coordinate sequence allowing ``None`` for unchanged axes.

    Args:
        coords: Three elements ``(x, y, z)``, each a finite real number or
            ``None``.
        name: Parameter name used in error messages. Defaults to
            ``"position"``.

    Returns:
        Normalized ``(x, y, z)`` tuple of ``float | None``.

    Raises:
        TypeError: If ``coords`` is a string/bytes or contains invalid element
            types (including ``bool``).
        ValueError: If ``coords`` does not have length 3 or contains
            non-finite values.
    """
    if isinstance(coords, (str, bytes)) or not isinstance(coords, Sequence):
        raise TypeError(
            f"{name} must be a 3-element sequence, got {type(coords).__name__}."
        )
    if len(coords) != 3:
        raise ValueError(
            f"{name} must be of length 3 (use None to skip an axis), got {len(coords)}."
        )
    result: list[float | None] = []
    for idx, val in enumerate(coords):
        if val is None:
            result.append(None)
        else:
            result.append(
                validate_finite_real(val, f"{name}[{idx}]", allow_negative=True)
            )
    return (result[0], result[1], result[2])


def validate_axis_sequence(
    axis_sequence: Sequence[str], name: str = "axis_sequence"
) -> tuple[str, ...]:
    """Validate and normalize a sequential axis movement specification.

    Each element specifies one or more axes moved together (for example
    ``("xy", "z")`` or ``("z", "x", "y")``). Across the entire sequence,
    ``x``, ``y``, and ``z`` must each appear **exactly once**.

    Args:
        axis_sequence: Non-empty sequence of axis group strings.
        name: Parameter name used in error messages. Defaults to
            ``"axis_sequence"``.

    Returns:
        Normalized tuple of lowercase axis group strings.

    Raises:
        TypeError: If ``axis_sequence`` is a bare string/bytes or contains
            non-string elements.
        ValueError: If any group is empty, contains unknown characters, omits
            an axis, or repeats an axis.
    """
    if isinstance(axis_sequence, (str, bytes)) or not isinstance(
        axis_sequence, Sequence
    ):
        raise TypeError(
            f"{name} must be a sequence of axis group strings, "
            f"got {type(axis_sequence).__name__}."
        )
    if not axis_sequence:
        raise ValueError(f"{name} must not be empty.")

    normalized: list[str] = []
    seen: list[str] = []
    for idx, group in enumerate(axis_sequence):
        if not isinstance(group, str):
            raise TypeError(f"{name}[{idx}] must be a str, got {type(group).__name__}.")
        lower = group.strip().lower()
        if not lower:
            raise ValueError(f"{name}[{idx}] must not be empty.")
        for ch in lower:
            if ch not in _VALID_AXES:
                raise ValueError(
                    f"Invalid axis {ch!r} in {name}[{idx}]; expected 'x', 'y', or 'z'."
                )
            seen.append(ch)
        normalized.append(lower)

    if len(seen) != 3 or set(seen) != _VALID_AXES:
        raise ValueError(
            f"{name} must contain 'x', 'y', and 'z' each exactly once, "
            f"got {tuple(axis_sequence)!r}."
        )
    return tuple(normalized)


@dataclass(frozen=True)
class BoundingBox:
    """Immutable Axis-Aligned Bounding Box (AABB) in machine coordinates (MPos).

    Corner coordinates are automatically normalized on construction so that
    ``min_bound[i] <= max_bound[i]`` holds for every axis ``i in (0, 1, 2)``.
    """

    #: Minimum corner ``(x_min, y_min, z_min)`` in machine coordinates (mm).
    min_bound: Point3D

    #: Maximum corner ``(x_max, y_max, z_max)`` in machine coordinates (mm).
    max_bound: Point3D

    def __post_init__(self) -> None:
        """Validate corner finiteness and normalize min/max ordering."""
        p0 = validate_point3d(self.min_bound, "min_bound")
        p1 = validate_point3d(self.max_bound, "max_bound")
        norm_min: Point3D = (
            min(p0[0], p1[0]),
            min(p0[1], p1[1]),
            min(p0[2], p1[2]),
        )
        norm_max: Point3D = (
            max(p0[0], p1[0]),
            max(p0[1], p1[1]),
            max(p0[2], p1[2]),
        )
        object.__setattr__(self, "min_bound", norm_min)
        object.__setattr__(self, "max_bound", norm_max)


def intersect_segment_aabb(
    start: Point3D,
    end: Point3D,
    box: BoundingBox,
    *,
    eps: float = _DEFAULT_EPS,
) -> tuple[float, float] | None:
    """Compute the parametric intersection interval of a 3D line segment with an AABB.

    Uses the slab method for the line segment ``P(t) = start + t * (end - start)``
    with ``t in [0.0, 1.0]``.

    Args:
        start: Segment start point ``(x, y, z)``.
        end: Segment end point ``(x, y, z)``.
        box: Axis-aligned bounding box to test against.
        eps: Numerical tolerance for boundary comparisons. Defaults to ``1e-9``.

    Returns:
        A ``(t_min, t_max)`` tuple within ``[0.0, 1.0]`` if the segment
        intersects or touches ``box``, or ``None`` if it misses completely.
    """
    t_min = 0.0
    t_max = 1.0

    for i in range(3):
        delta = end[i] - start[i]
        if abs(delta) < eps:
            if start[i] < box.min_bound[i] - eps or start[i] > box.max_bound[i] + eps:
                return None
        else:
            t1 = (box.min_bound[i] - start[i]) / delta
            t2 = (box.max_bound[i] - start[i]) / delta
            if t1 > t2:
                t1, t2 = t2, t1
            t_min = max(t_min, t1)
            t_max = min(t_max, t2)
            if t_min > t_max + eps:
                return None

    t_min = max(0.0, t_min)
    t_max = min(1.0, t_max)
    if t_min > t_max + eps:
        return None
    return (t_min, t_max)


def is_segment_unsafe(
    start: Point3D,
    end: Point3D,
    unsafe_zones: Sequence[BoundingBox],
    safe_zones: Sequence[BoundingBox] = (),
    *,
    eps: float = _DEFAULT_EPS,
) -> bool:
    """Determine whether a linear MPos segment violates configured safety zones.

    A segment is considered **safe** if it does not intersect any box in
    ``unsafe_zones``, or if every parametric interval where it intersects an
    unsafe zone is completely covered by the union of intervals intersecting
    ``safe_zones``.

    Args:
        start: Starting point ``(x, y, z)`` in machine coordinates (MPos).
        end: Ending point ``(x, y, z)`` in machine coordinates (MPos).
        unsafe_zones: Forbidden cuboid regions in MPos.
        safe_zones: Exemption cuboid regions in MPos overriding unsafe zones.
            Defaults to ``()``.
        eps: Numerical tolerance for boundary and interval merging. Defaults to
            ``1e-9``.

    Returns:
        ``True`` if any portion of the segment enters an unexempted unsafe
        zone, ``False`` otherwise.
    """
    if not unsafe_zones:
        return False

    unsafe_intervals: list[tuple[float, float]] = []
    for box in unsafe_zones:
        interval = intersect_segment_aabb(start, end, box, eps=eps)
        if interval is not None:
            unsafe_intervals.append(interval)

    if not unsafe_intervals:
        return False

    safe_intervals: list[tuple[float, float]] = []
    for box in safe_zones:
        interval = intersect_segment_aabb(start, end, box, eps=eps)
        if interval is not None:
            safe_intervals.append(interval)

    merged_safe: list[tuple[float, float]] = []
    if safe_intervals:
        safe_intervals.sort(key=lambda iv: iv[0])
        cur_min, cur_max = safe_intervals[0]
        for next_min, next_max in safe_intervals[1:]:
            if next_min <= cur_max + eps:
                cur_max = max(cur_max, next_max)
            else:
                merged_safe.append((cur_min, cur_max))
                cur_min, cur_max = next_min, next_max
        merged_safe.append((cur_min, cur_max))

    for u_min, u_max in unsafe_intervals:
        if not any(
            s_min <= u_min + eps and s_max >= u_max - eps
            for s_min, s_max in merged_safe
        ):
            return True
    return False


@dataclass(frozen=True)
class PlannedSegment:
    """Single atomic linear motion segment in a planned stage trajectory."""

    #: Starting machine position ``(x, y, z)`` before this segment.
    start_mpos: Point3D

    #: Target machine position ``(x, y, z)`` after this segment.
    end_mpos: Point3D

    #: Lowercase axes commanded in this segment (subset of ``"xyz"``).
    axes: str

    #: Whether this segment executes in absolute machine coordinates (``G53``).
    machine_coordinates: bool

    #: Whether this segment uses rapid motion (``G0``) rather than linear (``G1``).
    rapid: bool


def plan_move_segments(
    start_mpos: Point3D,
    target: OptionalPoint3D,
    *,
    absolute: bool,
    wco: Point3D,
    axis_sequence: tuple[str, ...],
    z_hop: bool,
    z_hop_height: float | None,
    rapid: bool,
    machine_coordinates: bool,
) -> tuple[PlannedSegment, ...]:
    """Plan the complete sequence of MPos segments for a stage move.

    Computes the exact start and end machine coordinates for every sub-move
    (optional Z-hop lift, sequential axis groups, and Z-hop return) without
    mutating any input or touching hardware.

    Args:
        start_mpos: Current machine position ``(x, y, z)`` in mm.
        target: Requested target position (absolute) or displacement (relative)
            with ``None`` for axes that should not move.
        absolute: ``True`` for absolute coordinates, ``False`` for relative
            offsets.
        wco: Active Work Coordinate Offset ``(x, y, z)`` (ignored when
            ``machine_coordinates`` is ``True`` or ``absolute`` is ``False``).
        axis_sequence: Validated sequence of axis groups (e.g. ``("xy", "z")``).
        z_hop: Whether to lift Z to ``z_hop_height`` (MPos) before XY motion
            and move Z to its final target afterwards.
        z_hop_height: Safe Z height in machine coordinates (MPos), required
            when ``z_hop`` is ``True`` and XY motion occurs.
        rapid: Whether the primary move uses rapid motion.
        machine_coordinates: Whether absolute targets are already in MPos
            (coordinate system 0) rather than active WCS.

    Returns:
        Ordered tuple of :class:`PlannedSegment` instances representing the
        full trajectory. Empty if no axis is requested to move.

    Raises:
        ValueError: If ``z_hop`` is ``True`` with XY motion and
            ``z_hop_height`` is ``None`` or non-finite.
    """
    if all(v is None for v in target):
        return ()

    # Resolve final target in absolute machine coordinates (MPos).
    target_coords: list[float] = list(start_mpos)
    for i, val in enumerate(target):
        if val is None:
            continue
        if absolute:
            target_coords[i] = val if machine_coordinates else val + wco[i]
        else:
            target_coords[i] = start_mpos[i] + val
    final_mpos: Point3D = (target_coords[0], target_coords[1], target_coords[2])

    has_xy_motion = (
        target[0] is not None and (absolute or abs(target[0]) > _DEFAULT_EPS)
    ) or (target[1] is not None and (absolute or abs(target[1]) > _DEFAULT_EPS))

    segments: list[PlannedSegment] = []
    cur = start_mpos

    if z_hop and has_xy_motion:
        if z_hop_height is None:
            raise ValueError("z_hop is True but z_hop_height is not set.")
        hop_z = validate_finite_real(z_hop_height, "z_hop_height", allow_negative=True)

        # 1. Lift Z to safe MPos height (rapid move in machine coordinates).
        hop_mpos: Point3D = (cur[0], cur[1], hop_z)
        segments.append(
            PlannedSegment(
                start_mpos=cur,
                end_mpos=hop_mpos,
                axes="z",
                machine_coordinates=True,
                rapid=True,
            )
        )
        cur = hop_mpos

        # 2. Execute X and Y according to axis_sequence (stripping Z).
        for group in axis_sequence:
            xy_group = group.replace("z", "")
            if not xy_group:
                continue
            active_axes = "".join(
                ax for ax in xy_group if target["xyz".index(ax)] is not None
            )
            if not active_axes:
                continue
            next_pos: Point3D = (
                final_mpos[0] if "x" in active_axes else cur[0],
                final_mpos[1] if "y" in active_axes else cur[1],
                cur[2],
            )
            segments.append(
                PlannedSegment(
                    start_mpos=cur,
                    end_mpos=next_pos,
                    axes=active_axes,
                    machine_coordinates=machine_coordinates,
                    rapid=rapid,
                )
            )
            cur = next_pos

        # 3. Move Z to its final target MPos (avoids WCS Z-offset drift).
        z_final: Point3D = (cur[0], cur[1], final_mpos[2])
        segments.append(
            PlannedSegment(
                start_mpos=cur,
                end_mpos=z_final,
                axes="z",
                machine_coordinates=True,
                rapid=rapid,
            )
        )
        return tuple(segments)

    # Standard (non-Z-hop) move following axis_sequence.
    for group in axis_sequence:
        active_axes = "".join(ax for ax in group if target["xyz".index(ax)] is not None)
        if not active_axes:
            continue
        next_pos = (
            final_mpos[0] if "x" in active_axes else cur[0],
            final_mpos[1] if "y" in active_axes else cur[1],
            final_mpos[2] if "z" in active_axes else cur[2],
        )
        segments.append(
            PlannedSegment(
                start_mpos=cur,
                end_mpos=next_pos,
                axes=active_axes,
                machine_coordinates=machine_coordinates,
                rapid=rapid,
            )
        )
        cur = next_pos

    return tuple(segments)


__all__ = [
    "BoundingBox",
    "OptionalPoint3D",
    "PlannedSegment",
    "Point3D",
    "intersect_segment_aabb",
    "is_segment_unsafe",
    "plan_move_segments",
    "validate_axis_sequence",
    "validate_optional_point3d",
    "validate_point3d",
]
