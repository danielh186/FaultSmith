# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.positioning.xyz_stage`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, override

import pytest

from faultsmith.core import validate_positive_finite
from faultsmith.drivers.positioning import (
    Point3D,
    StageState,
    XYZStage,
    XYZStageCapabilities,
    XYZStageConfig,
    plan_move_segments,
    validate_axis_sequence,
    validate_optional_point3d,
)
from tests.contracts.xyz_stage_contract import XYZStageContractTests


class _FakeXYZStage(XYZStage):
    """In-memory :class:`XYZStage` for testing base and contract behavior."""

    def __init__(self, *, supported_wcs: int = 9) -> None:
        super().__init__()
        self._caps = XYZStageCapabilities(
            supports_individual_axis_homing=True,
            supported_number_of_wcs=supported_wcs,
            supports_wcs_rotation=False,
            max_travel=(200.0, 300.0, 60.0),
            max_accel=(500.0, 500.0, 200.0),
            max_feedrate=(6000.0, 6000.0, 1500.0),
        )
        self._cfg = XYZStageConfig()
        self._homed = True
        self._state = StageState.IDLE
        self._mpos: Point3D = (0.0, 0.0, 0.0)
        self._wcos: list[Point3D] = [(0.0, 0.0, 0.0) for _ in range(supported_wcs + 1)]
        self._active_cs = 1 if supported_wcs > 0 else 0

    @property
    @override
    def capabilities(self) -> XYZStageCapabilities:
        return self._caps

    @property
    @override
    def configuration(self) -> XYZStageConfig:
        return self._cfg

    @property
    @override
    def is_homed(self) -> bool:
        return self._homed

    @property
    @override
    def state(self) -> StageState:
        return self._state

    @override
    def home(self, axes: str | None = None, *, timeout: float | None = None) -> None:
        if timeout is not None:
            validate_positive_finite(timeout, "timeout")
        self._mpos = (0.0, 0.0, 0.0)
        self._homed = True
        self._state = StageState.IDLE

    @override
    def wait_until_idle(self, *, timeout: float | None = None) -> None:
        if timeout is not None:
            validate_positive_finite(timeout, "timeout")

    @override
    def stop(self) -> None:
        self._state = StageState.IDLE

    @override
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
        target = validate_optional_point3d(position, "position")
        if feedrate is not None:
            validate_positive_finite(feedrate, "feedrate")
        seq = (
            self._cfg.default_axis_sequence
            if axis_sequence is None
            else validate_axis_sequence(axis_sequence, "axis_sequence")
        )
        segments = plan_move_segments(
            self._mpos,
            target,
            absolute=absolute,
            wco=self._wcos[self._active_cs],
            axis_sequence=seq,
            z_hop=self._cfg.default_z_hop if z_hop is None else z_hop,
            z_hop_height=(
                self._cfg.default_z_hop_height if z_hop_height is None else z_hop_height
            ),
            rapid=rapid,
            machine_coordinates=(self._active_cs == 0),
        )
        self._validate_segments_safe(segments)
        if segments:
            self._mpos = segments[-1].end_mpos

    @override
    def get_mpos(self, *, timeout: float | None = None) -> Point3D:
        return self._mpos

    @override
    def get_wpos(self, *, timeout: float | None = None) -> Point3D:
        wco = self._wcos[self._active_cs]
        return (
            self._mpos[0] - wco[0],
            self._mpos[1] - wco[1],
            self._mpos[2] - wco[2],
        )

    @override
    def get_wcos(self, *, timeout: float | None = None) -> tuple[Point3D | None, ...]:
        return tuple(self._wcos)

    @override
    def set_wco(
        self,
        offset: Sequence[float | None],
        *,
        coordinate_system: int | None = None,
    ) -> None:
        validated = validate_optional_point3d(offset, "offset")
        cs = self._active_cs if coordinate_system is None else coordinate_system
        self._validate_wcs(cs)
        cur = self._wcos[cs]
        self._wcos[cs] = (
            cur[0] if validated[0] is None else validated[0],
            cur[1] if validated[1] is None else validated[1],
            cur[2] if validated[2] is None else validated[2],
        )

    @property
    @override
    def active_coordinate_system(self) -> int:
        return self._active_cs

    @active_coordinate_system.setter
    @override
    def active_coordinate_system(self, coordinate_system: int) -> None:
        self._active_cs = self._validate_coordinate_system(coordinate_system)


class TestXYZStageDataclasses:
    """Validation tests for ``XYZStageConfig`` and ``XYZStageCapabilities``."""

    def test_config_validation(self) -> None:
        """Verify invalid config fields are rejected."""
        cfg = XYZStageConfig(
            default_feedrate=500,
            default_rapid_feedrate=2000,
            default_axis_sequence=("xy", "z"),
            default_z_hop=True,
            default_z_hop_height=-2.0,
        )
        assert cfg.default_feedrate == 500.0
        assert cfg.default_z_hop_height == -2.0

        bad_bool: Any = 1
        with pytest.raises(ValueError):
            XYZStageConfig(default_feedrate=0.0)
        with pytest.raises(TypeError):
            XYZStageConfig(default_z_hop=bad_bool)
        with pytest.raises(ValueError):
            XYZStageConfig(default_z_hop_height=float("inf"))

    def test_capabilities_validation(self) -> None:
        """Verify capability booleans, WCS count, and positive limits."""
        bad_bool: Any = 1
        bad_zero: Any = 0
        bad_str: Any = "123"
        bad_pair: Any = (100.0, 100.0)
        with pytest.raises(TypeError):
            XYZStageCapabilities(
                supports_individual_axis_homing=bad_bool,
                supported_number_of_wcs=9,
                supports_wcs_rotation=False,
                max_travel=(100.0, 100.0, 50.0),
            )
        with pytest.raises(TypeError):
            XYZStageCapabilities(
                supports_individual_axis_homing=True,
                supported_number_of_wcs=9,
                supports_wcs_rotation=bad_zero,
                max_travel=(100.0, 100.0, 50.0),
            )
        with pytest.raises(ValueError):
            XYZStageCapabilities(
                supports_individual_axis_homing=True,
                supported_number_of_wcs=-1,
                supports_wcs_rotation=False,
                max_travel=(100.0, 100.0, 50.0),
            )
        with pytest.raises(ValueError):
            XYZStageCapabilities(
                supports_individual_axis_homing=True,
                supported_number_of_wcs=9,
                supports_wcs_rotation=False,
                max_travel=(100.0, 100.0, -50.0),
            )
        with pytest.raises(TypeError):
            XYZStageCapabilities(
                supports_individual_axis_homing=True,
                supported_number_of_wcs=9,
                supports_wcs_rotation=False,
                max_travel=bad_str,
            )
        with pytest.raises(ValueError):
            XYZStageCapabilities(
                supports_individual_axis_homing=True,
                supported_number_of_wcs=9,
                supports_wcs_rotation=False,
                max_travel=bad_pair,
            )

        caps = XYZStageCapabilities(
            supports_individual_axis_homing=True,
            supported_number_of_wcs=9,
            supports_wcs_rotation=False,
            max_travel=(194.0, 344.0, 64.0),
        )
        assert caps.workspace.min_bound == (0.0, 0.0, -64.0)
        assert caps.workspace.max_bound == (194.0, 344.0, 0.0)


class TestFakeXYZStageContract(XYZStageContractTests):
    """Verify the reusable contract suite passes on the in-memory stage."""

    @pytest.fixture
    def xyz_stage(self) -> XYZStage:
        """Provide a fresh fake XYZ stage.

        Returns:
            Fresh :class:`_FakeXYZStage` instance.
        """
        return _FakeXYZStage()

    def test_set_wpos_all_none_is_noop(self) -> None:
        """Verify ``set_wpos((None, None, None))`` leaves WCOs unchanged."""
        stage = _FakeXYZStage()
        stage.set_wco((5.0, 6.0, -1.0), coordinate_system=1)
        stage.set_wpos((None, None, None), coordinate_system=1)
        assert stage.get_wcos()[1] == (5.0, 6.0, -1.0)

    def test_zero_wcs_stage_rejects_wcs_zero_with_clear_message(self) -> None:
        """Verify controllers with ``supported_number_of_wcs == 0`` reject WCS ops."""
        stage = _FakeXYZStage(supported_wcs=0)
        with pytest.raises(ValueError, match="does not support"):
            stage.set_wco((0.0, 0.0, 0.0), coordinate_system=0)
