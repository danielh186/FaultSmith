# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for :class:`EMFI_Injector` implementations."""

import pytest

from faultsmith.drivers.fault_injectors.emfi import EMFI_Injector


class EMFIInjectorContract:
    """Compliance test mixin for any :class:`EMFI_Injector` device.

    Subclasses must provide an ``emfi_injector`` fixture yielding a connected
    :class:`EMFI_Injector` instance.
    """

    def test_voltage_range_is_valid(self, emfi_injector: EMFI_Injector) -> None:
        """Verify voltage_range returns a valid (min, max) tuple.

        Args:
            emfi_injector: Connected EMFI injector fixture.
        """
        v_min, v_max = emfi_injector.voltage_range
        assert isinstance(v_min, int)
        assert isinstance(v_max, int)
        assert 0 < v_min < v_max

    def test_set_and_get_voltage_within_range(
        self, emfi_injector: EMFI_Injector
    ) -> None:
        """Verify setting voltage to two distinct valid values persists.

        Args:
            emfi_injector: Connected EMFI injector fixture.
        """
        v_min, v_max = emfi_injector.voltage_range
        low_target = v_min + min(50, (v_max - v_min) // 4)
        high_target = v_min + min(150, (v_max - v_min) // 2)

        emfi_injector.voltage = low_target
        assert emfi_injector.voltage == low_target

        emfi_injector.voltage = high_target
        assert emfi_injector.voltage == high_target

    def test_arm_and_disarm_transitions(self, emfi_injector: EMFI_Injector) -> None:
        """Verify arming and disarming toggle ``is_armed`` cleanly.

        Args:
            emfi_injector: Connected EMFI injector fixture.
        """
        emfi_injector.disarm()
        assert not emfi_injector.is_armed

        emfi_injector.arm()
        assert emfi_injector.is_armed

        emfi_injector.disarm()
        assert not emfi_injector.is_armed

    def test_out_of_range_voltage_raises(self, emfi_injector: EMFI_Injector) -> None:
        """Verify setting voltage outside ``voltage_range`` raises an error.

        Args:
            emfi_injector: Connected EMFI injector fixture.
        """
        v_min, v_max = emfi_injector.voltage_range
        assert v_min > 0
        with pytest.raises((ValueError, Exception)):
            emfi_injector.voltage = v_max + 100
        with pytest.raises((ValueError, Exception)):
            emfi_injector.voltage = -1
