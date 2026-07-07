# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and generic interface for XYZ positioning stages.

This module provides the :class:`XYZ_Stage` abstract base class, defining the
standard API for controlling a 3-axis (X, Y, Z) positioning system. It is designed
to be generic enough to support various underlying hardware controllers (e.g., GRBL,
Marlin, or proprietary stages) while presenting a unified interface.

Core Functionality
------------------
* **Movement and Homing**: Abstract methods like :meth:`XYZ_Stage.move` and
  :meth:`XYZ_Stage.home` allow for absolute and relative positioning and
  coordinated multi-axis moves.

Coordinate System Convention
----------------------------
This API strictly adheres to a standard Cartesian coordinate system following the
`Right-hand rule <https://en.wikipedia.org/wiki/Right-hand_rule#Coordinates>`_
(formalized in CNC machining as **ISO 841** / **DIN 66217**) for axis directions.

When standing in front of the machine:

* **+X** moves from left to right.
* **+Y** moves from front to back (away from the operator).
* **+Z** moves from down to up.

By convention, the absolute Machine Position (MPos) boundaries are defined as follows:

* The **X-axis** ranges from ``0`` to ``max_travel[0]``.
* The **Y-axis** ranges from ``0`` to ``max_travel[1]``.
* The **Z-axis** is homed at its highest (safest) point, which is defined as ``0``.
  Therefore, the Z-axis travels downwards into negative space, ranging from ``0`` to
  ``-max_travel[2]``.

Z-Hopping and Sequential Moves
------------------------------
To prevent tool drag or accidental collisions during travel, the stage supports
sequential axis moves and Z-hopping. A Z-hop automatically lifts the Z-axis to a
safe height before any X or Y movement occurs, and lowers it after the XY move
completes. Sequential moving allows the user to specify custom axis movement
orders (e.g., ["z", "xy"]), enabling complex toolpaths (like initial lifts
followed by XY motion) within a single, atomic command.

Work Coordinate Systems (WCS)
-----------------------------
The base class offer support for multiple coordinate systems and Work Coordinate Offsets (WCO).
WCOs allow setting an arbitrary origin for a specific coordinate system without losing
the machine's absolute physical origin. The fundamental relationship is defined as::

    WPos = MPos - WCO

Where WPos is the Work Position, MPos is the Machine Position, and WCO is the
Work Coordinate Offset for the active coordinate system.

Some hardware controllers (like GRBL) have native firmware support for managing WCS
and WCOs. For controllers that do not support this natively, the driver implementation
must either simulate the WCS mathematically in software, or disable WCS support entirely
by setting :attr:`self.capabilities.supported_number_of_wcs <XYZ_CAPABILITIES.supported_number_of_wcs>` to 0.


Safety Zones and Collision Avoidance
------------------------------------
The base class implements a software raytracing mechanism that can check requested movement
trajectories against Axis-Aligned Bounding Boxes (AABB). The user has to define axis-aligned
cuboid regions - the AABBs - in :attr:`self.unsafe_zones` and :attr:`self.safe_zones` via the
:meth:`add_safe_zones` and :meth:`add_unsave_zones` methods.
If a movement segment intersects an unsafe zone (and is not explicitly overridden by an
overlapping safe zone), the movement is blocked and an exception is raised.

.. warning::
    Software collision avoidance assumes the hardware controller performs strict linear
    interpolation between the start and end points of a move. While some position controllers
    like GRBL firmware based ones guarantee perfectly straight paths (by scaling the combined
    acceleration and feedrate to the most constrained axis), some non-Cartesian setups or
    other controllers might deviate from a strictly linear path, making the software AABB
    raytracing imprecise.

Implementing a Custom XYZ Stage
-------------------------------
To create a driver for a new XYZ stage:

1. Subclass :class:`XYZ_Stage`.
2. Define the :attr:`XYZ_Stage.capabilities` and :attr:`XYZ_Stage.configuration`
   properties to return instances of :class:`XYZ_CAPABILITIES` and :class:`XYZ_CONFIG`.
3. Implement all ``@abstractmethod`` functions (e.g., :meth:`~XYZ_Stage.move`,
   :meth:`~XYZ_Stage.get_mpos`, :meth:`~XYZ_Stage.get_state`, etc.).
"""  # noqa: W505

__doc_title__ = "XYZ Stage"

from abc import ABC, abstractmethod
from collections.abc import (
    Sequence,  # TODO fix other functions to allow coordinates as sequence instead of only list
)
from dataclasses import dataclass
from enum import Enum
from typing import Optional


@dataclass
class XYZ_CONFIG:
    """Configuration for the XYZ stage."""

    #: Feedrate to be used for :meth:`~XYZ_Stage.move` command.
    default_feedrate: float
    #: Rapid feedrate to be used for :meth:`~XYZ_Stage.move` command.
    default_rapid_feedrate: float
    #: Default axis sequence for :meth:`~XYZ_Stage.move` command.
    default_axis_sequence: list
    #: Default z_hop flag for :meth:`~XYZ_Stage.move` command.
    default_z_hop: bool
    #: Default z_hop_height for :meth:`~XYZ_Stage.move` command.
    default_z_hop_height: float | None


@dataclass(frozen=True)
class XYZ_CAPABILITIES:
    """Capabilities of the XYZ stage."""

    #: True if the controller can home individual axes,
    #: False if it can only home all axes at once.
    supports_individual_axis_homing: bool
    #: The number of Work Coordinate Systems (WCS) supported by the controller
    #: (e.g., 9 for G54-G59.3).
    supported_number_of_wcs: int
    #: True if the controller supports coordinate system rotation (e.g., G68/G69),
    #: False otherwise.
    supports_wcs_rotation: bool

    #: Maximum travel for each axis (x,y,z)
    max_travel: tuple
    #: Maximum acceleration for each axis (x,y,z).
    max_accel: tuple
    #: Maximum feedrate for each axis (x,y,z).
    max_feedrate: tuple


class XYZ_STATE(Enum):
    """Standardized operational states for an XYZ stage."""

    #: The stage is ready and waiting for commands.
    IDLE = "Idle"

    #: The stage is actively moving, homing, or executing a sequence.
    BUSY = "Busy"

    #: The stage is in an error, interlock, or alarm state and cannot move.
    ALARM = "Alarm"


class XYZ_Stage(ABC):
    """Abstract base class and generic interface for XYZ positioning stages."""

    def __init__(self) -> None:
        """Initialize the XYZ stage base class.

        This method must be called by all implementing subclasses to ensure that
        internal state, such as the collision avoidance safety zones, is properly
        initialized before any movements are attempted.
        """
        self._init_safety_zones()

    @property
    @abstractmethod
    def capabilities(self) -> XYZ_CAPABILITIES:
        """The capabilities of the XYZ stage."""
        pass

    @property
    @abstractmethod
    def configuration(self) -> XYZ_CONFIG:
        """The configuration of the XYZ stage."""
        pass

    #: List of cuboid regions (min_bound, max_bound) where the CNC is not allowed to go.
    unsafe_zones: list[tuple[list[float], list[float]]]

    #: List of cuboid regions (min_bound, max_bound) where the CNC is allowed to go,
    #: overriding unsafe zones.
    safe_zones: list[tuple[list[float], list[float]]]

    @abstractmethod
    def home(self, axes: str | None = None, timeout: float = 30.0) -> None:
        """Home the stage.

        Args:
            axes: The axes to home (e.g. 'X', 'XY'). If None, home all axes.
            timeout: Timeout in seconds. Defaults to 30.0.
        """
        pass

    @abstractmethod
    def is_homed(self, timeout: float = 10.0) -> bool:
        """Check if the stage is currently homed.

        Args:
            timeout: Timeout in seconds. Defaults to 10.0.

        Returns:
            True if the stage is homed, False otherwise.
        """
        pass

    @abstractmethod
    def move(
        self,
        position: list[float | None],
        feedrate: float | None = None,
        absolute: bool = True,
        axis_sequence: list[str] | None = None,
        z_hop: bool | None = None,
        z_hop_height: float | None = None,
        blocking: bool = True,
        rapid: bool = False,
    ) -> None:
        """Move the stage to a given position.

        Args:
            position: Target position [x, y, z]. Use None for axes that should not move.
            feedrate: Move feedrate in mm/min. Defaults to
                :attr:`self.configuration.default_feedrate <XYZ_CONFIG.default_feedrate>` or
                :attr:`self.configuration.default_rapid_feedrate <XYZ_CONFIG.default_rapid_feedrate>` if rapid is True.
            absolute: True for absolute positioning, False for relative.
                Defaults to True.
            axis_sequence: The sequence of axes to move. e.g. ["xy", "z"].
                Defaults to :attr:`self.configuration.default_axis_sequence <XYZ_CONFIG.default_axis_sequence>`.
            z_hop: True to perform a Z-hop before moving. Defaults to
                :attr:`self.configuration.default_z_hop <XYZ_CONFIG.default_z_hop>`.
            z_hop_height: The Z-hop height in mm. Defaults to
                :attr:`self.configuration.default_z_hop_height <XYZ_CONFIG.default_z_hop_height>`.
            blocking: True to block until the move is complete. Defaults to True.
            rapid: True to perform a rapid move. Makes feedrate default to
                :attr:`self.configuration.default_rapid_feedrate <XYZ_CONFIG.default_rapid_feedrate>`. Defaults to False.
        """  # noqa: W505
        pass

    @abstractmethod
    def get_mpos(self, timeout: float = 2.0) -> list[float]:
        """Get the current machine position.

        Args:
            timeout: Timeout in seconds. Defaults to 2.0.

        Returns:
            The current machine position [x, y, z].
        """
        pass

    @abstractmethod
    def get_wpos(self, timeout: float = 2.0) -> list[float]:
        """Get the current work position.

        Args:
            timeout: Timeout in seconds. Defaults to 2.0.

        Returns:
            The current work position [x, y, z].
        """
        pass

    def set_wpos(
        self,
        position: list[float | None],
        coordinate_system: int | None = None,
    ) -> None:
        """Set the Work Position (WPos) of the machine at its current physical location.

        This method acts as a "zeroing" or "touch-off" function. It calculates and
        applies the necessary Work Coordinate Offset (WCO) so that the machine's
        current physical location (MPos) becomes the specified work position.
        It does this using the formula: ``WCO = MPos - desired_WPos``.

        After calling this method, querying the Work Position will return the
        values you specified in the ``position`` argument.

        Args:
            position: The desired [X, Y, Z] work coordinates for the current
                physical location. Pass ``None`` for any axis to leave its
                current offset unchanged.
            coordinate_system: The target Work Coordinate System (WCS) index (1-9).
                Defaults to the currently active coordinate system if not provided.

        Raises:
            ValueError: If the ``coordinate_system`` is out of bounds, or if the
                ``position`` list does not contain exactly 3 elements.

        Examples:
            Set the current physical location to be the origin (0, 0, 0) of the
            currently active work coordinate system:

            .. code-block:: python

                controller.set_wpos([0.0, 0.0, 0.0])
        """
        self.wait_until_idle()

        if coordinate_system is None:
            coordinate_system = self.active_coordinate_system

        self._validate_wcs(coordinate_system)

        if len(position) != 3:
            raise ValueError("position must be of length 3. Use None to skip an axis.")

        # Retrieve current absolute machine position
        current_mpos = self.get_mpos()

        offset: list[float | None] = [None, None, None]
        for i, desired_wpos in enumerate(position):
            if desired_wpos is not None:
                offset[i] = current_mpos[i] - desired_wpos

        self.set_wco(offset, coordinate_system)

    @abstractmethod
    def get_wcos(self, timeout: float = 2.0) -> list[list[float] | None]:
        """Get the current work coordinate offsets.

        Args:
            timeout: Timeout in seconds. Defaults to 2.0.

        Returns:
            A list of work coordinate offsets.
        """
        pass

    @abstractmethod
    def set_wco(
        self,
        offset: list[float | None],
        coordinate_system: int | None = None,
    ) -> None:
        """Set the Work Coordinate Offset (WCO) for a coordinate system.

        The relationship between positions is::

            WPos = MPos - WCO

        so setting the WCO changes how the controller reports work-position.
        The machine should not move when setting the WCO!

        Args:
            offset: Desired [X, Y, Z] WCO values
                expressed in machine coordinates. Pass ``None`` for any axis
                to leave that axis's offset unchanged.
            coordinate_system: Target WCS number (1-9).
                Defaults to the currently active coordinate system.

        Raises:
            ValueError: If coordinate_system is 0 (machine) or out of range,
                or if offset is not length 3.
        """

    @property
    @abstractmethod
    def active_coordinate_system(self) -> int:
        """The currently active Work Coordinate System (WCS) index.

        Returns:
            The active coordinate system.
        """
        pass

    @active_coordinate_system.setter
    @abstractmethod
    def active_coordinate_system(self, coordinate_system: int) -> None:
        pass

    @abstractmethod
    def get_state(self, timeout: float = 2.0) -> XYZ_STATE:
        """Get the current state of the stage.

        Args:
            timeout: Timeout in seconds. Defaults to 2.0.

        Returns:
            The current state.
        """
        pass

    @abstractmethod
    def wait_until_idle(self, timeout: float = 10.0) -> None:
        """Wait until the stage is idle.

        Args:
            timeout: Timeout in seconds. Defaults to 10.0.
        """
        pass

    def add_unsafe_zone(
        self, min_bound: Sequence[float], max_bound: Sequence[float]
    ) -> None:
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
            min_bound: The [X, Y, Z] minimum coordinates of the box.
                Must be specified in absolute machine coordinates (MPos).
            max_bound: The [X, Y, Z] maximum coordinates of the box.
                Must be specified in absolute machine coordinates (MPos).

        Raises:
            ValueError: If the bounds are not exactly 3D coordinates.
        """
        if len(min_bound) != 3 or len(max_bound) != 3:
            raise ValueError("Bounds must be 3D coordinates.")
        min_b = [min(a, b) for a, b in zip(min_bound, max_bound)]
        max_b = [max(a, b) for a, b in zip(min_bound, max_bound)]
        self.unsafe_zones.append((min_b, max_b))

    def add_safe_zone(
        self, min_bound: Sequence[float], max_bound: Sequence[float]
    ) -> None:
        """Add a cuboid region that explicitly overrides unsafe zones.

        This designates an area where the CNC is allowed to go, even if it
        overlaps with an `unsafe_zone`. It acts as an exemption so complex
        avoidance geometries can be constructed by combining multiple zones.

        Args:
            min_bound: The [X, Y, Z] minimum coordinates of the safe box.
                Must be specified in absolute machine coordinates (MPos).
            max_bound: The [X, Y, Z] maximum coordinates of the safe box.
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

    # ---------------------------------------------------------------------------- #
    #                                Private Helpers                               #
    # ---------------------------------------------------------------------------- #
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
            True if the move is unsafe, False otherwise.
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

    def _init_safety_zones(self) -> None:
        """Initialize the safety zones."""
        self.unsafe_zones = []
        self.safe_zones = []

    def _validate_coordinate_system(self, coordinate_system: int) -> None:
        """Validate that the coordinate system index is valid.

        Args:
            coordinate_system: The coordinate system index to validate.

        Raises:
            ValueError: If the coordinate system index is out of range.
        """
        if (
            coordinate_system < 0
            or coordinate_system > self.capabilities.supported_number_of_wcs
        ):
            raise ValueError(
                f"Coordinate system {coordinate_system} is not supported. "
                f"This controller only supports WCS 0 - {self.capabilities.supported_number_of_wcs}."
            )

    def _validate_wcs(self, coordinate_system: int) -> None:
        """Validate that the coordinate system is a WCS.

        Args:
            coordinate_system: The coordinate system index to validate.

        Raises:
            ValueError: If the coordinate system index is not a valid WCS.
        """
        self._validate_coordinate_system(coordinate_system)
        if coordinate_system == 0:
            raise ValueError(
                "0 is reserved for machine coordinates and is not a valid WCS index. "
                f"Choose a WCS (1-{self.capabilities.supported_number_of_wcs}) instead."
            )
