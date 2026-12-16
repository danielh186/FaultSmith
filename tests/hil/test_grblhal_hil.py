# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for :mod:`faultsmith.devices.grblhal_controller`.

Read-only protocol and capability tests run whenever ``[grblhal].port`` (or
``FAULTSMITH_HIL_GRBLHAL_PORT``) is configured. Tests that home or physically
move the stage additionally require ``[grblhal].allow_motion = true`` (or
``FAULTSMITH_HIL_GRBLHAL_ALLOW_MOTION=1``).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from faultsmith.devices.grblhal_controller import GrblHalController
from faultsmith.drivers.positioning import (
    AlarmError,
    OutOfTravelError,
    SafetyZoneError,
    StageState,
    XYZStageConfig,
)
from tests.hil.conftest import GrblHalHILConfig

pytestmark = [pytest.mark.hil, pytest.mark.grblhal]


@pytest.fixture
def grblhal_controller(
    grblhal_hil_config: GrblHalHILConfig,
) -> Iterator[GrblHalController]:
    """Yield a connected :class:`GrblHalController` and disconnect cleanly.

    Args:
        grblhal_hil_config: Configured physical grblHAL test parameters.

    Yields:
        GrblHalController: Connected controller instance.
    """
    ctrl = GrblHalController(
        grblhal_hil_config.port,
        baudrate=grblhal_hil_config.baudrate,
        config=XYZStageConfig(
            default_feedrate=1500.0,
            default_rapid_feedrate=3000.0,
        ),
    )
    ctrl.connect()
    try:
        yield ctrl
    finally:
        ctrl.clear_zones()
        if ctrl.is_connected:
            ctrl.disconnect()


@pytest.fixture
def grblhal_motion_controller(
    grblhal_controller: GrblHalController,
    grblhal_hil_config: GrblHalHILConfig,
) -> Iterator[GrblHalController]:
    """Yield a homed :class:`GrblHalController` for opt-in physical motion tests.

    Skips unless ``[grblhal].allow_motion = true`` is explicitly enabled.
    Restores the original active WCS and test-WCS offset in ``finally``.

    Args:
        grblhal_controller: Connected controller instance.
        grblhal_hil_config: Configured physical grblHAL test parameters.

    Yields:
        GrblHalController: Connected, unlocked, and homed controller instance.
    """
    if not grblhal_hil_config.allow_motion:
        pytest.skip(
            "grblHAL physical motion HIL tests disabled. Set "
            "FAULTSMITH_HIL_GRBLHAL_ALLOW_MOTION=1 or [grblhal].allow_motion = true "
            "in .hil.toml."
        )

    if grblhal_controller.state == StageState.ALARM:
        grblhal_controller.unlock_alarm()

    original_active_cs = grblhal_controller.active_coordinate_system
    test_wcs = grblhal_hil_config.test_wcs
    original_test_wco = grblhal_controller.get_wcos()[test_wcs]

    try:
        grblhal_controller.home()
        yield grblhal_controller
    finally:
        grblhal_controller.clear_zones()
        if grblhal_controller.is_connected:
            if grblhal_controller.state == StageState.ALARM:
                grblhal_controller.unlock_alarm()
            if original_test_wco is not None:
                grblhal_controller.set_wco(
                    original_test_wco, coordinate_system=test_wcs
                )
            grblhal_controller.active_coordinate_system = original_active_cs


class TestGrblHalReadOnlyHIL:
    """Non-destructive HIL tests that never move the physical stage."""

    def test_connect_reads_settings_and_capabilities(
        self, grblhal_controller: GrblHalController
    ) -> None:
        """Verify ``connect()`` queries ``$$`` and populates valid capabilities.

        Args:
            grblhal_controller: Connected controller under test.
        """
        assert grblhal_controller.is_connected is True
        settings = grblhal_controller.settings
        assert settings is not None
        assert settings.reports_mpos is True
        caps = grblhal_controller.capabilities
        assert all(v > 0 for v in caps.max_travel)
        assert caps.max_travel == (
            settings.raw[130],
            settings.raw[131],
            settings.raw[132],
        )
        assert caps.workspace.min_bound == (0.0, 0.0, -caps.max_travel[2])
        assert caps.workspace.max_bound == (caps.max_travel[0], caps.max_travel[1], 0.0)
        assert caps.supported_number_of_wcs >= 6

    def test_status_parameters_and_parser_state(
        self, grblhal_controller: GrblHalController
    ) -> None:
        """Verify ``?``, ``$#``, and ``$G`` parse cleanly on real hardware.

        Args:
            grblhal_controller: Connected controller under test.
        """
        status = grblhal_controller.get_status()
        assert status.state
        assert status.mpos is not None
        assert len(status.mpos) == 3

        params = grblhal_controller.get_parameters()
        assert params.G54 is not None

        parser_state = grblhal_controller.get_parser_state()
        assert parser_state.coordinate_system is not None
        assert grblhal_controller.state in (
            StageState.IDLE,
            StageState.BUSY,
            StageState.ALARM,
        )

    def test_reconnect_preserves_wcs_offsets(
        self, grblhal_controller: GrblHalController
    ) -> None:
        """Verify disconnecting and reconnecting does not wipe WCS offsets.

        Args:
            grblhal_controller: Connected controller under test.
        """
        wcos_before = grblhal_controller.get_wcos()
        grblhal_controller.disconnect()
        grblhal_controller.connect()
        assert grblhal_controller.get_wcos() == wcos_before


class TestGrblHalMotionHIL:
    """Opt-in HIL tests verifying homing, motion, WCS, Z-hop, and safety zones."""

    def test_homing_and_small_absolute_relative_moves(
        self, grblhal_motion_controller: GrblHalController
    ) -> None:
        """Verify homing, absolute move, and relative move within safe travel.

        Args:
            grblhal_motion_controller: Homed controller under test.
        """
        ctrl = grblhal_motion_controller
        assert ctrl.is_homed is True
        assert ctrl.state == StageState.IDLE
        assert ctrl.get_mpos() == pytest.approx((0.0, 0.0, 0.0), abs=0.05)

        max_x, max_y, max_z = ctrl.capabilities.max_travel
        dx = min(5.0, max_x * 0.25)
        dy = min(5.0, max_y * 0.25)
        dz = -min(2.0, max_z * 0.25)

        ctrl.active_coordinate_system = 0
        ctrl.move((dx, dy, dz), absolute=True)
        assert ctrl.get_mpos() == pytest.approx((dx, dy, dz), abs=0.05)

        ctrl.move((2.0, -2.0, 1.0), absolute=False)
        assert ctrl.get_mpos() == pytest.approx(
            (dx + 2.0, dy - 2.0, dz + 1.0), abs=0.05
        )

    def test_wcs_touch_off_and_z_hop_with_nonzero_z_offset(
        self,
        grblhal_motion_controller: GrblHalController,
        grblhal_hil_config: GrblHalHILConfig,
    ) -> None:
        """Verify ``set_wpos`` and Z-hop return Z accurately with a WCS Z offset.

        Args:
            grblhal_motion_controller: Homed controller under test.
            grblhal_hil_config: Configured physical grblHAL test parameters.
        """
        ctrl = grblhal_motion_controller
        test_wcs = grblhal_hil_config.test_wcs
        max_x, max_y, max_z = ctrl.capabilities.max_travel
        base_x = min(5.0, max_x * 0.25)
        base_y = min(5.0, max_y * 0.25)
        base_z = -min(4.0, max_z * 0.25)
        hop_z = -min(1.0, max_z * 0.1)

        ctrl.active_coordinate_system = 0
        ctrl.move((base_x, base_y, base_z), absolute=True)

        ctrl.active_coordinate_system = test_wcs
        ctrl.set_wpos((0.0, 0.0, 0.0), coordinate_system=test_wcs)
        assert ctrl.get_wpos() == pytest.approx((0.0, 0.0, 0.0), abs=0.05)

        # Move X with Z-hop while Z=None: Z must return to base_z, not plunge.
        ctrl.move((3.0, None, None), absolute=True, z_hop=True, z_hop_height=hop_z)
        assert ctrl.get_mpos() == pytest.approx(
            (base_x + 3.0, base_y, base_z), abs=0.05
        )

    def test_safety_zone_blocks_without_physical_motion(
        self, grblhal_motion_controller: GrblHalController
    ) -> None:
        """Verify safety-zone rejection leaves the physical stage unmoved.

        Args:
            grblhal_motion_controller: Homed controller under test.
        """
        ctrl = grblhal_motion_controller
        ctrl.active_coordinate_system = 0
        ctrl.move((2.0, 2.0, -1.0), absolute=True)
        before = ctrl.get_mpos()

        ctrl.add_unsafe_zone((4.0, 0.0, -10.0), (12.0, 10.0, 0.0))
        with pytest.raises(SafetyZoneError):
            ctrl.move((8.0, 2.0, -1.0), axis_sequence=("y", "x", "z"))
        assert ctrl.get_mpos() == pytest.approx(before, abs=0.05)

    def test_soft_limits_match_z_axis_sign_convention(
        self, grblhal_motion_controller: GrblHalController
    ) -> None:
        """Verify driver and hardware soft limits (``$20=1``) reject Z above ``0.0``.

        ``move()`` rejects the target before sending any G-code, so the
        firmware limit is exercised with raw G-code that bypasses the driver.

        Args:
            grblhal_motion_controller: Homed controller under test.
        """
        ctrl = grblhal_motion_controller
        settings = ctrl.settings
        if settings is None or settings.raw.get(20) != 1.0:
            pytest.skip("Soft limits ($20=1) are not enabled on this controller.")

        ctrl.active_coordinate_system = 0
        with pytest.raises(OutOfTravelError):
            ctrl.move((None, None, 1.0), absolute=True)
        assert ctrl.state != StageState.ALARM

        try:
            with pytest.raises(AlarmError, match="exceeds machine travel"):
                ctrl.send_gcode("G53 G1 Z1.0 F500")
        finally:
            if ctrl.state == StageState.ALARM:
                ctrl.unlock_alarm(soft_reset=True)
                ctrl.home()

    def test_feed_hold_resume_and_reset_wco_behavior(
        self,
        grblhal_motion_controller: GrblHalController,
        grblhal_hil_config: GrblHalHILConfig,
    ) -> None:
        """Verify feed hold/resume, ``reset(clear_wcos=False)``, and default reset.

        Saves and restores all WCS offsets in ``finally`` so existing lab
        offsets are never lost.

        Args:
            grblhal_motion_controller: Homed controller under test.
            grblhal_hil_config: Configured physical grblHAL test parameters.
        """
        ctrl = grblhal_motion_controller
        test_wcs = grblhal_hil_config.test_wcs
        original_wcos = ctrl.get_wcos()

        try:
            ctrl.set_wco((1.5, 2.5, -0.5), coordinate_system=test_wcs)

            ctrl.feed_hold()
            ctrl.resume()
            ctrl.wait_until_idle()

            # Opt-out reset preserves WCS offsets.
            ctrl.reset(clear_wcos=False, unlock_alarm=True)
            assert ctrl.get_wcos()[test_wcs] == pytest.approx(
                (1.5, 2.5, -0.5), abs=0.05
            )

            # Default reset() unlocks any alarm, zeroes all WCSs, and selects WCS 1.
            ctrl.reset()
            assert ctrl.state == StageState.IDLE
            assert ctrl.active_coordinate_system == 1
            assert ctrl.get_wcos()[test_wcs] == pytest.approx((0.0, 0.0, 0.0), abs=0.05)
        finally:
            if ctrl.state == StageState.ALARM:
                ctrl.unlock_alarm()
            for wcs_idx in range(1, len(original_wcos)):
                orig = original_wcos[wcs_idx]
                if orig is not None:
                    ctrl.set_wco(orig, coordinate_system=wcs_idx)
