# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""In-memory grblHAL simulator shared by the controller and GUI tests."""

from __future__ import annotations

import collections
from typing import override

from faultsmith.drivers.communication.serial import SerialInterface


class FakeGrblSerial(SerialInterface):
    """In-memory GRBL / grblHAL firmware simulator over :class:`SerialInterface`."""

    def __init__(
        self,
        *,
        status_mask: int = 511,
        include_travel_settings: bool = True,
        initial_state: str = "Idle",
        initial_homed: bool = True,
    ) -> None:
        """Initialize the simulated firmware state.

        Args:
            status_mask: Value reported for ``$10``.
            include_travel_settings: Whether ``$$`` reports rates and travel.
            initial_state: State name in status reports.
            initial_homed: Whether ``$#`` reports the axes as homed.
        """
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
