# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.fault_injectors.emfi`."""

from __future__ import annotations

import math
from typing import Any, override

import pytest

from faultsmith.drivers.fault_injectors import (
    EMFIInjector,
    EMFIInjectorCapabilities,
    PulsePolarity,
    PulsePolarityMixin,
)
from tests.contracts.emfi_contract import (
    EMFIInjectorContractTests,
    PulsePolarityContractTests,
)


class _BasicFakeEMFI(EMFIInjector):
    """Minimal concrete EMFI injector with fixed positive polarity."""

    def __init__(self) -> None:
        self._armed = False
        self._voltage = 100.0
        self.set_calls: list[float] = []

    @override
    def arm(self) -> None:
        self._armed = True

    @override
    def disarm(self) -> None:
        self._armed = False

    @property
    @override
    def is_armed(self) -> bool:
        return self._armed

    @property
    @override
    def capabilities(self) -> EMFIInjectorCapabilities:
        return EMFIInjectorCapabilities(
            min_voltage=50.0,
            max_voltage=500.0,
            supported_polarities=(PulsePolarity.POSITIVE,),
        )

    @override
    def _get_voltage(self) -> float:
        return self._voltage

    @override
    def _set_voltage(self, value: float) -> None:
        self.set_calls.append(value)
        self._voltage = value

    @property
    @override
    def pulse_polarity(self) -> PulsePolarity:
        return PulsePolarity.POSITIVE


class _PolarityFakeEMFI(PulsePolarityMixin, _BasicFakeEMFI):
    """Concrete EMFI injector supporting configurable pulse polarity."""

    def __init__(
        self,
        *,
        supported_polarities: tuple[PulsePolarity, ...] = (
            PulsePolarity.POSITIVE,
            PulsePolarity.NEGATIVE,
        ),
    ) -> None:
        super().__init__()
        self._supported_polarities = supported_polarities
        self._polarity = supported_polarities[0]

    @property
    @override
    def capabilities(self) -> EMFIInjectorCapabilities:
        return EMFIInjectorCapabilities(
            min_voltage=50.0,
            max_voltage=500.0,
            supported_polarities=self._supported_polarities,
        )

    @override
    def _get_pulse_polarity(self) -> PulsePolarity:
        return self._polarity

    @override
    def _set_pulse_polarity(self, value: PulsePolarity) -> None:
        self._polarity = value


class TestBasicFakeEMFIContract(EMFIInjectorContractTests):
    """Run the EMFI contract suite against a basic fixed-polarity fake."""

    @pytest.fixture
    def emfi_injector(self) -> _BasicFakeEMFI:
        """Return a fresh fixed-polarity fake EMFI injector."""
        return _BasicFakeEMFI()

    def test_fixed_pulse_polarity_is_read_only(
        self, emfi_injector: _BasicFakeEMFI
    ) -> None:
        """Verify fixed-polarity injectors reject polarity assignment."""
        target: Any = emfi_injector
        with pytest.raises(AttributeError):
            target.pulse_polarity = PulsePolarity.NEGATIVE

    def test_voltage_validation_blocks_hardware_write(
        self, emfi_injector: _BasicFakeEMFI
    ) -> None:
        """Verify invalid voltages never reach ``_set_voltage``."""
        with pytest.raises(ValueError, match="outside valid range"):
            emfi_injector.voltage = 600.0
        assert emfi_injector.set_calls == []

    def test_integer_voltage_coerced_to_float(
        self, emfi_injector: _BasicFakeEMFI
    ) -> None:
        """Verify integer voltage arguments are accepted and passed as float."""
        emfi_injector.voltage = 250
        assert emfi_injector.set_calls == [250.0]
        assert isinstance(emfi_injector.set_calls[0], float)

    def test_boundary_voltages_are_inclusive(
        self, emfi_injector: _BasicFakeEMFI
    ) -> None:
        """Verify exact ``capabilities`` voltage endpoints are accepted."""
        caps = emfi_injector.capabilities
        emfi_injector.voltage = caps.min_voltage
        assert emfi_injector.voltage == caps.min_voltage
        emfi_injector.voltage = caps.max_voltage
        assert emfi_injector.voltage == caps.max_voltage


class TestPolarityFakeEMFIContract(
    EMFIInjectorContractTests, PulsePolarityContractTests
):
    """Run EMFI and polarity contract suites against a configurable fake."""

    @pytest.fixture
    def emfi_injector(self) -> _PolarityFakeEMFI:
        """Return a fresh configurable-polarity fake EMFI injector."""
        return _PolarityFakeEMFI()

    def test_unsupported_polarity_raises_value_error(self) -> None:
        """Verify assigning an unsupported polarity raises ``ValueError``."""
        injector = _PolarityFakeEMFI(supported_polarities=(PulsePolarity.POSITIVE,))
        with pytest.raises(ValueError, match="not supported"):
            injector.pulse_polarity = PulsePolarity.NEGATIVE


class TestEMFIInjectorCapabilities:
    """Validation tests for :class:`EMFIInjectorCapabilities`."""

    def test_valid_and_hashable(self) -> None:
        """Verify valid capabilities are frozen and hashable."""
        caps = EMFIInjectorCapabilities(
            min_voltage=0.0, max_voltage=500.0, voltage_step=1.0
        )
        assert caps.supported_polarities == (PulsePolarity.POSITIVE,)
        assert caps.voltage_step == 1.0
        assert hash(caps) == hash(
            EMFIInjectorCapabilities(
                min_voltage=0.0, max_voltage=500.0, voltage_step=1.0
            )
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"min_voltage": -1.0, "max_voltage": 100.0},
            {"min_voltage": 0.0, "max_voltage": math.inf},
            {"min_voltage": math.nan, "max_voltage": 100.0},
            {"min_voltage": 100.0, "max_voltage": 100.0},
            {"min_voltage": 200.0, "max_voltage": 100.0},
            {"min_voltage": 0.0, "max_voltage": 100.0, "supported_polarities": ()},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": 0.0},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": -1.0},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": math.nan},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": math.inf},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": 150.0},
        ],
    )
    def test_invalid_capability_values_raise(self, kwargs: dict[str, Any]) -> None:
        """Verify invalid bounds, step, or empty polarities raise ``ValueError``."""
        with pytest.raises(ValueError):
            EMFIInjectorCapabilities(**kwargs)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"min_voltage": True, "max_voltage": 100.0},
            {"min_voltage": 0.0, "max_voltage": "100"},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": True},
            {"min_voltage": 0.0, "max_voltage": 100.0, "voltage_step": "1.0"},
            {
                "min_voltage": 0.0,
                "max_voltage": 100.0,
                "supported_polarities": [PulsePolarity.POSITIVE],
            },
            {
                "min_voltage": 0.0,
                "max_voltage": 100.0,
                "supported_polarities": ("positive",),
            },
        ],
    )
    def test_invalid_capability_types_raise(self, kwargs: dict[str, Any]) -> None:
        """Verify wrong types in capability fields raise ``TypeError``."""
        with pytest.raises(TypeError):
            EMFIInjectorCapabilities(**kwargs)


def test_pulse_polarity_enum_values() -> None:
    """Verify :class:`PulsePolarity` exposes readable string values."""
    assert PulsePolarity.POSITIVE == "positive"
    assert PulsePolarity.NEGATIVE == "negative"
    assert list(PulsePolarity) == [PulsePolarity.POSITIVE, PulsePolarity.NEGATIVE]
