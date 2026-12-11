# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable pytest contract tests for :class:`~faultsmith.drivers.power.PowerSwitch`."""

from __future__ import annotations

import math
from typing import Any

import pytest

from faultsmith.drivers.power.power_switch import PowerSwitch


class PowerSwitchContractTests:
    """Contract suite that every :class:`PowerSwitch` implementation must satisfy.

    Subclasses must provide a ``power_switch`` pytest fixture returning a
    :class:`PowerSwitch` instance. Set :attr:`supports_state_readback` to
    ``False`` for write-only switches whose :attr:`~PowerSwitch.is_powered`
    returns ``None``.
    """

    #: Whether ``power_switch.is_powered`` returns ``bool`` (not ``None``).
    supports_state_readback: bool = True

    def test_power_off_and_on(self, power_switch: PowerSwitch) -> None:
        """Verify ``power_off`` and ``power_on`` toggle power state.

        Args:
            power_switch: Power switch instance under test.
        """
        power_switch.power_off()
        if self.supports_state_readback:
            assert power_switch.is_powered is False
        else:
            assert power_switch.is_powered is None

        power_switch.power_on()
        if self.supports_state_readback:
            assert power_switch.is_powered is True
        else:
            assert power_switch.is_powered is None

    def test_is_powered_is_read_only(self, power_switch: PowerSwitch) -> None:
        """Verify ``is_powered`` cannot be mutated via attribute assignment.

        Args:
            power_switch: Power switch instance under test.
        """
        target: Any = power_switch
        with pytest.raises(AttributeError):
            target.is_powered = False

    def test_power_cycle_leaves_power_on(self, power_switch: PowerSwitch) -> None:
        """Verify ``power_cycle(delay=0)`` completes with power turned back on.

        Args:
            power_switch: Power switch instance under test.
        """
        power_switch.power_cycle(delay=0.0)
        if self.supports_state_readback:
            assert power_switch.is_powered is True

    @pytest.mark.parametrize("bad_delay", [-1.0, -0.001, math.nan, math.inf, -math.inf])
    def test_power_cycle_rejects_invalid_delay(
        self, power_switch: PowerSwitch, bad_delay: float
    ) -> None:
        """Verify ``power_cycle`` rejects negative or non-finite delays.

        Args:
            power_switch: Power switch instance under test.
            bad_delay: Invalid delay value to test.
        """
        with pytest.raises(ValueError, match="delay"):
            power_switch.power_cycle(delay=bad_delay)
