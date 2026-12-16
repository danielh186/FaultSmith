# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.positioning.geometry`."""

from __future__ import annotations

import math
from typing import Any

import pytest

from faultsmith.drivers.positioning.geometry import (
    BoundingBox,
    intersect_segment_aabb,
    is_segment_unsafe,
    plan_move_segments,
    validate_axis_sequence,
    validate_optional_point3d,
    validate_point3d,
)


class TestPointValidation:
    """Tests for 3D point and axis-sequence validators."""

    def test_validate_point3d_accepts_list_and_tuple(self) -> None:
        """Verify ints and floats in lists/tuples normalize to float 3-tuples."""
        assert validate_point3d([1, -2.5, 0]) == (1.0, -2.5, 0.0)
        assert validate_point3d((0.0, 0.0, -10.0)) == (0.0, 0.0, -10.0)

    def test_validate_point3d_rejects_invalid_inputs(self) -> None:
        """Verify non-sequences, strings, wrong lengths, bools, and NaN fail."""
        bad_str: Any = "123"
        bad_bool: Any = [True, 0.0, 0.0]
        with pytest.raises(TypeError):
            validate_point3d(bad_str)
        with pytest.raises(ValueError, match="length 3"):
            validate_point3d([1.0, 2.0])
        with pytest.raises(TypeError):
            validate_point3d(bad_bool)
        with pytest.raises(ValueError, match="finite"):
            validate_point3d([1.0, math.inf, 0.0])

    def test_validate_optional_point3d(self) -> None:
        """Verify ``None`` elements are preserved while numbers are normalized."""
        assert validate_optional_point3d([None, 5, -1.25]) == (None, 5.0, -1.25)
        bad_bytes: Any = b"abc"
        with pytest.raises(TypeError):
            validate_optional_point3d(bad_bytes)
        with pytest.raises(ValueError, match="length 3"):
            validate_optional_point3d([1.0])
        with pytest.raises(ValueError, match="finite"):
            validate_optional_point3d([math.nan, None, None])

    def test_validate_axis_sequence(self) -> None:
        """Verify axis sequences normalize and reject duplicates or missing axes."""
        assert validate_axis_sequence(["XY", "Z"]) == ("xy", "z")
        assert validate_axis_sequence(("z", "x", "y")) == ("z", "x", "y")

        bad_int_seq: Any = [123]
        with pytest.raises(TypeError):
            validate_axis_sequence("xyz")
        with pytest.raises(ValueError, match="empty"):
            validate_axis_sequence([])
        with pytest.raises(TypeError):
            validate_axis_sequence(bad_int_seq)
        with pytest.raises(ValueError, match="empty"):
            validate_axis_sequence(["xy", "   "])
        with pytest.raises(ValueError, match="Invalid axis"):
            validate_axis_sequence(["xy", "a"])
        with pytest.raises(ValueError, match="exactly once"):
            validate_axis_sequence(["xxy", "z"])
        with pytest.raises(ValueError, match="exactly once"):
            validate_axis_sequence(["xy"])


class TestBoundingBoxAndIntersection:
    """Tests for :class:`BoundingBox`, slab intersection, and zone coverage."""

    def test_bounding_box_normalizes_corners(self) -> None:
        """Verify reversed corners are sorted into min_bound <= max_bound."""
        box = BoundingBox((10.0, -5.0, 0.0), (0.0, 20.0, -64.0))
        assert box.min_bound == (0.0, -5.0, -64.0)
        assert box.max_bound == (10.0, 20.0, 0.0)

    def test_intersect_segment_aabb_hits_and_misses(self) -> None:
        """Verify slab intersection handles crossing, parallel, and missed segments."""
        box = BoundingBox((10.0, 10.0, -20.0), (20.0, 20.0, -10.0))

        # Direct pass through center (t=0.25 to t=0.50).
        hit = intersect_segment_aabb((0.0, 15.0, -15.0), (40.0, 15.0, -15.0), box)
        assert hit == pytest.approx((0.25, 0.5))

        # Reverse direction (swap t1/t2 path).
        rev = intersect_segment_aabb((40.0, 15.0, -15.0), (0.0, 15.0, -15.0), box)
        assert rev == pytest.approx((0.5, 0.75))

        # Completely outside on parallel axis.
        assert (
            intersect_segment_aabb((0.0, 0.0, -15.0), (40.0, 0.0, -15.0), box) is None
        )

        # Segment ends before reaching box.
        assert (
            intersect_segment_aabb((0.0, 15.0, -15.0), (5.0, 15.0, -15.0), box) is None
        )

        # Diagonal miss where slab intervals do not overlap.
        assert (
            intersect_segment_aabb((0.0, 25.0, -15.0), (25.0, 50.0, -15.0), box) is None
        )

        # Zero-length point inside vs outside.
        assert intersect_segment_aabb(
            (15.0, 15.0, -15.0), (15.0, 15.0, -15.0), box
        ) == pytest.approx((0.0, 1.0))
        assert intersect_segment_aabb((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), box) is None

    def test_is_segment_unsafe_with_safe_zone_merging(self) -> None:
        """Verify touching safe zones merge to exempt an overlapping unsafe zone."""
        unsafe = [BoundingBox((10.0, 0.0, -20.0), (30.0, 10.0, 0.0))]
        # No unsafe zones -> always safe.
        assert is_segment_unsafe((0.0, 5.0, -5.0), (40.0, 5.0, -5.0), []) is False
        # Misses unsafe zone -> safe.
        assert is_segment_unsafe((0.0, 50.0, -5.0), (40.0, 50.0, -5.0), unsafe) is False
        # Enters unsafe zone with no safe overrides -> unsafe.
        assert is_segment_unsafe((0.0, 5.0, -5.0), (40.0, 5.0, -5.0), unsafe) is True

        # Two touching safe zones together cover [10, 30] completely.
        safe_touching = [
            BoundingBox((20.0, 0.0, -20.0), (30.0, 10.0, 0.0)),
            BoundingBox((10.0, 0.0, -20.0), (20.0, 10.0, 0.0)),
        ]
        assert (
            is_segment_unsafe(
                (0.0, 5.0, -5.0), (40.0, 5.0, -5.0), unsafe, safe_touching
            )
            is False
        )

        # Gap between two disjoint safe zones leaves part of unsafe zone exposed.
        safe_with_gap = [
            BoundingBox((10.0, 0.0, -20.0), (18.0, 10.0, 0.0)),
            BoundingBox((22.0, 0.0, -20.0), (30.0, 10.0, 0.0)),
        ]
        assert (
            is_segment_unsafe(
                (0.0, 5.0, -5.0), (40.0, 5.0, -5.0), unsafe, safe_with_gap
            )
            is True
        )


class TestPlanMoveSegments:
    """Tests for upfront multi-segment trajectory planning."""

    def test_all_none_target_returns_empty(self) -> None:
        """Verify a no-op move produces zero segments."""
        segs = plan_move_segments(
            (1.0, 2.0, -3.0),
            (None, None, None),
            absolute=True,
            wco=(0.0, 0.0, 0.0),
            axis_sequence=("xyz",),
            z_hop=False,
            z_hop_height=None,
            rapid=False,
            machine_coordinates=False,
        )
        assert segs == ()

    def test_sequential_move_in_wcs(self) -> None:
        """Verify absolute WCS targets convert cleanly via WCO across axis groups."""
        segs = plan_move_segments(
            (10.0, 10.0, -5.0),
            (5.0, 15.0, -2.0),
            absolute=True,
            wco=(10.0, 20.0, -10.0),
            axis_sequence=("xy", "z"),
            z_hop=False,
            z_hop_height=None,
            rapid=False,
            machine_coordinates=False,
        )
        assert len(segs) == 2
        assert segs[0].start_mpos == (10.0, 10.0, -5.0)
        assert segs[0].end_mpos == (15.0, 35.0, -5.0)
        assert segs[0].axes == "xy"
        assert segs[1].start_mpos == (15.0, 35.0, -5.0)
        assert segs[1].end_mpos == (15.0, 35.0, -12.0)
        assert segs[1].axes == "z"

    def test_z_hop_preserves_wcs_z_position_when_z_is_none(self) -> None:
        """Verify Z-hop returns to original MPos Z even with a non-zero WCS Z offset."""
        segs = plan_move_segments(
            (10.0, 10.0, -35.0),
            (20.0, None, None),
            absolute=True,
            wco=(5.0, 5.0, -30.0),
            axis_sequence=("z", "xy"),
            z_hop=True,
            z_hop_height=-2.0,
            rapid=False,
            machine_coordinates=False,
        )
        assert len(segs) == 3
        # 1. Lift Z in MPos to -2.0
        assert segs[0].start_mpos == (10.0, 10.0, -35.0)
        assert segs[0].end_mpos == (10.0, 10.0, -2.0)
        assert segs[0].machine_coordinates is True
        assert segs[0].rapid is True
        # 2. Move X to 20 + 5 = 25 MPos
        assert segs[1].start_mpos == (10.0, 10.0, -2.0)
        assert segs[1].end_mpos == (25.0, 10.0, -2.0)
        assert segs[1].axes == "x"
        # 3. Return Z in MPos to original -35.0 (NOT -35 + -30 = -65!)
        assert segs[2].start_mpos == (25.0, 10.0, -2.0)
        assert segs[2].end_mpos == (25.0, 10.0, -35.0)
        assert segs[2].machine_coordinates is True

    def test_z_hop_relative_move(self) -> None:
        """Verify relative move with Z-hop applies relative Z delta from pre-hop Z."""
        segs = plan_move_segments(
            (10.0, 10.0, -20.0),
            (5.0, 0.0, -3.0),
            absolute=False,
            wco=(100.0, 100.0, -10.0),
            axis_sequence=("xyz",),
            z_hop=True,
            z_hop_height=-1.0,
            rapid=False,
            machine_coordinates=False,
        )
        assert len(segs) == 3
        assert segs[0].end_mpos == (10.0, 10.0, -1.0)
        assert segs[1].end_mpos == (15.0, 10.0, -1.0)
        assert segs[2].end_mpos == (15.0, 10.0, -23.0)

    def test_z_hop_without_height_raises(self) -> None:
        """Verify ``z_hop=True`` with XY motion and ``z_hop_height=None`` raises."""
        with pytest.raises(ValueError, match="z_hop_height"):
            plan_move_segments(
                (0.0, 0.0, 0.0),
                (10.0, None, None),
                absolute=True,
                wco=(0.0, 0.0, 0.0),
                axis_sequence=("xyz",),
                z_hop=True,
                z_hop_height=None,
                rapid=False,
                machine_coordinates=True,
            )
