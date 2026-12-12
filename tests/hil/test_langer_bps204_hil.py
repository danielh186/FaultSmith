# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for the Langer BPS 204 EMFI device."""

from __future__ import annotations

import logging

import pytest

from faultsmith.devices.langer_bps204 import (
    BPS204PulseGenerator,
    BPS204State,
    BPSDoubleTrigger,
    LangerBPS204,
    ProbeTriggerDual,
    ProbeTriggerSingle,
)
from faultsmith.drivers.signal_generation import (
    Continuous,
    EdgeTrigger,
    RisingEdgeTrigger,
)
from tests.contracts.emfi_contract import (
    EMFIInjectorContractTests,
    PulsePolarityContractTests,
)
from tests.contracts.pulse_generator_contract import (
    MultiplePulsesContractTests,
    PulseGeneratorContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
)


@pytest.mark.langer_bps204
class TestLangerBPS204HIL(EMFIInjectorContractTests, PulsePolarityContractTests):
    """HIL compliance, metadata, and lifecycle tests for :class:`LangerBPS204`."""

    @pytest.fixture
    def emfi_injector(self, langer_bps204: LangerBPS204) -> LangerBPS204:
        """Bind the connected ``langer_bps204`` HIL fixture to EMFI contracts.

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.

        Returns:
            Connected :class:`LangerBPS204` instance.
        """
        return langer_bps204

    def test_device_and_probe_metadata_readable(
        self, langer_bps204: LangerBPS204
    ) -> None:
        """Verify device, firmware, hardware, and probe metadata are readable.

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.
        """
        assert langer_bps204.is_connected
        assert langer_bps204.id != ""

        dev_info = langer_bps204.device_info
        assert dev_info.serial > 0
        assert dev_info.device_id >= 0
        assert dev_info.firmware_id >= 0
        assert dev_info.hardware_id >= 0

        probe_info = langer_bps204.probe_info
        assert probe_info.device_id >= 0
        assert probe_info.firmware_id >= 0
        assert probe_info.serial >= 0

        assert isinstance(langer_bps204.state, BPS204State)

    def test_main_trigger_delay_bounds_match_capabilities(
        self, langer_bps204: LangerBPS204
    ) -> None:
        """Verify advertised trigger delay limits match the unit's step bounds.

        Logs the raw step bounds and their nanosecond values at INFO level
        (visible with ``-o log_cli=true``) so they can be compared with the
        unit's product-specific data sheet (typ. 100--420 ns at 0.7 ns per
        step).

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.
        """
        min_steps, max_steps = langer_bps204._get_main_trigger_delay_step_bounds()
        caps = langer_bps204.pulsegen.capabilities
        logging.getLogger(__name__).info(
            "BPS 204 main trigger delay: steps %d..%d, %.1f..%.1f ns",
            min_steps,
            max_steps,
            caps.min_trigger_delay,
            caps.max_trigger_delay,
        )
        assert 0 <= min_steps <= max_steps <= 510
        assert caps.min_trigger_delay == pytest.approx(
            LangerBPS204.MAIN_TRIGGER_DELAY_OFFSET_NS
            + min_steps * LangerBPS204.DELAY_STEP_NS
        )
        assert caps.max_trigger_delay == pytest.approx(
            LangerBPS204.MAIN_TRIGGER_DELAY_OFFSET_NS
            + max_steps * LangerBPS204.DELAY_STEP_NS
        )

    def test_disconnect_destroy_and_reconnect(
        self, langer_bps204: LangerBPS204
    ) -> None:
        """Verify ``disconnect()`` allows a clean reconnect in the same process.

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.
        """
        try:
            langer_bps204.disconnect()
            assert langer_bps204.is_connected is False
            langer_bps204.connect()
            assert langer_bps204.is_connected is True
        finally:
            if not langer_bps204.is_connected:
                langer_bps204.connect()


@pytest.mark.langer_bps204
class TestBPS204PulseGeneratorHIL(
    PulseGeneratorContractTests,
    MultiplePulsesContractTests,
    TriggerDelayContractTests,
    TriggerModeContractTests,
):
    """HIL compliance and mode-switching tests for :class:`BPS204PulseGenerator`."""

    @pytest.fixture
    def pulse_generator(self, langer_bps204: LangerBPS204) -> BPS204PulseGenerator:
        """Bind ``langer_bps204.pulsegen`` to pulse generator contract suites.

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.

        Returns:
            Connected :class:`BPS204PulseGenerator` instance.
        """
        return langer_bps204.pulsegen

    def test_trigger_mode_switching_all_modes(
        self, langer_bps204: LangerBPS204
    ) -> None:
        """Verify switching across all supported BPS 204 trigger modes.

        Args:
            langer_bps204: Connected :class:`LangerBPS204` HIL fixture.
        """
        pg = langer_bps204.pulsegen
        try:
            langer_bps204.disarm()

            pg.trigger_mode = EdgeTrigger(slope="rising")
            assert pg.trigger_mode == EdgeTrigger(slope="rising")

            pg.trigger_mode = RisingEdgeTrigger()
            assert pg.trigger_mode == EdgeTrigger(slope="rising")

            pg.trigger_mode = Continuous(frequency=10.0)
            readback = pg.trigger_mode
            assert isinstance(readback, Continuous)
            assert readback.frequency == pytest.approx(10.0, abs=0.5)

            pg.trigger_mode = BPSDoubleTrigger()
            assert pg.trigger_mode == BPSDoubleTrigger()

            pg.trigger_mode = ProbeTriggerSingle()
            assert pg.trigger_mode == ProbeTriggerSingle()

            pg.trigger_mode = ProbeTriggerDual()
            assert pg.trigger_mode == ProbeTriggerDual()
        finally:
            if langer_bps204.is_connected:
                langer_bps204.disarm()
                langer_bps204.reset()
