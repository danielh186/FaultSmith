# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.power.usb_power`."""

from __future__ import annotations

import logging
import math
import subprocess
from collections.abc import Iterator
from typing import Any, override
from unittest.mock import patch

import pytest

from faultsmith.core import error_origin
from faultsmith.devices.abstract import Device
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.drivers.power import PowerControlError, PowerSwitch, USBPower
from faultsmith.drivers.power.usb_power import (
    _parse_hub_port_states,
    _parse_port_power_state,
    _parse_port_status_tokens,
)
from faultsmith.log.testing import LogCapture
from tests.contracts.power_switch_contract import PowerSwitchContractTests

#: Realistic ``uhubctl`` output with companion hubs and varied port states.
_MULTI_HUB_OUTPUT: str = """\
Current status for hub 4-1 [2109:0813 VIA Labs USB3.0 Hub, USB 3.00, 4 ports, ppps]
  Port 1: 02a0 power 5gbps Rx.Detect
  Port 2: 0000 off
Current status for hub 3-1 [2109:2813 VIA Labs USB2.0 Hub, USB 2.10, 4 ports, ppps]
  Port 1: 0100 power
  Port 2: 0503 power highspeed enable connect [0403:6001 FTDI USB Serial]
  Port 3: 0000 off
  Port 4: 0100 power
"""


def _completed(
    args: list[str], stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Build a successful ``subprocess.CompletedProcess`` for tests.

    Args:
        args: Command arguments.
        stdout: Captured standard output. Defaults to ``""``.
        stderr: Captured standard error. Defaults to ``""``.

    Returns:
        Completed process with return code ``0``.
    """
    return subprocess.CompletedProcess(
        args=args, returncode=0, stdout=stdout, stderr=stderr
    )


class _FakeUhubctl:
    """Stateful fake ``subprocess.run`` simulating ``uhubctl`` for one hub."""

    def __init__(self, hub: str, ports: dict[str, bool]) -> None:
        self.hub = hub
        self.ports = dict(ports)
        self.calls: list[tuple[list[str], float | None]] = []

    def _render_status(self, prefix: str, target_port: str | None = None) -> str:
        lines = [
            f"{prefix} status for hub {self.hub} [2109:2813 Fake Hub, 4 ports, ppps]"
        ]
        for port, powered in sorted(self.ports.items()):
            if target_port is not None and port != target_port:
                continue
            status = "0100 power" if powered else "0000 off"
            lines.append(f"  Port {port}: {status}")
        return "\n".join(lines) + "\n"

    def __call__(
        self,
        cmd: list[str],
        *,
        text: bool = False,
        capture_output: bool = False,
        check: bool = False,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "uhubctl"
        assert text is True
        assert capture_output is True
        assert check is True
        self.calls.append((list(cmd), timeout))

        hub = cmd[cmd.index("-l") + 1] if "-l" in cmd else None
        port = cmd[cmd.index("-p") + 1] if "-p" in cmd else None
        action = cmd[cmd.index("-a") + 1] if "-a" in cmd else None

        if hub != self.hub or (port is not None and port not in self.ports):
            return _completed(
                cmd, stdout=f"No compatible devices detected at location {hub}!\n"
            )

        if action is None:
            return _completed(cmd, stdout=self._render_status("Current", port))

        before = self._render_status("Current", port)
        assert port is not None
        self.ports[port] = action == "on"
        after = self._render_status("New", port)
        return _completed(cmd, stdout=f"{before}Sent power {action} request\n{after}")


# ---------------------------------------------------------------------------- #
#                           Pure Output Parser Tests                           #
# ---------------------------------------------------------------------------- #


class TestUhubctlOutputParsing:
    """Unit tests for pure ``uhubctl`` stdout parsers."""

    def test_parse_tokens_strips_hex_and_device_description(self) -> None:
        """Verify device descriptions in brackets cannot spoof status flags."""
        tokens = _parse_port_status_tokens("0000 off [0403:6001 Acme USB Power Supply]")
        assert tokens == ("off",)

        tokens_on = _parse_port_status_tokens(
            "0503 power highspeed enable connect [1234:5678 Turn Off Switch]"
        )
        assert tokens_on == ("power", "highspeed", "enable", "connect")
        assert _parse_port_status_tokens("power enable") == ("power", "enable")

    def test_parse_multi_hub_scopes_to_requested_hub(self) -> None:
        """Verify companion hubs sharing port numbers do not collide."""
        assert _parse_port_power_state(_MULTI_HUB_OUTPUT, "4-1", "2") is False
        assert _parse_port_power_state(_MULTI_HUB_OUTPUT, "3-1", "2") is True
        assert _parse_port_power_state(_MULTI_HUB_OUTPUT, "3-1", "3") is False
        assert _parse_port_power_state(_MULTI_HUB_OUTPUT, "9-9", "1") is None

    def test_parse_new_status_supersedes_current_status(self) -> None:
        """Verify ``New status for hub`` replaces ``Current status for hub``."""
        output = (
            "Current status for hub 3-1 [Fake Hub]\n"
            "  Port 4: 0100 power\n"
            "Sent power off request\n"
            "New status for hub 3-1 [Fake Hub]\n"
            "  Port 4: 0000 off\n"
        )
        assert _parse_port_power_state(output, "3-1", "4") is False

    def test_parse_distinguishes_port_2_from_port_20(self) -> None:
        """Verify port numbers are matched exactly rather than as prefixes."""
        output = (
            "Current status for hub 3-1 [Fake Hub]\n"
            "  Port 20: 0100 power\n"
            "  Port 2: 0000 off\n"
        )
        states = _parse_hub_port_states(output, "3-1")
        assert states == {"20": True, "2": False}

    def test_parse_unknown_flags_returns_none(self) -> None:
        """Verify a port without ``power`` or ``off`` tokens parses as ``None``."""
        output = "Current status for hub 3-1 [Fake Hub]\n  Port 1: 0040 suspend\n"
        states = _parse_hub_port_states(output, "3-1")
        assert "1" in states
        assert states["1"] is None

    def test_parse_no_compatible_devices_returns_empty(self) -> None:
        """Verify ``No compatible devices`` output parses to an empty mapping."""
        output = "No compatible devices detected at location 3-1!\n"
        assert _parse_hub_port_states(output, "3-1") == {}


# ---------------------------------------------------------------------------- #
#                          Contract Suite Compliance                           #
# ---------------------------------------------------------------------------- #


class TestUSBPowerContract(PowerSwitchContractTests):
    """Verify :class:`USBPower` satisfies :class:`PowerSwitchContractTests`."""

    @pytest.fixture
    def power_switch(self) -> Iterator[PowerSwitch]:
        """Yield a :class:`USBPower` backed by a stateful fake ``uhubctl``."""
        fake = _FakeUhubctl("3-1", {"4": True})
        with patch("faultsmith.drivers.power.usb_power.subprocess.run", fake):
            yield USBPower("3-1.4")


# ---------------------------------------------------------------------------- #
#                       USBPower Construction & Identity                       #
# ---------------------------------------------------------------------------- #


class TestUSBPowerInit:
    """Tests for :class:`USBPower` construction, validation, and log ownership."""

    def test_init_accepts_port_or_str_and_is_side_effect_free(self) -> None:
        """Verify ``__init__`` validates inputs without invoking ``uhubctl``."""
        with patch("faultsmith.drivers.power.usb_power.subprocess.run") as mock_run:
            p1 = USBPower(USBPort("3-1.4"))
            p2 = USBPower("3-1.4", timeout=5.0, label="TargetPower")

        mock_run.assert_not_called()
        assert p1.port == USBPort("3-1.4")
        assert p1.timeout == 10.0
        assert p1._logger.source == "USBPower(3-1.4)"
        assert p2.port == USBPort("3-1.4")
        assert p2.timeout == 5.0
        assert p2._logger.source == "TargetPower"

    @pytest.mark.parametrize("blank_label", ["", "   "])
    def test_init_treats_blank_label_as_default(self, blank_label: str) -> None:
        """Verify empty or whitespace-only labels fall back to the default label."""
        power = USBPower("3-1.4", label=blank_label)
        assert power._logger.source == "USBPower(3-1.4)"

    @pytest.mark.parametrize("bad_port", ["", "usb3", "3-1:1.0", "/dev/ttyUSB0"])
    def test_init_rejects_invalid_port_string(self, bad_port: str) -> None:
        """Verify invalid port strings raise :class:`ValueError`."""
        with pytest.raises(ValueError, match="Invalid USB port name"):
            USBPower(bad_port)

    @pytest.mark.parametrize("bad_timeout", [0.0, -1.0, math.nan, math.inf])
    def test_init_rejects_invalid_timeout(self, bad_timeout: float) -> None:
        """Verify non-positive or non-finite timeouts raise :class:`ValueError`."""
        with pytest.raises(ValueError, match="timeout"):
            USBPower("3-1.4", timeout=bad_timeout)

    def test_composed_in_device_inherits_logger_ownership_chain(self) -> None:
        """Verify :class:`USBPower` inside a :class:`Device` chains its source."""

        class _DummyDevice(Device):
            def __init__(self, port: USBPort) -> None:
                super().__init__(id=port.name)
                self.usb_power = USBPower(port)

            @override
            def connect(self) -> None:
                pass

            @override
            def disconnect(self) -> None:
                pass

            @property
            @override
            def is_connected(self) -> bool:
                return False

        dev = _DummyDevice(USBPort("3-1.4"))
        assert dev.usb_power._logger.source == "_DummyDevice(3-1.4) > USBPower(3-1.4)"


# ---------------------------------------------------------------------------- #
#                       Switching, Probing & Error Handling                    #
# ---------------------------------------------------------------------------- #


class TestUSBPowerOperations:
    """Tests for ``uhubctl`` commands, availability probing, logging, and errors."""

    def test_power_on_and_off_commands_and_logging(self, fs_logs: LogCapture) -> None:
        """Verify ``uhubctl`` CLI arguments, timeout, and structured logs."""
        fake = _FakeUhubctl("3-1", {"4": True})
        power = USBPower("3-1.4", timeout=4.5)

        with patch("faultsmith.drivers.power.usb_power.subprocess.run", fake):
            power.power_off()
            assert power.is_powered is False
            power.power_on()
            assert power.is_powered is True

        assert fake.calls == [
            (["uhubctl", "-l", "3-1", "-p", "4", "-a", "off"], 4.5),
            (["uhubctl", "-l", "3-1"], 4.5),
            (["uhubctl", "-l", "3-1", "-p", "4", "-a", "on"], 4.5),
            (["uhubctl", "-l", "3-1"], 4.5),
        ]

        info_records = fs_logs.find(source="USBPower(3-1.4)", level=logging.INFO)
        assert [r.getMessage() for r in info_records] == [
            "USB port 3-1.4 powered off",
            "USB port 3-1.4 powered on",
        ]

    def test_root_hub_port_uses_bus_number_for_hub_flag(self) -> None:
        """Verify root-hub ports like ``3-4`` pass ``-l 3 -p 4``."""
        fake = _FakeUhubctl("3", {"4": False})
        power = USBPower("3-4")

        with patch("faultsmith.drivers.power.usb_power.subprocess.run", fake):
            power.power_on()

        assert fake.calls == [(["uhubctl", "-l", "3", "-p", "4", "-a", "on"], 10.0)]

    def test_is_available_true_and_false(self, fs_logs: LogCapture) -> None:
        """Verify ``is_available`` for supported, unsupported, and failing ports."""
        fake = _FakeUhubctl("3-1", {"2": True})
        supported = USBPower("3-1.2")
        unsupported = USBPower("3-1.4")

        with patch("faultsmith.drivers.power.usb_power.subprocess.run", fake):
            assert supported.is_available() is True
            assert unsupported.is_available() is False

        with patch(
            "faultsmith.drivers.power.usb_power.subprocess.run",
            side_effect=FileNotFoundError("uhubctl"),
        ):
            assert unsupported.is_available() is False

        debug_records = fs_logs.find(source="USBPower(3-1.4)", level=logging.DEBUG)
        assert any("does not support" in r.getMessage() for r in debug_records)
        assert any("unavailable" in r.getMessage() for r in debug_records)

    def test_power_action_raises_when_hub_not_compatible(self) -> None:
        """Verify ``power_off`` raises if ``uhubctl`` exits 0 with no matching port."""
        fake = _FakeUhubctl("9-9", {"1": True})
        power = USBPower("3-1.4")

        with (
            patch("faultsmith.drivers.power.usb_power.subprocess.run", fake),
            pytest.raises(PowerControlError, match="did not report port 4") as exc_info,
        ):
            power.power_off()

        assert error_origin(exc_info.value) is power
        assert getattr(exc_info.value, "__notes__", []) == [
            "Source: USBPower(3-1.4) (USBPower)"
        ]

    @pytest.mark.parametrize(
        ("method_name", "action", "before_line", "after_line", "actual_label"),
        [
            ("power_off", "off", "0503 power highspeed", "0503 power highspeed", "on"),
            ("power_on", "on", "0000 off", "0000 off", "off"),
        ],
    )
    def test_power_action_raises_when_new_status_mismatches(
        self,
        fs_logs: LogCapture,
        method_name: str,
        action: str,
        before_line: str,
        after_line: str,
        actual_label: str,
    ) -> None:
        """Verify switching raises when ``New status`` disagrees with the request."""
        stdout = (
            "Current status for hub 3-1 [2109:2813 Hub, 4 ports, ppps]\n"
            f"  Port 2: {before_line}\n"
            f"Sent power {action} request\n"
            "New status for hub 3-1 [2109:2813 Hub, 4 ports, ppps]\n"
            f"  Port 2: {after_line}\n"
        )
        power = USBPower("3-1.2")

        with (
            patch(
                "faultsmith.drivers.power.usb_power.subprocess.run",
                return_value=_completed(["uhubctl"], stdout=stdout),
            ),
            pytest.raises(
                PowerControlError,
                match=rf"as '{actual_label}' after '-a {action}'",
            ) as exc_info,
        ):
            getattr(power, method_name)()

        assert error_origin(exc_info.value) is power
        assert fs_logs.find(source="USBPower(3-1.2)", level=logging.INFO) == []

    def test_power_action_warns_when_new_status_flags_unrecognized(
        self, fs_logs: LogCapture
    ) -> None:
        """Verify unrecognized ``New status`` flags log a warning instead of failing."""
        stdout = (
            "Current status for hub 3-1 [2109:2813 Hub, 4 ports, ppps]\n"
            "  Port 2: 0100 power\n"
            "Sent power off request\n"
            "New status for hub 3-1 [2109:2813 Hub, 4 ports, ppps]\n"
            "  Port 2: 0000 unknownflag\n"
        )
        power = USBPower("3-1.2")

        with patch(
            "faultsmith.drivers.power.usb_power.subprocess.run",
            return_value=_completed(["uhubctl"], stdout=stdout),
        ):
            power.power_off()

        warnings = fs_logs.find(source="USBPower(3-1.2)", level=logging.WARNING)
        assert len(warnings) == 1
        assert "unrecognized status flags" in warnings[0].getMessage()

    def test_missing_uhubctl_binary_raises_power_control_error(self) -> None:
        """Verify missing ``uhubctl`` raises :class:`PowerControlError` with cause."""
        power = USBPower("3-1.4")
        with (
            patch(
                "faultsmith.drivers.power.usb_power.subprocess.run",
                side_effect=FileNotFoundError("uhubctl"),
            ),
            pytest.raises(PowerControlError, match="not installed") as exc_info,
        ):
            power.power_on()

        assert isinstance(exc_info.value.__cause__, FileNotFoundError)
        assert error_origin(exc_info.value) is power

    def test_timeout_raises_power_control_error(self) -> None:
        """Verify ``TimeoutExpired`` translates to :class:`PowerControlError`."""
        power = USBPower("3-1.4", timeout=2.0)
        with (
            patch(
                "faultsmith.drivers.power.usb_power.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["uhubctl"], 2.0),
            ),
            pytest.raises(PowerControlError, match="timed out after 2.0s") as exc_info,
        ):
            _ = power.is_powered

        assert isinstance(exc_info.value.__cause__, subprocess.TimeoutExpired)
        assert error_origin(exc_info.value) is power

    def test_permission_error_includes_udev_hint(self) -> None:
        """Verify USB permission errors include actionable udev instructions."""
        power = USBPower("3-1.4")
        err = subprocess.CalledProcessError(
            returncode=1,
            cmd=["uhubctl", "-l", "3-1"],
            stderr="There were permission problems while accessing USB.\n",
        )
        with (
            patch("faultsmith.drivers.power.usb_power.subprocess.run", side_effect=err),
            pytest.raises(PowerControlError, match="linux-usb-permissions") as exc_info,
        ):
            _ = power.is_powered

        assert exc_info.value.__cause__ is err
        assert error_origin(exc_info.value) is power

    def test_generic_nonzero_exit_includes_exit_code_and_detail(self) -> None:
        """Verify generic ``uhubctl`` failures report exit code and stderr detail."""
        power = USBPower("3-1.4")
        err = subprocess.CalledProcessError(
            returncode=2,
            cmd=["uhubctl", "-l", "3-1"],
            stderr="Invalid location syntax\n",
        )
        with (
            patch("faultsmith.drivers.power.usb_power.subprocess.run", side_effect=err),
            pytest.raises(PowerControlError, match=r"exit 2.*Invalid location syntax"),
        ):
            power.power_off()

    def test_power_cycle_invalid_delay_tagged_with_origin(self) -> None:
        """Verify invalid ``power_cycle`` delay is tagged with ``USBPower`` origin."""
        power = USBPower("3-1.4")
        with pytest.raises(ValueError, match="delay") as exc_info:
            power.power_cycle(delay=-1.0)
        assert error_origin(exc_info.value) is power

    def test_power_cycle_calls_off_sleep_on(self) -> None:
        """Verify ``USBPower.power_cycle`` uses off -> sleep -> on sequence."""
        fake = _FakeUhubctl("3-1", {"4": True})
        power = USBPower("3-1.4")
        events: list[Any] = []

        def fake_sleep(seconds: float) -> None:
            events.append(("sleep", seconds, fake.ports["4"]))

        with (
            patch("faultsmith.drivers.power.usb_power.subprocess.run", fake),
            patch("faultsmith.drivers.power.power_switch.time.sleep", fake_sleep),
        ):
            power.power_cycle(delay=0.25)

        assert events == [("sleep", 0.25, False)]
        assert fake.ports["4"] is True
