# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for the ChipSHOUTER EMFI device."""

import pytest

from faultsmith.devices.chipshouter import ChipShouter
from tests.contracts.emfi_contract import EMFIInjectorContract


@pytest.mark.chipshouter
class TestChipShouterHIL(EMFIInjectorContract):
    """HIL compliance and device tests for :class:`ChipShouter`."""

    @pytest.fixture
    def emfi_injector(self, chipshouter: ChipShouter) -> ChipShouter:
        """Bind the ``chipshouter`` HIL fixture to the EMFI contract suite.

        Args:
            chipshouter: Connected ChipSHOUTER fixture.

        Returns:
            Connected :class:`ChipShouter` instance.
        """
        return chipshouter

    def test_is_connected(self, chipshouter: ChipShouter) -> None:
        """Verify the device reports a connected state.

        Args:
            chipshouter: Connected ChipSHOUTER fixture.
        """
        assert chipshouter.is_connected
