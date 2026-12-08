# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for the Langer BPS 204 EMFI device."""

import pytest

from faultsmith.devices.langer_bps_204 import LangerBPS204
from faultsmith.drivers.signal_generation import trigger_modes
from tests.contracts.emfi_contract import EMFIInjectorContract


@pytest.mark.langer_bps204
class TestLangerBPS204HIL(EMFIInjectorContract):
    """HIL compliance and device tests for :class:`LangerBPS204`."""

    @pytest.fixture
    def emfi_injector(self, langer_bps204: LangerBPS204) -> LangerBPS204:
        """Bind the ``langer_bps204`` HIL fixture to the EMFI contract suite.

        Args:
            langer_bps204: Connected Langer BPS 204 fixture.

        Returns:
            Connected :class:`LangerBPS204` instance.
        """
        return langer_bps204

    def test_device_metadata_readable(self, langer_bps204: LangerBPS204) -> None:
        """Verify device, firmware, and hardware metadata can be queried.

        Args:
            langer_bps204: Connected Langer BPS 204 fixture.
        """
        assert langer_bps204.is_connected
        assert langer_bps204._get_device_id() is not None
        assert langer_bps204._get_firmware_id() is not None
        assert langer_bps204._get_hardware_id() is not None

    def test_pulse_polarity_toggle(self, langer_bps204: LangerBPS204) -> None:
        """Verify pulse polarity can be toggled between 0 and 1.

        Args:
            langer_bps204: Connected Langer BPS 204 fixture.
        """
        langer_bps204.pulse_polarity = 0
        assert langer_bps204.pulse_polarity == 0
        langer_bps204.pulse_polarity = 1
        assert langer_bps204.pulse_polarity == 1

    def test_trigger_mode_switching(self, langer_bps204: LangerBPS204) -> None:
        """Verify switching between EdgeTrigger and Continuous trigger modes.

        Args:
            langer_bps204: Connected Langer BPS 204 fixture.
        """
        langer_bps204.disarm()

        langer_bps204.pulsegen.trigger_mode = trigger_modes.EdgeTrigger(slope="rising")  # ty: ignore[invalid-assignment]
        assert isinstance(
            langer_bps204.pulsegen.trigger_mode, trigger_modes.EdgeTrigger
        )

        langer_bps204.pulsegen.trigger_mode = trigger_modes.Continuous(frequency=10.0)  # ty: ignore[invalid-assignment]
        assert isinstance(langer_bps204.pulsegen.trigger_mode, trigger_modes.Continuous)
