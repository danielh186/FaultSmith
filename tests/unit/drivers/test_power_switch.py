# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.power.power_switch`."""

from __future__ import annotations

import math
from typing import Any, override
from unittest.mock import patch

import pytest

from faultsmith.drivers.power.power_switch import (
    GuardedPowerSwitch,
    PowerControlError,
    PowerSwitch,
)
from tests.contracts.power_switch_contract import PowerSwitchContractTests


class _FakePowerSwitch(PowerSwitch):
    """In-memory :class:`PowerSwitch` recording calls for testing."""

    def __init__(self, *, initial: bool | None = True) -> None:
        self._state: bool | None = initial
        self.events: list[str] = []

    @override
    def power_on(self) -> None:
        self.events.append("on")
        if self._state is not None:
            self._state = True

    @override
    def power_off(self) -> None:
        self.events.append("off")
        if self._state is not None:
            self._state = False

    @property
    @override
    def is_powered(self) -> bool | None:
        return self._state


class TestPowerSwitchContract(PowerSwitchContractTests):
    """Verify the fake switch passes the shared :class:`PowerSwitch` contract."""

    @pytest.fixture
    def power_switch(self) -> PowerSwitch:
        """Return a fresh fake power switch."""
        return _FakePowerSwitch()


class TestWriteOnlyPowerSwitchContract(PowerSwitchContractTests):
    """Verify the contract suite works for switches without state readback."""

    supports_state_readback = False

    @pytest.fixture
    def power_switch(self) -> PowerSwitch:
        """Return a fake switch whose ``is_powered`` returns ``None``."""
        return _FakePowerSwitch(initial=None)


class TestGuardedPowerSwitchContract(PowerSwitchContractTests):
    """Verify :class:`GuardedPowerSwitch` satisfies the power switch contract."""

    @pytest.fixture
    def power_switch(self) -> PowerSwitch:
        """Return a guarded wrapper around a fresh fake power switch."""
        return GuardedPowerSwitch(_FakePowerSwitch())


class TestGuardedPowerSwitchBehavior:
    """Tests for :class:`GuardedPowerSwitch` hook ordering and fail-safe aborts."""

    def test_hooks_run_in_order_for_off_on_and_cycle(self) -> None:
        """Verify before/after hooks bracket switch operations in order."""
        inner = _FakePowerSwitch()
        guarded = GuardedPowerSwitch(
            inner,
            before_off=lambda: inner.events.append("before_off"),
            after_off=lambda: inner.events.append("after_off"),
            before_on=lambda: inner.events.append("before_on"),
            after_on=lambda: inner.events.append("after_on"),
        )
        assert guarded.wrapped is inner

        guarded.power_cycle(delay=0.0)
        assert inner.events == [
            "before_off",
            "off",
            "after_off",
            "before_on",
            "on",
            "after_on",
        ]

    def test_before_off_failure_aborts_power_off(self) -> None:
        """Verify an error in ``before_off`` prevents calling ``power_off``."""
        inner = _FakePowerSwitch()

        def fail_disarm() -> None:
            inner.events.append("disarm_failed")
            raise RuntimeError("disarm failed")

        guarded = GuardedPowerSwitch(
            inner,
            before_off=fail_disarm,
            after_off=lambda: inner.events.append("after_off"),
        )
        with pytest.raises(RuntimeError, match="disarm failed"):
            guarded.power_off()

        assert inner.events == ["disarm_failed"]
        assert inner.is_powered is True

    def test_before_on_failure_aborts_power_on(self) -> None:
        """Verify an error in ``before_on`` prevents calling ``power_on``."""
        inner = _FakePowerSwitch(initial=False)

        def fail_interlock() -> None:
            inner.events.append("interlock_open")
            raise RuntimeError("interlock open")

        guarded = GuardedPowerSwitch(
            inner,
            before_on=fail_interlock,
            after_on=lambda: inner.events.append("after_on"),
        )
        with pytest.raises(RuntimeError, match="interlock open"):
            guarded.power_on()

        assert inner.events == ["interlock_open"]
        assert inner.is_powered is False


class TestPowerSwitchBehavior:
    """Tests for :class:`PowerSwitch` ABC rules and default implementations."""

    def test_power_control_error_subclasses_oserror(self) -> None:
        """Verify :class:`PowerControlError` derives from :class:`OSError`."""
        assert issubclass(PowerControlError, OSError)

    def test_cannot_instantiate_abstract_base(self) -> None:
        """Verify :class:`PowerSwitch` cannot be instantiated directly."""
        power_switch_cls: Any = PowerSwitch
        with pytest.raises(TypeError):
            power_switch_cls()

    def test_power_cycle_sleeps_between_off_and_on(self) -> None:
        """Verify ``power_cycle`` turns off, sleeps, then turns on in order."""
        switch = _FakePowerSwitch()
        recorded_sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            recorded_sleeps.append(seconds)
            switch.events.append(f"sleep:{seconds}")

        with patch("faultsmith.drivers.power.power_switch.time.sleep", fake_sleep):
            switch.power_cycle(delay=2.5)

        assert recorded_sleeps == [2.5]
        assert switch.events == ["off", "sleep:2.5", "on"]

    def test_power_cycle_zero_delay_skips_sleep(self) -> None:
        """Verify ``power_cycle(delay=0)`` does not call ``time.sleep``."""
        switch = _FakePowerSwitch()
        with patch("faultsmith.drivers.power.power_switch.time.sleep") as mock_sleep:
            switch.power_cycle(delay=0.0)

        mock_sleep.assert_not_called()
        assert switch.events == ["off", "on"]

    @pytest.mark.parametrize("bad_delay", [-0.5, math.nan, math.inf])
    def test_power_cycle_invalid_delay_does_not_touch_hardware(
        self, bad_delay: float
    ) -> None:
        """Verify invalid delays raise before calling ``power_off``."""
        switch = _FakePowerSwitch()
        with pytest.raises(ValueError, match="delay"):
            switch.power_cycle(delay=bad_delay)
        assert switch.events == []
