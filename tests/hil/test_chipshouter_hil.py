# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-Loop (HIL) tests for the ChipSHOUTER EMFI device."""

from __future__ import annotations

import logging
import math
import time
from typing import Any

import pytest

from faultsmith.devices.chipshouter import ChipShouter
from faultsmith.drivers.power import GuardedPowerSwitch
from faultsmith.log.testing import LogCapture
from tests.contracts.emfi_contract import EMFIInjectorContractTests
from tests.hil.conftest import ChipShouterHILConfig


def _break_serial_transport(device: ChipShouter) -> None:
    """Close the underlying pyserial handle to simulate a sudden serial drop.

    Leaves ``status() == True`` on the SDK client so :attr:`ChipShouter.is_connected`
    still reports connected and the next hardware call triggers automatic
    recovery instead of :class:`~faultsmith.core.errors.NotConnectedError`.

    Args:
        device: Connected :class:`ChipShouter` instance.
    """
    proxy = device._client
    if proxy is None:
        pytest.fail("ChipSHOUTER client is not initialized.")
    raw: Any = object.__getattribute__(proxy, "_target")

    # NewAE's ChipSHOUTER stores the pyserial ``Serial`` instance at
    # ``raw.com_api.s`` (ChipSHOUTER.com_api -> Connection.s).
    com_api = getattr(raw, "com_api", None)
    serial_handle = getattr(com_api, "s", None) if com_api is not None else None
    close_fn = getattr(serial_handle, "close", None)
    if callable(close_fn):
        close_fn()
        return

    pytest.fail(
        "Could not locate underlying serial handle (raw.com_api.s) on SDK client."
    )


def _cut_usb_power_unguarded(device: ChipShouter) -> None:
    """Cut power directly on the wrapped switch to simulate a USB brownout.

    Args:
        device: :class:`ChipShouter` instance with a :class:`GuardedPowerSwitch`.
    """
    power = device.power
    assert isinstance(power, GuardedPowerSwitch)
    power.wrapped.power_off()


@pytest.mark.chipshouter
class TestChipShouterHIL(EMFIInjectorContractTests):
    """HIL compliance, functional, recovery, and endurance tests for ChipSHOUTER."""

    @pytest.fixture
    def emfi_injector(self, chipshouter: ChipShouter) -> ChipShouter:
        """Bind the connected ``chipshouter`` HIL fixture to the EMFI contract suite.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.

        Returns:
            Connected :class:`ChipShouter` instance.
        """
        return chipshouter

    def test_is_connected(self, chipshouter: ChipShouter) -> None:
        """Verify the physical ChipSHOUTER reports a connected state.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        assert chipshouter.is_connected
        assert chipshouter.id != ""

    def test_temperatures_and_fault_status(self, chipshouter: ChipShouter) -> None:
        """Verify live thermal sensor readings and fault status are readable.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        temps = chipshouter.temperatures
        assert set(temps) == {"diode", "mosfet", "xformer"}
        for sensor, value in temps.items():
            assert math.isfinite(value), (
                f"{sensor} temperature is not finite: {value!r}"
            )
            assert -10.0 <= value <= 120.0, (
                f"{sensor} temperature out of plausible range: {value} C"
            )
        assert isinstance(chipshouter.has_faults, bool)

    def test_trigger_and_mute_configuration(self, chipshouter: ChipShouter) -> None:
        """Verify ``hwtrig_mode``, ``hwtrig_term``, and ``mute`` persist on hardware.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        try:
            chipshouter.hwtrig_mode = False
            assert chipshouter.hwtrig_mode is False
            chipshouter.hwtrig_mode = True
            assert chipshouter.hwtrig_mode is True

            chipshouter.hwtrig_term = True
            assert chipshouter.hwtrig_term is True
            chipshouter.hwtrig_term = False
            assert chipshouter.hwtrig_term is False

            chipshouter.mute = False
            assert chipshouter.mute is False
            chipshouter.mute = True
            assert chipshouter.mute is True
        finally:
            chipshouter.hwtrig_mode = True
            chipshouter.hwtrig_term = False
            chipshouter.mute = True

    def test_measured_voltage_and_wait_for_safe(self, chipshouter: ChipShouter) -> None:
        """Verify ``measured_voltage`` tracks setpoint when armed and safe check works.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        try:
            chipshouter.voltage = 200.0
            chipshouter.arm()
            assert chipshouter.is_armed is True
            assert chipshouter.measured_voltage == pytest.approx(200.0, abs=15.0)
            assert chipshouter.wait_for_safe(timeout=2.0) is True
        finally:
            if chipshouter.is_connected:
                chipshouter.disarm()

    def test_reset_restores_defaults(self, chipshouter: ChipShouter) -> None:
        """Verify ``reset()`` restores default voltage, trigger, mute, and disarm state.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        chipshouter.voltage = 250.0
        chipshouter.hwtrig_mode = False
        chipshouter.hwtrig_term = True
        chipshouter.mute = False

        chipshouter.reset()

        assert chipshouter.voltage == pytest.approx(float(ChipShouter.DEFAULT_VOLTAGE))
        assert chipshouter.is_armed is False
        assert chipshouter.hwtrig_mode is True
        assert chipshouter.hwtrig_term is False
        assert chipshouter.mute is True

    def test_recovery_from_dropped_serial_connection(
        self, chipshouter: ChipShouter
    ) -> None:
        """Verify a dropped serial link triggers recovery and restores pre-fault state.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
        """
        try:
            chipshouter.hwtrig_mode = False
            chipshouter.hwtrig_term = True
            chipshouter.mute = False
            chipshouter.voltage = 200.0
            chipshouter.arm()

            with LogCapture(
                logger_name="faultsmith.devices.chipshouter",
                level=logging.INFO,
            ) as logs:
                _break_serial_transport(chipshouter)
                chipshouter.voltage = 220.0

            assert chipshouter.is_connected
            assert chipshouter.voltage == pytest.approx(220.0)
            assert chipshouter.hwtrig_mode is False
            assert chipshouter.hwtrig_term is True
            assert chipshouter.mute is False
            assert chipshouter.is_armed is True
            assert any("succeeded after" in r.getMessage() for r in logs.records)
        finally:
            if chipshouter.is_connected:
                chipshouter.disarm()
                chipshouter.reset()

    def test_recovery_escalates_to_usb_power_cycle(
        self,
        chipshouter: ChipShouter,
        chipshouter_hil_config: ChipShouterHILConfig,
    ) -> None:
        """Verify USB brownout escalates recovery to ``power_cycle()`` and restores.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
            chipshouter_hil_config: Resolved :class:`ChipShouterHILConfig`.
        """
        if not chipshouter_hil_config.power_switching:
            pytest.skip(
                "ChipSHOUTER USB power-switching HIL test disabled. Set "
                "FAULTSMITH_HIL_CHIPSHOUTER_POWER_SWITCHING=true or "
                "[chipshouter].power_switching = true in .hil.toml."
            )

        try:
            chipshouter.hwtrig_mode = False
            chipshouter.mute = False
            chipshouter.voltage = 200.0

            with LogCapture(
                logger_name="faultsmith.devices.chipshouter",
                level=logging.INFO,
            ) as logs:
                _cut_usb_power_unguarded(chipshouter)
                time.sleep(0.5)
                chipshouter.voltage = 210.0

            assert chipshouter.is_connected
            assert chipshouter.voltage == pytest.approx(210.0)
            assert chipshouter.hwtrig_mode is False
            assert chipshouter.mute is False
            assert any(
                "escalating to power cycle" in r.getMessage() for r in logs.records
            )
            assert any("succeeded after" in r.getMessage() for r in logs.records)
        finally:
            if chipshouter.is_connected:
                chipshouter.disarm()
                chipshouter.reset()

    def test_endurance_pulse_soak_with_recovery(
        self,
        chipshouter: ChipShouter,
        chipshouter_hil_config: ChipShouterHILConfig,
    ) -> None:
        """Fire repeated HV pulses and inject periodic faults to stress auto-recovery.

        WARNING: Fires real HV pulses! Only runs when
        ``[chipshouter].endurance_iterations > 0`` (or
        ``FAULTSMITH_HIL_CHIPSHOUTER_ENDURANCE_ITERATIONS > 0``). Ensure a probe
        tip is mounted and clear of sensitive electronics before enabling.

        Args:
            chipshouter: Connected :class:`ChipShouter` HIL fixture.
            chipshouter_hil_config: Resolved :class:`ChipShouterHILConfig`.
        """
        iterations = chipshouter_hil_config.endurance_iterations
        if iterations <= 0:
            pytest.skip(
                "ChipSHOUTER endurance pulse soak disabled. Set "
                "FAULTSMITH_HIL_CHIPSHOUTER_ENDURANCE_ITERATIONS > 0 or "
                "[chipshouter].endurance_iterations > 0 in .hil.toml."
            )

        target_voltage = chipshouter_hil_config.endurance_voltage
        peak_temps: dict[str, float] = {
            "diode": -math.inf,
            "mosfet": -math.inf,
            "xformer": -math.inf,
        }
        fault_interval = 10

        try:
            with LogCapture(
                logger_name="faultsmith.devices.chipshouter",
                level=logging.INFO,
            ) as logs:
                chipshouter.voltage = target_voltage
                chipshouter.arm()

                for idx in range(1, iterations + 1):
                    if not chipshouter.is_armed:
                        chipshouter.arm()

                    assert chipshouter.wait_for_safe(timeout=5.0) is True
                    # Fire a software-triggered pulse directly via the guarded
                    # SDK client (keeping ChipShouter external-trigger-only).
                    chipshouter._require_client().pulse = True

                    temps = chipshouter.temperatures
                    for sensor, value in temps.items():
                        peak_temps[sensor] = max(peak_temps[sensor], value)

                    if chipshouter.has_faults:
                        chipshouter.clear_faults()
                        chipshouter.arm()

                    if idx % fault_interval == 0:
                        if chipshouter_hil_config.power_switching:
                            _cut_usb_power_unguarded(chipshouter)
                            time.sleep(0.5)
                        else:
                            _break_serial_transport(chipshouter)
                        # Trigger a recoverable read to verify automatic
                        # recovery and armed-state restoration under load.
                        _ = chipshouter.temperatures
                        assert chipshouter.is_connected
                        assert chipshouter.is_armed is True
                        assert chipshouter.voltage == pytest.approx(target_voltage)

            recoveries = sum(
                1 for r in logs.records if "succeeded after" in r.getMessage()
            )
            if iterations >= fault_interval:
                assert recoveries >= iterations // fault_interval
            assert all(math.isfinite(v) for v in peak_temps.values())
        finally:
            if chipshouter.is_connected:
                chipshouter.disarm()
                chipshouter.reset()
