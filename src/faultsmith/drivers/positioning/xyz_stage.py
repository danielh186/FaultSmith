# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and generic interface for 3-axis XYZ positioning stages.

This module defines :class:`XYZStage`, the unified FaultSmith interface for
controlling 3-axis (X, Y, Z) positioning stages across different underlying
controllers (such as grblHAL, GRBL, Marlin, or proprietary stages).

Coordinate System Convention
----------------------------
This API adheres to a standard right-handed Cartesian coordinate system
(**ISO 841** / **DIN 66217**):

* **+X** moves from left to right.
* **+Y** moves from front to back (away from the operator).
* **+Z** moves from down to up.

By convention, Machine Position (MPos) travel bounds are defined using positive
magnitudes in :attr:`XYZStageCapabilities.max_travel`:

* **X-axis**: ``0.0`` to ``+max_travel[0]``
* **Y-axis**: ``0.0`` to ``+max_travel[1]``
* **Z-axis**: homed at its highest (safest) point ``0.0``, travelling downward
  into negative space from ``0.0`` to ``-max_travel[2]``.

Work Coordinate Systems (WCS)
-----------------------------
Work Coordinate Offsets (WCO) let callers define arbitrary task origins without
losing the machine's physical origin:

.. code-block:: text

    WPos = MPos - WCO

Coordinate system ``0`` denotes absolute machine coordinates (MPos), while
``1..supported_number_of_wcs`` denote Work Coordinate Systems (e.g. ``G54``
through ``G59.3``). Controllers without WCS support set
:attr:`XYZStageCapabilities.supported_number_of_wcs` to ``0``.

Travel Limits
-------------
Implementations must plan **all** segments of a move and check that each one
ends inside :attr:`XYZStageCapabilities.workspace` before transmitting any
motion command, raising :class:`OutOfTravelError` otherwise.

Safety Zones and Collision Avoidance
------------------------------------
Callers may define Axis-Aligned Bounding Boxes (:class:`~.geometry.BoundingBox`)
in machine coordinates via :meth:`XYZStage.add_unsafe_zone` and
:meth:`XYZStage.add_safe_zone`. Implementations must plan and validate **all**
segments of a move (including Z-hops and sequential axis moves) against safety
zones before transmitting any motion command to hardware, raising
:class:`SafetyZoneError` if any segment enters an unexempted unsafe zone.

.. warning::
    Software collision avoidance assumes linear interpolation between segment
    endpoints. Controllers or kinematics that deviate from straight-line
    interpolation may not be fully protected by software AABB raytracing.
"""

from __future__ import annotations

__doc_title__ = "XYZ Stage"

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from faultsmith.core import (
    validate_finite_real,
    validate_int,
    validate_positive_finite,
)

from .geometry import (
    BoundingBox,
    PlannedSegment,
    Point3D,
    is_segment_unsafe,
    validate_axis_sequence,
    validate_optional_point3d,
    validate_point3d,
)

#: Slack in mm when comparing a target with the travel bounds, so that float
#: rounding does not reject a target exactly on a bound.
_TRAVEL_TOLERANCE: float = 1e-6


class PositioningError(Exception):
    """Base exception for positioning stage operational faults."""


class SafetyZoneError(PositioningError):
    """Raised when a planned move intersects an unexempted unsafe zone."""


class OutOfTravelError(PositioningError):
    """Raised when a planned move leaves the machine travel range."""


class AlarmError(PositioningError):
    """Raised when the stage is in or enters an alarm/interlock state."""


class NotHomedError(PositioningError):
    """Raised when an operation requires homing before execution."""


class StageState(StrEnum):
    """Standardized operational states for an XYZ positioning stage."""

    #: Stage is stationary and ready to accept commands.
    IDLE = "idle"

    #: Stage is actively moving, homing, jogging, or in feed hold.
    BUSY = "busy"

    #: Stage is in an error, interlock, or alarm state and cannot move.
    ALARM = "alarm"


def _validate_positive_triple(values: Sequence[float], name: str) -> Point3D:
    """Validate a 3-element sequence of strictly positive finite numbers.

    Args:
        values: Candidate 3-element numeric sequence.
        name: Field name for error messages.

    Returns:
        Validated ``(x, y, z)`` tuple of positive ``float`` values.

    Raises:
        TypeError: If ``values`` is not a sequence of numbers.
        ValueError: If length is not 3 or any element is non-positive/non-finite.
    """
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise TypeError(
            f"{name} must be a 3-element sequence, got {type(values).__name__}."
        )
    if len(values) != 3:
        raise ValueError(f"{name} must have length 3, got {len(values)}.")
    return (
        validate_positive_finite(values[0], f"{name}[0]"),
        validate_positive_finite(values[1], f"{name}[1]"),
        validate_positive_finite(values[2], f"{name}[2]"),
    )


@dataclass(frozen=True)
class XYZStageConfig:
    """Immutable motion defaults for an :class:`XYZStage`."""

    #: Default linear feedrate in mm/min for :meth:`XYZStage.move`.
    default_feedrate: float = 1000.0

    #: Default rapid feedrate in mm/min for :meth:`XYZStage.move`.
    default_rapid_feedrate: float = 3000.0

    #: Default sequential axis order (e.g. ``("xyz",)`` or ``("xy", "z")``).
    default_axis_sequence: tuple[str, ...] = ("xyz",)

    #: Default Z-hop enable flag for :meth:`XYZStage.move`.
    default_z_hop: bool = False

    #: Default Z-hop height in machine coordinates (MPos, mm), or ``None``.
    default_z_hop_height: float | None = None

    def __post_init__(self) -> None:
        """Validate feedrates, axis sequence, and optional Z-hop height."""
        object.__setattr__(
            self,
            "default_feedrate",
            validate_positive_finite(self.default_feedrate, "default_feedrate"),
        )
        object.__setattr__(
            self,
            "default_rapid_feedrate",
            validate_positive_finite(
                self.default_rapid_feedrate, "default_rapid_feedrate"
            ),
        )
        object.__setattr__(
            self,
            "default_axis_sequence",
            validate_axis_sequence(self.default_axis_sequence, "default_axis_sequence"),
        )
        if not isinstance(self.default_z_hop, bool):
            raise TypeError(
                "default_z_hop must be a bool, "
                f"got {type(self.default_z_hop).__name__}."
            )
        if self.default_z_hop_height is not None:
            object.__setattr__(
                self,
                "default_z_hop_height",
                validate_finite_real(
                    self.default_z_hop_height,
                    "default_z_hop_height",
                    allow_negative=True,
                ),
            )


@dataclass(frozen=True)
class XYZStageCapabilities:
    """Frozen hardware capabilities and physical limits of an :class:`XYZStage`."""

    #: Whether the controller can home individual axes (e.g. ``"X"``).
    supports_individual_axis_homing: bool

    #: Number of Work Coordinate Systems supported (``0`` if unsupported).
    supported_number_of_wcs: int

    #: Whether the controller supports coordinate system rotation (``G68``/``G69``).
    supports_wcs_rotation: bool

    #: Positive maximum travel magnitudes ``(x, y, z)`` in mm.
    max_travel: Point3D

    #: Optional maximum axis accelerations ``(x, y, z)`` in mm/s^2.
    max_accel: Point3D | None = None

    #: Optional maximum axis feedrates ``(x, y, z)`` in mm/min.
    max_feedrate: Point3D | None = None

    @property
    def workspace(self) -> BoundingBox:
        """Signed MPos workspace bounds derived from :attr:`max_travel`.

        Follows the right-handed ISO 841 stage convention: X in
        ``[0, +max_travel[0]]``, Y in ``[0, +max_travel[1]]``, and Z in
        ``[-max_travel[2], 0]``.
        """
        return BoundingBox(
            min_bound=(0.0, 0.0, -self.max_travel[2]),
            max_bound=(self.max_travel[0], self.max_travel[1], 0.0),
        )

    def __post_init__(self) -> None:
        """Validate capability flags, WCS count, and positive axis limits."""
        if not isinstance(self.supports_individual_axis_homing, bool):
            raise TypeError(
                "supports_individual_axis_homing must be a bool, "
                f"got {type(self.supports_individual_axis_homing).__name__}."
            )
        if not isinstance(self.supports_wcs_rotation, bool):
            raise TypeError(
                "supports_wcs_rotation must be a bool, "
                f"got {type(self.supports_wcs_rotation).__name__}."
            )
        validate_int(
            self.supported_number_of_wcs, "supported_number_of_wcs", min_value=0
        )
        object.__setattr__(
            self, "max_travel", _validate_positive_triple(self.max_travel, "max_travel")
        )
        if self.max_accel is not None:
            object.__setattr__(
                self,
                "max_accel",
                _validate_positive_triple(self.max_accel, "max_accel"),
            )
        if self.max_feedrate is not None:
            object.__setattr__(
                self,
                "max_feedrate",
                _validate_positive_triple(self.max_feedrate, "max_feedrate"),
            )


class XYZStage(ABC):
    """Abstract base class for 3-axis XYZ positioning stages."""

    #: Internal list of forbidden MPos bounding boxes.
    _unsafe_zones: list[BoundingBox]

    #: Internal list of safe-override MPos bounding boxes.
    _safe_zones: list[BoundingBox]

    def __init__(self) -> None:
        """Initialize safety-zone storage for the stage."""
        self._unsafe_zones = []
        self._safe_zones = []

    def _ensure_zones_initialized(self) -> None:
        """Ensure internal zone lists exist even if subclass bypassed ``__init__``."""
        if not hasattr(self, "_unsafe_zones"):
            self._unsafe_zones = []
        if not hasattr(self, "_safe_zones"):
            self._safe_zones = []

    # ------------------------------------------------------------------------ #
    #                         Capabilities & Config                            #
    # ------------------------------------------------------------------------ #

    @property
    @abstractmethod
    def capabilities(self) -> XYZStageCapabilities:
        """Frozen hardware capabilities and physical limits of the stage."""

    @property
    @abstractmethod
    def configuration(self) -> XYZStageConfig:
        """Immutable motion defaults for the stage."""

    # ------------------------------------------------------------------------ #
    #                             State & Homing                               #
    # ------------------------------------------------------------------------ #

    @property
    @abstractmethod
    def is_homed(self) -> bool:
        """Whether all three axes of the stage are currently homed."""

    @property
    @abstractmethod
    def state(self) -> StageState:
        """Current operational state of the stage."""

    @abstractmethod
    def home(self, axes: str | None = None, *, timeout: float | None = None) -> None:
        """Execute a homing cycle to establish the machine origin.

        Args:
            axes: Optional subset of axes to home (e.g. ``"X"``, ``"XY"``).
                Homes all axes when ``None``. Defaults to ``None``.
            timeout: Maximum seconds to wait for homing to finish. Uses the
                stage's default homing timeout when ``None``. Defaults to
                ``None``.
        """

    @abstractmethod
    def wait_until_idle(self, *, timeout: float | None = None) -> None:
        """Block until the stage reaches :attr:`StageState.IDLE`.

        Args:
            timeout: Maximum seconds to wait. Uses the stage's default motion
                timeout when ``None``. Defaults to ``None``.
        """

    @abstractmethod
    def stop(self) -> None:
        """Immediately halt stage motion."""

    # ------------------------------------------------------------------------ #
    #                                 Motion                                   #
    # ------------------------------------------------------------------------ #

    @abstractmethod
    def move(
        self,
        position: Sequence[float | None],
        *,
        feedrate: float | None = None,
        absolute: bool = True,
        axis_sequence: Sequence[str] | None = None,
        z_hop: bool | None = None,
        z_hop_height: float | None = None,
        blocking: bool = True,
        rapid: bool = False,
    ) -> None:
        """Move the stage to a target position or by a relative offset.

        Args:
            position: Target ``(x, y, z)`` coordinates or offsets in mm. Pass
                ``None`` for axes that should not move.
            feedrate: Linear feedrate in mm/min. Defaults to
                :attr:`XYZStageConfig.default_feedrate` or
                :attr:`XYZStageConfig.default_rapid_feedrate` depending on
                ``rapid``.
            absolute: ``True`` for absolute positioning, ``False`` for relative
                displacement. Defaults to ``True``.
            axis_sequence: Optional sequence of axis groups (e.g.
                ``("xy", "z")``). Defaults to
                :attr:`XYZStageConfig.default_axis_sequence`.
            z_hop: Whether to lift Z to ``z_hop_height`` before XY movement.
                Defaults to :attr:`XYZStageConfig.default_z_hop`.
            z_hop_height: Safe Z height in machine coordinates (MPos, mm).
                Defaults to :attr:`XYZStageConfig.default_z_hop_height`.
            blocking: If ``True``, block until the stage returns to
                :attr:`StageState.IDLE`. Defaults to ``True``.
            rapid: If ``True``, use rapid motion instead of controlled linear
                interpolation. Defaults to ``False``.
        """

    # ------------------------------------------------------------------------ #
    #                    Positions & Work Coordinate Systems                   #
    # ------------------------------------------------------------------------ #

    @abstractmethod
    def get_mpos(self, *, timeout: float | None = None) -> Point3D:
        """Query the current Machine Position (MPos) without waiting for idle.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Current machine position ``(x, y, z)`` in mm.
        """

    @abstractmethod
    def get_wpos(self, *, timeout: float | None = None) -> Point3D:
        """Query the current Work Position (WPos) without waiting for idle.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Current work position ``(x, y, z)`` in mm.
        """

    @abstractmethod
    def get_wcos(self, *, timeout: float | None = None) -> tuple[Point3D | None, ...]:
        """Query Work Coordinate Offsets for machine coordinates and all WCSs.

        Index ``0`` is always ``(0.0, 0.0, 0.0)`` (machine coordinates);
        indices ``1..supported_number_of_wcs`` correspond to WCS 1..N.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Tuple of ``(x, y, z)`` offsets (or ``None`` if unavailable).
        """

    @abstractmethod
    def set_wco(
        self,
        offset: Sequence[float | None],
        *,
        coordinate_system: int | None = None,
    ) -> None:
        """Set the Work Coordinate Offset (WCO) for a WCS without moving.

        Args:
            offset: Desired ``(x, y, z)`` WCO values in machine coordinates.
                Pass ``None`` for any axis to leave its offset unchanged.
            coordinate_system: Target WCS index (``1..N``). Defaults to the
                currently active coordinate system when ``None``.
        """

    def set_wpos(
        self,
        position: Sequence[float | None],
        *,
        coordinate_system: int | None = None,
    ) -> None:
        """Zero or touch-off a WCS so the current physical location equals ``position``.

        Computes ``WCO = MPos - desired_WPos`` for each non-``None`` axis and
        applies it via :meth:`set_wco`.

        Args:
            position: Desired ``(x, y, z)`` work coordinates at the current
                physical location. Pass ``None`` to leave an axis unchanged.
            coordinate_system: Target WCS index (``1..N``). Defaults to the
                currently active coordinate system when ``None``.

        Raises:
            ValueError: If ``position`` is invalid or ``coordinate_system`` is
                ``0`` or out of range.
        """
        validated = validate_optional_point3d(position, "position")
        self.wait_until_idle()

        target_cs = (
            self.active_coordinate_system
            if coordinate_system is None
            else coordinate_system
        )
        self._validate_wcs(target_cs)

        if all(val is None for val in validated):
            return

        current_mpos = self.get_mpos()
        offset: list[float | None] = [
            (current_mpos[i] - val) if val is not None else None
            for i, val in enumerate(validated)
        ]
        self.set_wco(offset, coordinate_system=target_cs)

    @property
    @abstractmethod
    def active_coordinate_system(self) -> int:
        """Active coordinate system index (``0`` = machine, ``1..N`` = WCS)."""

    @active_coordinate_system.setter
    @abstractmethod
    def active_coordinate_system(self, coordinate_system: int) -> None:
        """Select the active coordinate system index."""

    # ------------------------------------------------------------------------ #
    #                              Safety Zones                                #
    # ------------------------------------------------------------------------ #

    @property
    def unsafe_zones(self) -> tuple[BoundingBox, ...]:
        """Read-only tuple of configured forbidden MPos bounding boxes."""
        self._ensure_zones_initialized()
        return tuple(self._unsafe_zones)

    @property
    def safe_zones(self) -> tuple[BoundingBox, ...]:
        """Read-only tuple of configured safe-override MPos bounding boxes."""
        self._ensure_zones_initialized()
        return tuple(self._safe_zones)

    def add_unsafe_zone(
        self, min_bound: Sequence[float], max_bound: Sequence[float]
    ) -> BoundingBox:
        """Add a forbidden cuboid region in machine coordinates (MPos).

        Args:
            min_bound: First corner ``(x, y, z)`` in MPos (mm).
            max_bound: Opposite corner ``(x, y, z)`` in MPos (mm).

        Returns:
            The normalized :class:`BoundingBox` added to :attr:`unsafe_zones`.
        """
        self._ensure_zones_initialized()
        box = BoundingBox(
            min_bound=validate_point3d(min_bound, "min_bound"),
            max_bound=validate_point3d(max_bound, "max_bound"),
        )
        self._unsafe_zones.append(box)
        return box

    def add_safe_zone(
        self, min_bound: Sequence[float], max_bound: Sequence[float]
    ) -> BoundingBox:
        """Add a safe cuboid region in MPos that exempts overlapping unsafe zones.

        Args:
            min_bound: First corner ``(x, y, z)`` in MPos (mm).
            max_bound: Opposite corner ``(x, y, z)`` in MPos (mm).

        Returns:
            The normalized :class:`BoundingBox` added to :attr:`safe_zones`.
        """
        self._ensure_zones_initialized()
        box = BoundingBox(
            min_bound=validate_point3d(min_bound, "min_bound"),
            max_bound=validate_point3d(max_bound, "max_bound"),
        )
        self._safe_zones.append(box)
        return box

    def clear_zones(self) -> None:
        """Remove all configured safe and unsafe zones."""
        self._ensure_zones_initialized()
        self._unsafe_zones.clear()
        self._safe_zones.clear()

    # ------------------------------------------------------------------------ #
    #                            Validation Helpers                            #
    # ------------------------------------------------------------------------ #

    def _validate_coordinate_system(self, coordinate_system: int) -> int:
        """Validate that ``coordinate_system`` is within ``0..supported_number_of_wcs``.

        Args:
            coordinate_system: Candidate coordinate system index.

        Returns:
            The validated integer index.

        Raises:
            TypeError: If ``coordinate_system`` is not an ``int`` (or is ``bool``).
            ValueError: If ``coordinate_system`` is outside ``0..N``.
        """
        max_wcs = self.capabilities.supported_number_of_wcs
        return validate_int(
            coordinate_system, "coordinate_system", min_value=0, max_value=max_wcs
        )

    def _validate_wcs(self, coordinate_system: int) -> int:
        """Validate that ``coordinate_system`` is a writable WCS (``1..N``).

        Args:
            coordinate_system: Candidate WCS index.

        Returns:
            The validated WCS index.

        Raises:
            TypeError: If ``coordinate_system`` is not an ``int`` (or is ``bool``).
            ValueError: If ``coordinate_system`` is ``0`` or out of range, or
                if the stage does not support WCS.
        """
        max_wcs = self.capabilities.supported_number_of_wcs
        validated = validate_int(
            coordinate_system, "coordinate_system", min_value=0, max_value=max_wcs
        )
        if validated == 0:
            raise ValueError(
                "0 is reserved for machine coordinates and is not a valid WCS index. "
                f"Choose a WCS (1-{max_wcs}) instead."
                if max_wcs > 0
                else "This controller does not support Work Coordinate Systems."
            )
        return validated

    def _validate_segments_in_workspace(
        self, segments: Sequence[PlannedSegment]
    ) -> None:
        """Verify that every planned segment ends inside the machine travel range.

        Checking the whole plan before any motion command is sent keeps a
        multi-segment move from stopping part-way, and avoids the controller
        raising a travel alarm that needs a reset.

        Args:
            segments: Ordered sequence of planned MPos motion segments.

        Raises:
            OutOfTravelError: If any segment ends outside
                :attr:`XYZStageCapabilities.workspace`.
        """
        workspace = self.capabilities.workspace
        for seg in segments:
            for axis, (low, value, high) in enumerate(
                zip(workspace.min_bound, seg.end_mpos, workspace.max_bound, strict=True)
            ):
                if low - _TRAVEL_TOLERANCE <= value <= high + _TRAVEL_TOLERANCE:
                    continue
                raise OutOfTravelError(
                    f"Move target {value:.3f} mm on axis {'XYZ'[axis]} is outside "
                    f"the machine travel range [{low:.3f}, {high:.3f}] mm. "
                    "No motion command was sent."
                )

    def _validate_segments_safe(self, segments: Sequence[PlannedSegment]) -> None:
        """Verify that every planned segment avoids unexempted unsafe zones.

        Args:
            segments: Ordered sequence of planned MPos motion segments.

        Raises:
            SafetyZoneError: If any segment intersects an unsafe zone not fully
                covered by configured safe zones.
        """
        self._ensure_zones_initialized()
        if not self._unsafe_zones:
            return
        for seg in segments:
            if is_segment_unsafe(
                seg.start_mpos,
                seg.end_mpos,
                self._unsafe_zones,
                self._safe_zones,
            ):
                raise SafetyZoneError(
                    f"Move segment from MPos {seg.start_mpos} to {seg.end_mpos} "
                    "intersects an unsafe zone not fully covered by safe zones."
                )


__all__ = [
    "AlarmError",
    "NotHomedError",
    "OutOfTravelError",
    "PositioningError",
    "SafetyZoneError",
    "StageState",
    "XYZStage",
    "XYZStageCapabilities",
    "XYZStageConfig",
]
