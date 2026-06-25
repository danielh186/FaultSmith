from abc import ABC
from dataclasses import dataclass
from typing import Optional
from collections.abc import Sequence # TODO fix other functions to allow coordinates as sequence instead of only list


@dataclass
class XYZ_CONFIG:
    feedrate: float
    rapid_feedrate: float

    min_safe_z_height: float | None
    move_axis_sequence: list
    move_z_hop_safe: bool

    move_absolute: bool
    move_rapid: bool


@dataclass(frozen=True)
class XYZ_CAPABILITIES:
    supports_individual_axis_homing: bool
    supported_number_of_wcs: int
    supports_wcs_rotation: bool

    max_travel: tuple  # (x,y,z)
    max_accel: tuple  # (x,y,z)
    default_accel: tuple  # (x,y,z)
    max_feedrate: tuple  # (x,y,z)


class XYZ_Stage(ABC):
    """Abstract base class for XYZ stages."""

    def __init__(self):
        self.unsafe_zones: list[tuple[list[float], list[float]]] = []
        self.safe_zones: list[tuple[list[float], list[float]]] = []

    # @abstractmethod
    # def get_state(self, timeout: float) -> str:
    #     # TODO definition of must-support states
    #     pass

    # TODO: implement blocking and non-blocking moves
    # @abstractmethod
    # def move(
    #     self,
    #     position: list[Optional[float]],
    #     feedrate: Optional[float] = None,
    #     rapid: bool = False,
    #     absolute: bool = True,
    #     axis_sequence: Optional[list[str]] = None,
    #     z_hop_safe: bool = True,
    # ) -> None:
    #     """Execute a coordinated move.

    #     Args:
    #         position (list[Optional[float]]): Target [X, Y, Z] position.
    #             Use None to skip an axis.
    #         feedrate (Optional[float]): Feedrate in mm/min.
    #             Defaults to ``feedrate`` or ``rapid_feedrate`` from ``self.configuration``.
    #         rapid (bool): If True, use rapid move (G0) and different default feedrate.
    #         absolute (bool): If True, use absolute positioning (G90), else relative (G91).
    #         axis_sequence (Optional[list[str]]): Sequence of axes to move (e.g. ["xy", "z"]).
    #             ``z_hop_safe`` is prioritized over ``axis_sequence``.
    #         z_hop_safe (bool): If True, moves Z to safe height before X/Y.
    #             Defaults to True.
    #     """
    #     pass

    # ---------------------------------------------------------------------------- #
    #                                 SAFETY                                       #
    # ---------------------------------------------------------------------------- #

    def add_unsafe_zone(self, min_bound: Sequence[float], max_bound: Sequence[float]) -> None:
        """Add a cuboid region where the CNC is not allowed to go.

        This prevents collisions with physical objects. If a movement command
        would result in the CNC intersecting this area, an error is raised.

        Notes:
            - These zones are only validated during `move()` calls, and will not prevent
                collisions during `home()` commands or raw G-code via `send_gcode()`.
            - The move function may validate safe and unsafe zones individually for each
                sub-move defined by `axis_sequence` and `z_hop_safe`. If a safety error
                is raised, earlier sub-moves may have already been executed!

        Args:
            min_bound (Sequence[float]): The [X, Y, Z] minimum coordinates of the box.
                Must be specified in absolute machine coordinates (MPos).
            max_bound (Sequence[float]): The [X, Y, Z] maximum coordinates of the box.
                Must be specified in absolute machine coordinates (MPos).

        Raises:
            ValueError: If the bounds are not exactly 3D coordinates.
        """
        if len(min_bound) != 3 or len(max_bound) != 3:
            raise ValueError("Bounds must be 3D coordinates.")
        min_b = [min(a, b) for a, b in zip(min_bound, max_bound)]
        max_b = [max(a, b) for a, b in zip(min_bound, max_bound)]
        self.unsafe_zones.append((min_b, max_b))

    def add_safe_zone(self, min_bound: Sequence[float], max_bound: Sequence[float]) -> None:
        """Add a cuboid region that explicitly overrides unsafe zones.

        This designates an area where the CNC is allowed to go, even if it
        overlaps with an `unsafe_zone`. It acts as an exemption so complex
        avoidance geometries can be constructed by combining multiple zones.

        Args:
            min_bound (Sequence[float]): The [X, Y, Z] minimum coordinates of the safe box.
                Must be specified in absolute machine coordinates (MPos).
            max_bound (Sequence[float]): The [X, Y, Z] maximum coordinates of the safe box.
                Must be specified in absolute machine coordinates (MPos).

        Raises:
            ValueError: If the bounds are not exactly 3D coordinates.
        """
        if len(min_bound) != 3 or len(max_bound) != 3:
            raise ValueError("Bounds must be 3D coordinates.")
        min_b = [min(a, b) for a, b in zip(min_bound, max_bound)]
        max_b = [max(a, b) for a, b in zip(min_bound, max_bound)]
        self.safe_zones.append((min_b, max_b))

    def clear_zones(self) -> None:
        """Clear all defined safe and unsafe zones from the controller.

        Resets the collision avoidance system so the CNC machine is permitted to
        travel through the entire physical workspace unobstructed.
        """
        self.unsafe_zones.clear()
        self.safe_zones.clear()

    def _intersect_segment_aabb(
        self,
        p0: list[float],
        p1: list[float],
        box_min: list[float],
        box_max: list[float],
    ) -> Optional[tuple[float, float]]:
        """Calculate the intersection interval of a line segment with a zone.

        A (safe / unsafe) zone is as an Axis-Aligned Bounding Box (AABB).
        Use the 'Slab Method' to find the parametric `t` values
        (where t in [0, 1] represents the segment from p0 to p1)
        that overlap with the 3D cuboid defined by box_min and box_max.

        Args:
            p0: Starting point [X, Y, Z]
            p1: Target point [X, Y, Z]
            box_min: Minimum coordinates of the bounding box [X, Y, Z]
            box_max: Maximum coordinates of the bounding box [X, Y, Z]

        Returns:
            A tuple (t_min, t_max) representing the start and end time of the
            intersecting segment, or None if the segment does not intersect the box.
        """
        # Start with the infinite line spanning from t=0.0 to t=1.0 constraints
        t_min = 0.0
        t_max = 1.0

        # Test intersection limits for each of the 3 axes (X, Y, Z) independently
        for i in range(3):
            d = p1[i] - p0[i]

            # Segment is parallel to the current axis planes (no movement in this axis)
            if abs(d) < 1e-9:
                # Coordinate is outside the box constraints for this axis
                #   -> Box is missed
                if p0[i] < box_min[i] - 1e-9 or p0[i] > box_max[i] + 1e-9:
                    return None
            else:
                # Calculate the exact `t` intersections with the min and max box slabs
                t1 = (box_min[i] - p0[i]) / d
                t2 = (box_max[i] - p0[i]) / d

                # Enforce that t1 is the smaller value (entry point)
                #   and t2 is larger (exit point)
                if t1 > t2:
                    t1, t2 = t2, t1

                # Determine the tightest overlap interval of entry and exit times
                t_min = max(t_min, t1)  # latest entry time
                t_max = min(t_max, t2)  # earliest exit time

                # Latest entry time is after the earliest exit time
                #   -> Box is missed
                if t_min > t_max + 1e-9:
                    return None

        # Clamp results back to the [0.0, 1.0] physical motion bounds
        t_min = max(0.0, t_min)
        t_max = min(1.0, t_max)

        # Check one final time if clamping caused an invalid interval
        if t_min > t_max + 1e-9:
            return None

        return (t_min, t_max)

    # ---------------------------------------------------------------------------- #
    #                                 SAFETY                                       #
    # ---------------------------------------------------------------------------- #
    def _is_move_unsafe(
        self, start_mpos: list[float], target_mpos: list[float]
    ) -> bool:
        """Validate a linear move between two absolute machine coordinates.

        Uses geometric intersection matching to ensure all path intrusions into an
        unsafe zone are fully exempted by overlapping safe zones.

        Args:
            start_mpos: The starting position in Machine Coordinates (MPos) [X, Y, Z].
            target_mpos: The target position in Machine Coordinates (MPos) [X, Y, Z].

        Returns:
            bool: True if the move is unsafe, False otherwise.
        """
        # Short-circuit return if there are no unsafe zones configured to collide with
        if not self.unsafe_zones:
            return False

        p0 = start_mpos
        p1 = target_mpos

        # 1. Gather all time intervals where the path intersects an unsafe zone
        unsafe_intervals = []
        for uz_min, uz_max in self.unsafe_zones:
            inter = self._intersect_segment_aabb(p0, p1, uz_min, uz_max)
            if inter is not None:
                unsafe_intervals.append(inter)

        # If the path avoids all unsafe zones, the validation automatically passes
        if not unsafe_intervals:
            return False

        # 2. Gather all time intervals where the path intersects a safe zone
        safe_intervals = []
        for sz_min, sz_max in self.safe_zones:
            inter = self._intersect_segment_aabb(p0, p1, sz_min, sz_max)
            if inter is not None:
                safe_intervals.append(inter)

        # 3. Merge overlapping or touching safe intervals
        merged_safe = []
        if safe_intervals:
            # Sort intervals by their start time `t_min`
            safe_intervals.sort(key=lambda x: x[0])
            cur_min, cur_max = safe_intervals[0]

            for i in range(1, len(safe_intervals)):
                next_min, next_max = safe_intervals[i]
                # If the next interval overlaps or touches the current, extend boundary
                if next_min <= cur_max + 1e-9:
                    cur_max = max(cur_max, next_max)
                else:
                    # Otherwise, lock in this contiguous safe block
                    merged_safe.append((cur_min, cur_max))
                    cur_min, cur_max = next_min, next_max
            # Append the final block being tracked
            merged_safe.append((cur_min, cur_max))

        # 4. Verify that every single unsafe intrusion interval is fully
        #       contained within a contiguous safe block
        for u_min, u_max in unsafe_intervals:
            covered = False
            for s_min, s_max in merged_safe:
                if s_min <= u_min + 1e-9 and s_max >= u_max - 1e-9:
                    covered = True
                    break

            if not covered:
                return True
        return False
