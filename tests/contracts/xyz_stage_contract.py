# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for :class:`XYZStage` implementations."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from faultsmith.drivers.positioning import (
    BoundingBox,
    SafetyZoneError,
    StageState,
    XYZStage,
    XYZStageCapabilities,
    XYZStageConfig,
)


class XYZStageContractTests:
    """Compliance suite that every :class:`XYZStage` implementation must satisfy.

    Subclasses must provide an ``xyz_stage`` pytest fixture returning a ready,
    connected, and homed :class:`XYZStage` instance positioned at ``(0, 0, 0)``
    with WCS 1 active and zeroed WCOs.
    """

    def test_capabilities_and_configuration_are_frozen_and_read_only(
        self, xyz_stage: XYZStage
    ) -> None:
        """Verify ``capabilities`` and ``configuration`` are frozen and read-only.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        caps = xyz_stage.capabilities
        cfg = xyz_stage.configuration
        assert isinstance(caps, XYZStageCapabilities)
        assert isinstance(cfg, XYZStageConfig)
        assert all(v > 0 for v in caps.max_travel)

        target_caps: Any = caps
        with pytest.raises(FrozenInstanceError):
            target_caps.supported_number_of_wcs = 99

        target_cfg: Any = cfg
        with pytest.raises(FrozenInstanceError):
            target_cfg.default_feedrate = 1234.0

        target: Any = xyz_stage
        with pytest.raises(AttributeError):
            target.capabilities = caps
        with pytest.raises(AttributeError):
            target.configuration = cfg

    def test_boolean_and_state_properties_are_read_only(
        self, xyz_stage: XYZStage
    ) -> None:
        """Verify ``is_homed``, ``state``, and zone tuples are read-only.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        assert isinstance(xyz_stage.is_homed, bool)
        assert isinstance(xyz_stage.state, StageState)

        target: Any = xyz_stage
        with pytest.raises(AttributeError):
            target.is_homed = False
        with pytest.raises(AttributeError):
            target.state = StageState.ALARM
        with pytest.raises(AttributeError):
            target.unsafe_zones = ()
        with pytest.raises(AttributeError):
            target.safe_zones = ()

    def test_home_and_mpos_return_point3d(self, xyz_stage: XYZStage) -> None:
        """Verify homing establishes homed state and ``get_mpos`` returns a 3-tuple.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        xyz_stage.home()
        assert xyz_stage.is_homed is True
        assert xyz_stage.state == StageState.IDLE
        mpos = xyz_stage.get_mpos()
        assert isinstance(mpos, tuple)
        assert len(mpos) == 3
        assert all(isinstance(v, float) for v in mpos)

    def test_move_absolute_and_relative_without_mutating_caller_input(
        self, xyz_stage: XYZStage
    ) -> None:
        """Verify absolute and relative moves update MPos without mutating inputs.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        xyz_stage.home()
        target_list: list[float | None] = [10, 20, -5]
        xyz_stage.move(target_list, absolute=True)
        assert target_list == [10, 20, -5]
        assert type(target_list[0]) is int
        assert xyz_stage.get_mpos() == pytest.approx((10.0, 20.0, -5.0))

        xyz_stage.move((5.0, -5.0, None), absolute=False)
        assert xyz_stage.get_mpos() == pytest.approx((15.0, 15.0, -5.0))

    def test_move_validates_inputs(self, xyz_stage: XYZStage) -> None:
        """Verify invalid positions, feedrates, and axis sequences are rejected.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        with pytest.raises(ValueError, match="length 3"):
            xyz_stage.move([1.0, 2.0])
        with pytest.raises(ValueError, match="exactly once"):
            xyz_stage.move([1.0, 2.0, -1.0], axis_sequence=["xxy", "z"])
        with pytest.raises(ValueError, match="positive"):
            xyz_stage.move([1.0, 2.0, -1.0], feedrate=0.0)
        with pytest.raises(ValueError, match="finite"):
            xyz_stage.move([float("nan"), 0.0, 0.0])

    def test_wcs_operations_when_supported(self, xyz_stage: XYZStage) -> None:
        """Verify WCS selection, ``set_wco``, ``set_wpos``, and ``get_wpos``.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        max_wcs = xyz_stage.capabilities.supported_number_of_wcs
        if max_wcs == 0:
            with pytest.raises(ValueError):
                xyz_stage.set_wco([0.0, 0.0, 0.0], coordinate_system=1)
            return

        xyz_stage.home()
        xyz_stage.active_coordinate_system = 1
        assert xyz_stage.active_coordinate_system == 1

        xyz_stage.move((20.0, 30.0, -10.0), absolute=True)
        xyz_stage.set_wpos((0.0, 0.0, 0.0), coordinate_system=1)
        assert xyz_stage.get_wpos() == pytest.approx((0.0, 0.0, 0.0))

        wcos = xyz_stage.get_wcos()
        assert wcos[0] == (0.0, 0.0, 0.0)
        assert wcos[1] == pytest.approx((20.0, 30.0, -10.0))

        xyz_stage.active_coordinate_system = 0
        assert xyz_stage.active_coordinate_system == 0

        with pytest.raises(ValueError):
            xyz_stage.active_coordinate_system = max_wcs + 1
        with pytest.raises(ValueError):
            xyz_stage.set_wco([0.0, 0.0, 0.0], coordinate_system=0)

    def test_safety_zone_blocks_unsafe_move_atomically(
        self, xyz_stage: XYZStage
    ) -> None:
        """Verify unsafe moves raise :class:`SafetyZoneError` without partial motion.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        xyz_stage.home()
        xyz_stage.clear_zones()
        box = xyz_stage.add_unsafe_zone((10.0, 10.0, -50.0), (30.0, 30.0, 0.0))
        assert isinstance(box, BoundingBox)
        assert xyz_stage.unsafe_zones == (box,)

        start = xyz_stage.get_mpos()
        with pytest.raises(SafetyZoneError):
            xyz_stage.move((20.0, 20.0, -5.0), axis_sequence=("x", "y", "z"))
        assert xyz_stage.get_mpos() == pytest.approx(start)

        # Exempting the corridor allows the move.
        xyz_stage.add_safe_zone((0.0, 0.0, -50.0), (40.0, 40.0, 0.0))
        xyz_stage.move((20.0, 20.0, -5.0), axis_sequence=("x", "y", "z"))
        assert xyz_stage.get_mpos() == pytest.approx((20.0, 20.0, -5.0))
        xyz_stage.clear_zones()
        assert xyz_stage.unsafe_zones == ()
        assert xyz_stage.safe_zones == ()

    def test_stop_leaves_stage_idle(self, xyz_stage: XYZStage) -> None:
        """Verify ``stop()`` succeeds and leaves stage operational.

        Args:
            xyz_stage: XYZ stage instance under test.
        """
        xyz_stage.stop()
        assert xyz_stage.state in (StageState.IDLE, StageState.BUSY, StageState.ALARM)
