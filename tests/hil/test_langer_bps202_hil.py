# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for the Langer BPS 202 EMFI device."""

import pytest

from faultsmith.devices.langer_bps_202 import LangerBPS202
from tests.contracts.emfi_contract import EMFIInjectorContract


@pytest.mark.langer_bps202
class TestLangerBPS202HIL(EMFIInjectorContract):
    """HIL compliance and device info tests for :class:`LangerBPS202`."""

    @pytest.fixture
    def emfi_injector(self, langer_bps202: LangerBPS202) -> LangerBPS202:
        """Bind the ``langer_bps202`` HIL fixture to the EMFI contract suite.

        Args:
            langer_bps202: Connected Langer BPS 202 fixture.

        Returns:
            Connected :class:`LangerBPS202` instance.
        """
        return langer_bps202

    def test_device_metadata_readable(self, langer_bps202: LangerBPS202) -> None:
        """Verify firmware, hardware, and device ID queries succeed.

        Args:
            langer_bps202: Connected Langer BPS 202 fixture.
        """
        assert langer_bps202.is_connected
        assert langer_bps202._get_device_id() is not None
        assert langer_bps202._get_firmware_id() is not None
        assert langer_bps202._get_hardware_id() is not None

    def test_pulse_polarity_toggle(self, langer_bps202: LangerBPS202) -> None:
        """Verify pulse polarity can be toggled between 0 and 1.

        Args:
            langer_bps202: Connected Langer BPS 202 fixture.
        """
        langer_bps202.pulse_polarity = 0
        assert langer_bps202.pulse_polarity == 0
        langer_bps202.pulse_polarity = 1
        assert langer_bps202.pulse_polarity == 1
