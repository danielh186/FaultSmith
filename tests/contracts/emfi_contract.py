# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable contract tests for EMFI injector implementations."""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from faultsmith.drivers.fault_injectors.emfi import (
    EMFIInjector,
    EMFIInjectorCapabilities,
    PulsePolarity,
    PulsePolarityMixin,
)


class EMFIInjectorContractTests:
    """Compliance suite that every :class:`EMFIInjector` implementation must satisfy.

    Subclasses must provide an ``emfi_injector`` pytest fixture returning a
    ready :class:`EMFIInjector` instance.
    """

    def test_capabilities_is_frozen_and_read_only(
        self, emfi_injector: EMFIInjector
    ) -> None:
        """Verify ``capabilities`` returns a valid, frozen, read-only dataclass.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        caps = emfi_injector.capabilities
        assert isinstance(caps, EMFIInjectorCapabilities)
        assert 0 <= caps.min_voltage < caps.max_voltage
        assert len(caps.supported_polarities) >= 1

        target_caps: Any = caps
        with pytest.raises(FrozenInstanceError):
            target_caps.max_voltage = 9999.0

        target: Any = emfi_injector
        with pytest.raises(AttributeError):
            target.capabilities = caps

    def test_is_armed_is_read_only(self, emfi_injector: EMFIInjector) -> None:
        """Verify ``is_armed`` cannot be assigned directly.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        target: Any = emfi_injector
        with pytest.raises(AttributeError):
            target.is_armed = True

    def test_pulse_polarity_is_valid_and_supported(
        self, emfi_injector: EMFIInjector
    ) -> None:
        """Verify ``pulse_polarity`` is a supported :class:`PulsePolarity` member.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        polarity = emfi_injector.pulse_polarity
        assert isinstance(polarity, PulsePolarity)
        assert polarity in emfi_injector.capabilities.supported_polarities

    def test_set_and_get_voltage_within_range(
        self, emfi_injector: EMFIInjector
    ) -> None:
        """Verify setting voltage to two distinct valid values persists.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        caps = emfi_injector.capabilities
        span = caps.max_voltage - caps.min_voltage
        low_target = caps.min_voltage + span * 0.25
        high_target = caps.min_voltage + span * 0.75
        if caps.voltage_step is not None:
            step = caps.voltage_step
            low_target = (
                caps.min_voltage + round((low_target - caps.min_voltage) / step) * step
            )
            high_target = (
                caps.min_voltage + round((high_target - caps.min_voltage) / step) * step
            )
            low_target = min(max(low_target, caps.min_voltage), caps.max_voltage)
            high_target = min(max(high_target, caps.min_voltage), caps.max_voltage)

        emfi_injector.voltage = low_target
        assert emfi_injector.voltage == pytest.approx(low_target)

        emfi_injector.voltage = high_target
        assert emfi_injector.voltage == pytest.approx(high_target)

    def test_out_of_range_and_non_finite_voltage_raises(
        self, emfi_injector: EMFIInjector
    ) -> None:
        """Verify out-of-range or non-finite voltages raise ``ValueError``.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        caps = emfi_injector.capabilities
        for bad_voltage in (
            caps.min_voltage - 1.0,
            caps.max_voltage + 100.0,
            math.nan,
            math.inf,
            -math.inf,
        ):
            with pytest.raises(ValueError):
                emfi_injector.voltage = bad_voltage

    @pytest.mark.parametrize("bad_value", [True, False, "100", None])
    def test_invalid_voltage_type_raises(
        self, emfi_injector: EMFIInjector, bad_value: Any
    ) -> None:
        """Verify non-numeric or boolean voltage values raise ``TypeError``.

        Args:
            emfi_injector: EMFI injector instance under test.
            bad_value: Invalid value to assign.
        """
        target: Any = emfi_injector
        with pytest.raises(TypeError):
            target.voltage = bad_value

    def test_arm_and_disarm_transitions(self, emfi_injector: EMFIInjector) -> None:
        """Verify arming and disarming toggle ``is_armed`` cleanly and safely.

        Args:
            emfi_injector: EMFI injector instance under test.
        """
        emfi_injector.disarm()
        assert emfi_injector.is_armed is False

        # Disarming when already disarmed must be idempotent.
        emfi_injector.disarm()
        assert emfi_injector.is_armed is False

        emfi_injector.arm()
        assert emfi_injector.is_armed is True

        emfi_injector.disarm()
        assert emfi_injector.is_armed is False


class PulsePolarityContractTests:
    """Compliance suite for injectors implementing :class:`PulsePolarityMixin`.

    Subclasses must provide an ``emfi_injector`` fixture returning a
    :class:`PulsePolarityMixin` instance.
    """

    def test_set_and_get_pulse_polarity(
        self, emfi_injector: PulsePolarityMixin
    ) -> None:
        """Verify setting every supported polarity persists.

        Args:
            emfi_injector: Configurable-polarity EMFI injector under test.
        """
        for polarity in emfi_injector.capabilities.supported_polarities:
            emfi_injector.pulse_polarity = polarity
            assert emfi_injector.pulse_polarity is polarity

    @pytest.mark.parametrize("bad_polarity", [0, 1, "positive", "negative", None])
    def test_invalid_pulse_polarity_raises(
        self, emfi_injector: PulsePolarityMixin, bad_polarity: Any
    ) -> None:
        """Verify assigning non-``PulsePolarity`` values raises ``TypeError``.

        Args:
            emfi_injector: Configurable-polarity EMFI injector under test.
            bad_polarity: Invalid polarity value to assign.
        """
        target: Any = emfi_injector
        with pytest.raises(TypeError):
            target.pulse_polarity = bad_polarity
