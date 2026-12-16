# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :mod:`faultsmith.devices.grblhal_controller`."""

from __future__ import annotations

import collections
from typing import Any, override

import pytest

from faultsmith.core import DeviceError, NotConnectedError
from faultsmith.devices.grblhal_controller import GrblHalController
from faultsmith.drivers.communication.serial import SerialInterface
from faultsmith.drivers.positioning import (
    AlarmError,
    NotHomedError,
    OutOfTravelError,
    SafetyZoneError,
    StageState,
    XYZStage,
    XYZStageCapabilities,
    XYZStageConfig,
)
from tests.contracts.xyz_stage_contract import XYZStageContractTests


class _FakeGrblSerial(SerialInterface):
    """In-memory GRBL / grblHAL firmware simulator over :class:`SerialInterface`."""

    def __init__(
        self,
        *,
        status_mask: int = 511,
        include_travel_settings: bool = True,
        initial_state: str = "Idle",
        initial_homed: bool = True,
    ) -> None:
        super().__init__(
            "fake-grbl",
            use_rx_thread=False,
            read_timeout=0.5,
            write_timeout=0.5,
        )
        self._open = False
        self._tx_log: list[bytes] = []
        self._rx_buf: collections.deque[int] = collections.deque()
        self._line_buf = bytearray()

        self.status_mask = status_mask
        self.include_travel_settings = include_travel_settings
        self.grbl_state = initial_state
        self.homed = initial_homed
        self.mpos: list[float] = [0.0, 0.0, 0.0]
        self.wcos: list[list[float]] = [[0.0, 0.0, 0.0] for _ in range(10)]
        self.active_wcs: int = 1
        self.next_gcode_error: str | None = None
        self.next_status_override: str | None = None
        self.busy_polls_before_idle: int = 0
        self.suppress_responses: bool = False
        self.reset_count: int = 0
        self.g92: list[float] = [0.0, 0.0, 0.0]
        self.tlo: float = 0.0

    def _enqueue(self, text: str) -> None:
        self._rx_buf.extend(text.encode("latin-1"))

    def _active_wco(self) -> list[float]:
        return self.wcos[self.active_wcs]

    def _handle_realtime(self, byte: int) -> None:
        if self.suppress_responses:
            return
        if byte == ord("?"):
            if self.next_status_override is not None:
                resp = self.next_status_override
                self.next_status_override = None
                self._enqueue(resp)
                return
            state = self.grbl_state
            if self.busy_polls_before_idle > 0:
                self.busy_polls_before_idle -= 1
                state = "Run"
            pos_key = "MPos" if (self.status_mask & 1) else "WPos"
            x, y, z = self.mpos
            self._enqueue(
                f"<{state}|{pos_key}:{x:.3f},{y:.3f},{z:.3f}|Bf:100,1023|FS:0,0>\r\n"
            )
        elif byte == 0x18:
            self.reset_count += 1
            self._rx_buf.clear()
            self._enqueue("GrblHAL 1.1f ['$' for help]\r\n")
        elif byte == ord("!"):
            self.grbl_state = "Hold:0"
        elif byte == ord("~"):
            self.grbl_state = "Idle"

    def _handle_command(self, cmd: str) -> None:
        if not cmd or self.suppress_responses:
            return
        if self.next_gcode_error is not None:
            err = self.next_gcode_error
            self.next_gcode_error = None
            self._enqueue(f"{err}\r\n")
            return

        if cmd == "$$":
            lines = [f"$10={self.status_mask}", "$22=1"]
            if self.include_travel_settings:
                lines.extend(
                    [
                        "$110=6000.000",
                        "$111=6000.000",
                        "$112=1500.000",
                        "$120=500.000",
                        "$121=500.000",
                        "$122=200.000",
                        "$130=194.000",
                        "$131=344.000",
                        "$132=64.000",
                    ]
                )
            lines.append("ok")
            self._enqueue("\r\n".join(lines) + "\r\n")
        elif cmd == "$G":
            wcs_names = [
                "",
                "G54",
                "G55",
                "G56",
                "G57",
                "G58",
                "G59",
                "G59.1",
                "G59.2",
                "G59.3",
            ]
            self._enqueue(
                f"[GC:G0 {wcs_names[self.active_wcs]} G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\nok\r\n"
            )
        elif cmd == "$#":
            names = [
                "G54",
                "G55",
                "G56",
                "G57",
                "G58",
                "G59",
                "G59.1",
                "G59.2",
                "G59.3",
            ]
            lines = [
                f"[{names[i - 1]}:{self.wcos[i][0]:.3f},{self.wcos[i][1]:.3f},{self.wcos[i][2]:.3f}]"
                for i in range(1, 10)
            ]
            mask = 7 if self.homed else 0
            lines.append(f"[G92:{self.g92[0]:.3f},{self.g92[1]:.3f},{self.g92[2]:.3f}]")
            lines.append(f"[TLO:{self.tlo:.3f}]")
            lines.append(f"[HOME:0.000,0.000,0.000:{mask}]")
            lines.append("ok")
            self._enqueue("\r\n".join(lines) + "\r\n")
        elif cmd == "$X":
            self.grbl_state = "Idle"
            self._enqueue("ok\r\n")
        elif cmd.startswith("$H"):
            self.homed = True
            self.grbl_state = "Idle"
            if len(cmd) == 2:
                self.mpos = [0.0, 0.0, 0.0]
            else:
                axis_idx = "XYZ".index(cmd[2])
                self.mpos[axis_idx] = 0.0
            self._enqueue("ok\r\n")
        elif cmd.startswith("G10 L2 P"):
            tokens = cmd.split()
            p_idx = int(tokens[2][1:])
            for tok in tokens[3:]:
                axis_idx = "XYZ".index(tok[0])
                self.wcos[p_idx][axis_idx] = float(tok[1:])
            self._enqueue("ok\r\n")
        elif cmd in {
            "G54",
            "G55",
            "G56",
            "G57",
            "G58",
            "G59",
            "G59.1",
            "G59.2",
            "G59.3",
        }:
            names = [
                "",
                "G54",
                "G55",
                "G56",
                "G57",
                "G58",
                "G59",
                "G59.1",
                "G59.2",
                "G59.3",
            ]
            self.active_wcs = names.index(cmd)
            self._enqueue("ok\r\n")
        elif "G0" in cmd or "G1" in cmd:
            tokens = cmd.split()
            machine_coords = "G53" in tokens
            wco = [0.0, 0.0, 0.0] if machine_coords else self._active_wco()
            for tok in tokens:
                if tok and tok[0] in "XYZ":
                    idx = "XYZ".index(tok[0])
                    self.mpos[idx] = float(tok[1:]) + wco[idx]
            self._enqueue("ok\r\n")
        else:
            self._enqueue("ok\r\n")

    @override
    def _hardware_connect(self) -> None:
        self._open = True
        self._enqueue("GrblHAL 1.1f ['$' for help]\r\n")

    @override
    def _hardware_disconnect(self) -> None:
        self._open = False
        self._rx_buf.clear()

    @override
    def _hardware_is_connected(self) -> bool:
        return self._open

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        count = len(self._rx_buf) if num is None else min(num, len(self._rx_buf))
        return bytes(self._rx_buf.popleft() for _ in range(count))

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        self._tx_log.append(data)
        if len(data) == 1 and data[0] in (ord("?"), ord("!"), ord("~"), 0x18):
            self._handle_realtime(data[0])
            return 1
        for byte in data:
            if byte in (ord("\r"), ord("\n")):
                if self._line_buf:
                    cmd = self._line_buf.decode("latin-1").strip()
                    self._line_buf.clear()
                    self._handle_command(cmd)
            else:
                self._line_buf.append(byte)
        return len(data)

    @override
    def _hardware_in_waiting(self) -> int:
        return len(self._rx_buf)

    @override
    def _hardware_out_waiting(self) -> int:
        return 0

    @override
    def _hardware_flush_input(self) -> None:
        self._rx_buf.clear()

    @override
    def _hardware_flush_output(self) -> None:
        pass


def _make_controller(
    serial: _FakeGrblSerial | None = None,
    **kwargs: Any,
) -> tuple[GrblHalController, _FakeGrblSerial]:
    fake = serial if serial is not None else _FakeGrblSerial()
    ctrl = GrblHalController(
        fake,
        boot_delay=0.0,
        wake_delay=0.0,
        reset_delay=0.0,
        poll_interval=0.001,
        command_timeout=0.5,
        motion_timeout=0.5,
        homing_timeout=0.5,
        **kwargs,
    )
    return ctrl, fake


class TestGrblHalContract(XYZStageContractTests):
    """Run :class:`XYZStageContractTests` against :class:`GrblHalController`."""

    @pytest.fixture
    def xyz_stage(self) -> XYZStage:
        """Provide a connected, homed controller backed by fake serial.

        Returns:
            Connected :class:`GrblHalController` instance.
        """
        ctrl, _ = _make_controller()
        ctrl.connect()
        return ctrl


class TestGrblHalControllerLifecycle:
    """Tests for constructor, non-destructive connect, capabilities, and reset."""

    def test_connect_is_non_destructive_and_loads_capabilities(self) -> None:
        """Verify ``connect()`` preserves WCS offsets and reads ``$$`` settings."""
        fake = _FakeGrblSerial(initial_state="Alarm")
        fake.wcos[1] = [12.5, 25.0, -4.0]
        ctrl, _ = _make_controller(fake)

        with pytest.raises(NotConnectedError):
            _ = ctrl.capabilities

        ctrl.connect()
        assert ctrl.is_connected is True
        assert fake.reset_count == 0
        assert ctrl.state == StageState.ALARM
        assert ctrl.capabilities.max_travel == (194.0, 344.0, 64.0)
        assert ctrl.capabilities.max_feedrate == (6000.0, 6000.0, 1500.0)
        assert ctrl.capabilities.max_accel == (500.0, 500.0, 200.0)
        assert ctrl.settings is not None
        assert ctrl.settings.reports_mpos is True
        assert ctrl.get_wcos()[1] == (12.5, 25.0, -4.0)

        # Second connect is a no-op.
        ctrl.connect()
        ctrl.disconnect()
        assert ctrl.is_connected is False

    def test_connect_rejects_wpos_reporting_and_rolls_back(self) -> None:
        """Verify ``$10`` without MPos bit fails ``connect()`` and disconnects."""
        fake = _FakeGrblSerial(status_mask=0)
        ctrl, _ = _make_controller(fake)
        with pytest.raises(DeviceError, match="WPos instead of MPos"):
            ctrl.connect()
        assert ctrl.is_connected is False

    def test_connect_without_travel_settings_uses_fallback_or_fails(self) -> None:
        """Verify missing ``$130-$132`` fails without fallback and succeeds with one."""
        fake = _FakeGrblSerial(include_travel_settings=False)
        ctrl, _ = _make_controller(fake)
        with pytest.raises(DeviceError, match="travel bounds"):
            ctrl.connect()

        fallback = XYZStageCapabilities(
            supports_individual_axis_homing=False,
            supported_number_of_wcs=6,
            supports_wcs_rotation=False,
            max_travel=(100.0, 100.0, 50.0),
        )
        ctrl2, _ = _make_controller(fake, capabilities=fallback)
        ctrl2.connect()
        assert ctrl2.capabilities.max_travel == (100.0, 100.0, 50.0)
        assert ctrl2.capabilities.supported_number_of_wcs == 6

    def test_reset_defaults_clear_wcos_and_preserve_unhomed_guard(self) -> None:
        """Verify ``reset()`` clears WCSs by default while ``move()`` stays guarded."""
        fake = _FakeGrblSerial(initial_state="Alarm", initial_homed=False)
        ctrl, _ = _make_controller(fake)
        ctrl.connect()
        fake.wcos[2] = [10.0, 20.0, -5.0]

        # Opting out of unlock_alarm while clear_wcos=True fails loudly on Alarm.
        with pytest.raises(AlarmError):
            ctrl.reset(clear_wcos=True, unlock_alarm=False)
        assert fake.wcos[2] == [10.0, 20.0, -5.0]

        # Opting out of both preserves WCSs and alarm state.
        ctrl.reset(clear_wcos=False, unlock_alarm=False)
        assert ctrl.state == StageState.ALARM
        assert fake.wcos[2] == [10.0, 20.0, -5.0]

        # Default reset() unlocks alarm, zeroes all WCSs, selects WCS 1,
        # but leaves is_homed False so move() still raises NotHomedError.
        ctrl.reset()
        assert ctrl.state == StageState.IDLE
        assert ctrl.get_wcos()[2] == (0.0, 0.0, 0.0)
        assert ctrl.active_coordinate_system == 1
        assert ctrl.is_homed is False
        with pytest.raises(NotHomedError):
            ctrl.move((5.0, 0.0, 0.0))


class TestGrblHalMotionAndProtocol:
    """Tests for homing, Z-hop, feed hold/resume, alarms, and error paths."""

    def test_individual_axis_homing_and_validation(self) -> None:
        """Verify single-axis homing deduplicates axes and rejects bad inputs."""
        ctrl, fake = _make_controller()
        ctrl.connect()
        fake.mpos = [10.0, 20.0, -5.0]
        ctrl.home("xX")
        assert fake.mpos == [0.0, 20.0, -5.0]

        with pytest.raises(ValueError, match="non-empty"):
            ctrl.home("")
        with pytest.raises(ValueError, match="Invalid homing axes"):
            ctrl.home("XA")

    def test_move_blocks_when_alarmed_or_unhomed(self) -> None:
        """Verify ``move()`` raises :class:`AlarmError` and :class:`NotHomedError`."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.grbl_state = "Alarm"
        with pytest.raises(AlarmError):
            ctrl.move((10.0, 0.0, 0.0))

        ctrl.unlock_alarm()
        fake.homed = False
        with pytest.raises(NotHomedError):
            ctrl.move((10.0, 0.0, 0.0))

    @pytest.mark.parametrize(
        "target",
        [
            (194.5, None, None),
            (-0.5, None, None),
            (None, 344.5, None),
            (None, -0.5, None),
            (None, None, 0.5),
            (None, None, -64.5),
        ],
    )
    def test_move_rejects_target_outside_travel(
        self, target: tuple[float | None, float | None, float | None]
    ) -> None:
        """Verify an out-of-range target raises and sends no motion command."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        tx_before = len(fake._tx_log)
        with pytest.raises(OutOfTravelError, match="outside the machine travel"):
            ctrl.move(target)
        sent = [b.decode("latin-1") for b in fake._tx_log[tx_before:]]
        assert not any("G0" in cmd or "G1" in cmd for cmd in sent)
        assert fake.grbl_state != "Alarm"
        assert ctrl.get_mpos() == (0.0, 0.0, 0.0)

    def test_move_accepts_target_on_travel_bounds(self) -> None:
        """Verify targets exactly on the travel bounds are not rejected."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        ctrl.move((194.0, 344.0, -64.0), rapid=True)

        assert fake.mpos == pytest.approx([194.0, 344.0, -64.0])

    def test_move_waits_for_previous_motion_before_planning(self) -> None:
        """Verify ``move()`` drains a busy stage before reading the start position."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.busy_polls_before_idle = 3
        ctrl.move((10.0, 0.0, 0.0), blocking=False)

        assert fake.busy_polls_before_idle == 0
        assert fake.mpos == pytest.approx([10.0, 0.0, 0.0])

    @pytest.mark.parametrize(
        ("g92", "tlo"), [([10.0, 0.0, 0.0], 0.0), ([0.0, 0.0, 0.0], 5.0)]
    )
    def test_g92_or_tlo_rejected_before_motion(
        self, g92: list[float], tlo: float
    ) -> None:
        """Verify ``move()``, ``get_wpos()`` and ``set_wpos()`` refuse G92/TLO."""
        ctrl, fake = _make_controller()
        ctrl.connect()
        fake.g92 = g92
        fake.tlo = tlo
        sent_before = len(fake._tx_log)

        with pytest.raises(DeviceError, match="unsupported"):
            ctrl.move((10.0, 0.0, 0.0))
        with pytest.raises(DeviceError, match="unsupported"):
            ctrl.get_wpos()
        with pytest.raises(DeviceError, match="unsupported"):
            ctrl.set_wpos((0.0, 0.0, 0.0))
        assert not any(
            b"G1" in w or b"G0" in w or b"G10" in w for w in fake._tx_log[sent_before:]
        )

    def test_machine_coordinates_ignore_g92(self) -> None:
        """Verify G53 moves still work with G92 set, since GRBL ignores it there."""
        ctrl, fake = _make_controller()
        ctrl.connect()
        ctrl.active_coordinate_system = 0
        fake.g92 = [10.0, 0.0, 0.0]
        ctrl.move((10.0, 0.0, 0.0))
        assert fake.mpos == pytest.approx([10.0, 0.0, 0.0])

    def test_alarm_reply_is_fully_consumed(self) -> None:
        """Verify the ``ok`` after an ``ALARM:`` line does not shift later replies."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.next_gcode_error = "ALARM:21\r\nok"
        with pytest.raises(AlarmError, match="ALARM:21") as exc:
            ctrl.send_gcode("G1 X5")
        assert "exceeds machine travel" not in str(exc.value)

        assert ctrl.get_parameters().G54 == (0.0, 0.0, 0.0)

    def test_alarm_2_message_is_exact_match_only(self) -> None:
        """Verify only ``ALARM:2`` gets the travel-limit message."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.next_gcode_error = "ALARM:2\r\nok"
        with pytest.raises(AlarmError, match="exceeds machine travel"):
            ctrl.send_gcode("G1 X5")

    @pytest.mark.parametrize(
        "banner",
        ["Grbl 1.1h ['$' for help]", "ALARM:6\r\nGrblHAL 1.1f ['$' for help]"],
    )
    def test_restart_banner_aborts_pending_command(self, banner: str) -> None:
        """Verify a soft reset during homing raises without waiting for ``ok``.

        Args:
            banner: Firmware output that replaces the reply to ``$H``.
        """
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.next_gcode_error = banner
        with pytest.raises(AlarmError, match=r"restarted before answering '\$H'"):
            ctrl.home()
        assert ctrl.get_parameters().G54 == (0.0, 0.0, 0.0)

    def test_timeout_flushes_buffered_input(self) -> None:
        """Verify a command timeout drops partial data so it cannot shift replies."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.suppress_responses = True
        fake._enqueue("partial")  # reply fragment that never completes
        with pytest.raises(TimeoutError):
            ctrl.send_gcode("G4 P1", timeout=0.05)
        fake.suppress_responses = False

        assert len(fake._rx_buf) == 0
        assert ctrl.get_parameters().G54 == (0.0, 0.0, 0.0)

    def test_get_status_ignores_stale_report(self) -> None:
        """Verify a late status report is dropped instead of answering a new query."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake._enqueue("<Idle|MPos:0.000,0.000,0.000|Bf:100,1023|FS:0,0>\r\n")
        fake.grbl_state = "Run"
        assert ctrl.get_status().state == "Run"

    def test_reset_without_unlock_in_alarm(self) -> None:
        """Verify ``reset(unlock_alarm=False)`` fails clearly unless WCOs are kept."""
        ctrl, fake = _make_controller()
        ctrl.connect()
        fake.grbl_state = "Alarm"

        with pytest.raises(AlarmError, match="clear_wcos=False"):
            ctrl.reset(unlock_alarm=False)

        ctrl.reset(unlock_alarm=False, clear_wcos=False)
        assert ctrl.state == StageState.ALARM

    def test_unlock_alarm_keeps_io_error_types(self) -> None:
        """Verify ``unlock_alarm()`` keeps ``TimeoutError`` and wraps rejections."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.suppress_responses = True
        with pytest.raises(TimeoutError):
            ctrl.unlock_alarm()
        fake.suppress_responses = False

        fake.next_gcode_error = "error:79"
        with pytest.raises(AlarmError, match="Failed to unlock") as exc:
            ctrl.unlock_alarm()
        assert "error:79" in str(exc.value)
        assert "soft reset (0x18)" in str(exc.value)

    def test_z_hop_with_wcs_z_offset_does_not_plunge(self) -> None:
        """Verify Z-hop lifts in MPos and returns to original Z despite WCS offset."""
        ctrl, fake = _make_controller(
            config=XYZStageConfig(default_z_hop=True, default_z_hop_height=-2.0)
        )
        ctrl.connect()
        ctrl.set_wco((5.0, 5.0, -30.0), coordinate_system=1)
        fake.mpos = [10.0, 10.0, -35.0]

        ctrl.move((20.0, None, None), absolute=True)
        assert ctrl.get_mpos() == pytest.approx((25.0, 10.0, -35.0))

    def test_feed_hold_resume_and_wait_until_idle(self) -> None:
        """Verify ``Hold:0`` maps to ``BUSY``, ``resume()`` restores ``IDLE``."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        ctrl.feed_hold()
        assert ctrl.state == StageState.BUSY
        ctrl.resume()
        assert ctrl.state == StageState.IDLE

        fake.busy_polls_before_idle = 2
        ctrl.wait_until_idle()
        assert ctrl.state == StageState.IDLE

    def test_wait_until_idle_raises_on_alarm_and_timeout(self) -> None:
        """Verify ``wait_until_idle`` fails fast on alarm and raises on timeout."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.grbl_state = "Door:1"
        with pytest.raises(AlarmError, match="Door:1"):
            ctrl.wait_until_idle(timeout=0.2)

        fake.grbl_state = "Run"
        with pytest.raises(TimeoutError):
            ctrl.wait_until_idle(timeout=0.02)

    def test_send_gcode_errors_and_alarms(self) -> None:
        """Verify ``error:`` raises DeviceError and ``ALARM:`` raises AlarmError."""
        ctrl, fake = _make_controller()
        ctrl.connect()

        fake.next_gcode_error = "error:20"
        with pytest.raises(DeviceError, match="error:20"):
            ctrl.send_gcode("G999")

        fake.next_gcode_error = "ALARM:2"
        with pytest.raises(AlarmError, match="ALARM:2"):
            ctrl.send_gcode("G0 X9999")

        fake.next_gcode_error = "ALARM:1"
        with pytest.raises(AlarmError, match="ALARM:1"):
            ctrl.send_gcode("G0 X1")

    def test_send_realtime_validation(self) -> None:
        """Verify ``send_realtime`` enforces single-byte ``bytes``."""
        ctrl, _ = _make_controller()
        ctrl.connect()
        bad_cmd: Any = "?"
        with pytest.raises(TypeError):
            ctrl.send_realtime(bad_cmd)
        with pytest.raises(ValueError, match="single byte"):
            ctrl.send_realtime(b"??")

    def test_safety_zone_blocks_z_hop_before_any_motion(self) -> None:
        """Verify a collision on Z-hop lift or descent sends zero G-code commands."""
        ctrl, fake = _make_controller(
            config=XYZStageConfig(default_z_hop=True, default_z_hop_height=-1.0)
        )
        ctrl.connect()
        fake.mpos = [5.0, 5.0, -20.0]
        # Unsafe ceiling blocking the Z-hop lift at Z=-5..-1.
        ctrl.add_unsafe_zone((0.0, 0.0, -5.0), (50.0, 50.0, 0.0))

        tx_before = len(fake._tx_log)
        with pytest.raises(SafetyZoneError):
            ctrl.move((30.0, 5.0, None))
        # Ensure no G0/G1 motion commands were sent.
        sent_after = [b.decode("latin-1") for b in fake._tx_log[tx_before:]]
        assert not any("G0" in s or "G1" in s for s in sent_after)
        assert ctrl.get_mpos() == (5.0, 5.0, -20.0)
