# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Device controller for GRBL-based CNC machines and positioning stages.

This module provides the :class:`GRBLHAL_CONTROLLER`, which implements the
:class:`~faultsmith.drivers.positioning.xyz_stage.XYZ_Stage` interface for
hardware running GRBL firmware.

Intended Use and Capabilities
-----------------------------
The :class:`GRBLHAL_CONTROLLER` communicates with a GRBL controller via
standard buffered gcode or realtime commands. It supports all functionality
of the :class:`~faultsmith.drivers.positioning.xyz_stage.XYZ_Stage`.

A key feature of GRBL is its native support for Work Coordinate Offsets (WCO),
meaning the controller hardware itself manages the translation between the absolute
machine position (MPos) and the work position (WPos).

Compatibility Warning
---------------------
While this driver was specifically written and tested for the grblHAL fork,
it may also function with other GRBL-compatible firmwares. However, because
there are numerous GRBL forks and because individual controllers can be uniquely
configured (e.g., varying axis movement directions), behavior may differ
significantly depending on your specific firmware variant and hardware
configuration.

.. warning::
    Users **must properly test** if this class is fully compatible with their
    specific controller and works as expected before executing automated workflows.

Liability Disclaimer
--------------------
.. danger::
    This software commands physical hardware that can move with significant force
    and speed. There is **no liability** for any damages, personal injury or death,
    resulting from the use of this module.
"""

__doc_title__ = "grblHAL Controller"

import logging
import time
from typing import override

from ..drivers.communication.serial.linux_tty import LinuxTTY
from ..drivers.positioning.grbl_parsers import (
    WCS_CODES,
    GRBLParameters,
    GRBLParserState,
    GRBLStatus,
    parse_parameters,
    parse_parser_state,
    parse_status_report,
)
from ..drivers.positioning.xyz_stage import (
    XYZ_CAPABILITIES,
    XYZ_CONFIG,
    XYZ_STATE,
    XYZ_Stage,
)
from ..drivers.power.usb_power import USBPower
from .abstract.device_base import Resettable, requires_connection
from .abstract.tty_device import TTYDevice


class GRBLHAL_CONTROLLER(TTYDevice, Resettable, USBPower, XYZ_Stage):
    """Interface for controlling a GRBLHAL-based CNC controller."""

    def __init__(self, tty_or_id: str) -> None:
        """Initialize the GRBLHAL controller.

        Args:
            tty_or_id: The TTY device or identifier for the controller.
        """
        TTYDevice.__init__(self, tty_or_id)  # resolves tty_or_id to self._tty
        USBPower.__init__(self, self._tty)
        self.serial = LinuxTTY(self._tty)
        XYZ_Stage.__init__(self)

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #
    def connect(self) -> None:
        r"""Connect to the GRBL controller and perform initialization.

        In addition to opening the serial connection, this method:
        - Connects to TTY interface
        - Sends wake-up sequence (\\r\\n\\r\\n)
        - Flushes any startup messages
        """
        self.serial.connect()

        time.sleep(2)  # GRBL boot
        self.serial.write(b"\r\n\r\n")  # Wake up
        time.sleep(0.5)
        self.serial.flush_input()

        self.reset()

    def disconnect(self) -> None:
        """Close the serial connection to the GRBL controller."""
        return self.serial.disconnect()

    @property
    def is_connected(self) -> bool:
        """The connection status of the GRBL controller."""
        return self.serial.is_connected

    @requires_connection
    def reset(self) -> None:
        """Reset GRBL controller (0x18 command and initialize WCOs).

        Halt all motion, clear the planner buffer, and re-initialize the system state.
        Reset all WCOs to 0 and switch to WCO 1.
        """
        self.send_realtime(b"\x18")

        # Allow controller time to re-initialize before checking status
        time.sleep(1.0)
        self.serial.flush_input()  # Clear out the startup messages from the reset

        # Check if machine woke up or reset into an Alarm state
        if self.get_state() == XYZ_STATE.ALARM:
            logging.warning(
                "Machine in Alarm state after reset. Attempting to unlock..."
            )
            self.unlock_alarm()

        # TODO: Factory reset all EEPROM parameters (optional)
        # self.send_gcode("$RST=*")
        # time.sleep(1.0) # Allow controller time to write to EEPROM and re-initialize
        # self.serial.flush_input() # Clear out the startup messages from the reset

        # Zero out all WCOs and switch to WCO 1 to ensure same state on startup
        for i in range(1, self.capabilities.supported_number_of_wcs + 1):
            self.set_wco([0.0, 0.0, 0.0], coordinate_system=i)

        if self.get_wcos() != [[0.0, 0.0, 0.0]] * (
            self.capabilities.supported_number_of_wcs + 1
        ):
            raise RuntimeError("Failed to zero out WCOs.")

        self.active_coordinate_system = 1
        if self.active_coordinate_system != 1:
            raise RuntimeError("Failed to switch to work coordinate system 1.")

    # ---------------------------------------------------------------------------- #
    #                            XYZ_Stage Base Methods                            #
    # ---------------------------------------------------------------------------- #
    _capabilities = XYZ_CAPABILITIES(
        supports_individual_axis_homing=True,
        supported_number_of_wcs=9,
        supports_wcs_rotation=False,
        # TODO: get from grblhal config
        max_travel=(194, 344, -64),  # TODO: Z axis is negative (0 to -64)
        max_accel=(0, 0, 0),
        max_feedrate=(0, 0, 0),
    )

    _configuration = XYZ_CONFIG(
        default_feedrate=6000.0,  # TODO
        default_rapid_feedrate=6000.0,  # TODO
        default_axis_sequence=["xyz"],
        default_z_hop=False,
        default_z_hop_height=0.0,
    )

    @property
    @override
    def capabilities(self) -> XYZ_CAPABILITIES:
        return self._capabilities

    @property
    @override
    def configuration(self) -> XYZ_CONFIG:
        return self._configuration

    def home(self, axes: str | None = None, timeout: float = 30.0) -> None:
        """Execute a homing cycle to establish the machine's absolute physical origin.

        This method commands the controller to move the specified axes until they
        trigger their physical limit switches. A global timeout is enforced
        across the entire homing sequence (including waiting for the machine to
        become idle afterwards) to prevent infinite blocking.

        Args:
            axes: The specific axes to home (e.g., "X", "YZ"). If ``None``,
                the controller will run its default sequence to home all axes.
                Defaults to None.
            timeout: The maximum total time in seconds allowed for the entire
                homing process to complete. Defaults to 30.0.

        Raises:
            RuntimeError: If specific axes are provided but the machine's
                configuration does not support individual axis homing.
            TimeoutError: If the homing sequence takes longer than the
                specified timeout budget.
        """
        start_time = time.perf_counter()

        def get_remaining_timeout() -> float:
            elapsed = time.perf_counter() - start_time
            remaining = timeout - elapsed
            if remaining <= 0:
                raise TimeoutError(f"Homing sequence timed out after {timeout} seconds")
            return remaining

        if axes:
            if not self.capabilities.supports_individual_axis_homing:
                raise RuntimeError(
                    "Homing failed: machine does not support individual axis homing!"
                )

            for axis in axes.upper():
                # Calculate remaining time for this specific command
                self.send_gcode(f"$H{axis}", timeout=get_remaining_timeout())
        else:
            # Home all axes
            self.send_gcode("$H", timeout=get_remaining_timeout())

        # Wait for the machine to finish moves and return to Idle
        # This uses the remaining fraction of the original 20.0s budget
        self.wait_until_idle(timeout=get_remaining_timeout())

    def is_homed(self, timeout: float = 10.0) -> bool:
        """Check if the machine has been homed.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 10.0.

        Returns:
            True if the home position is valid, False otherwise.
        """
        try:
            params = self._get_parameters(timeout=timeout)
            return bool(params.home_valid)
        except Exception:
            return False

    def move(
        self,
        position: list[float | None],
        feedrate: float | None = None,
        absolute: bool = True,
        axis_sequence: list[str] | None = None,
        z_hop: bool | None = None,
        z_hop_height: float | None = None,
        blocking: bool = True,
        rapid: bool = False,  # GRBL specific
    ) -> None:
        """Execute a coordinated move.

        Args:
            position: Target position [x, y, z]. Use None for axes that should not move.
            feedrate: Feedrate in mm/min.
                Defaults to
                :attr:`self.configuration.default_feedrate <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_feedrate>` or
                :attr:`self.configuration.default_rapid_feedrate <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_rapid_feedrate>`
                depending on ``rapid``.
            absolute: If True, use absolute positioning (G90),
                else use relative positioning (G91).
            axis_sequence: Sequence of axes to move. e.g.: ["xy", "z"].
                If None, :attr:`self.configuration.default_axis_sequence <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_axis_sequence>` is used.
                If ``z_hop`` is enabled, it will be prioritized over ``axis_sequence``.
            z_hop: If True, moves Z to ``z_hop_height`` before moving X/Y.
                Defaults to :attr:`self.configuration.default_z_hop <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_z_hop>`.
            z_hop_height: Z height to move to before moving X/Y.
                If None, uses :attr:`self.configuration.default_z_hop_height <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_z_hop_height>`.
                Always in machine coordinates (MPos) and only used if ``z_hop`` is True.
            blocking: If True, blocks Python execution until the physical
                motion is complete. Defaults to True.


            rapid: If True, use rapid move (G0 instead of G1)
                and :attr:`self.configuration.default_rapid_feedrate <faultsmith.drivers.positioning.xyz_stage.XYZ_CONFIG.default_rapid_feedrate>` as default.

        Notes:
            - If current coordinate system is machine (0), G53 is prepended.
            - G53 is applied as a non-modal modifier to the motion command.
            - Safe and unsafe zones are validated individually for each sub-move defined
                by axis_sequence and z_hop_safe. If a safety error is raised, earlier
                sub-moves may have already been executed by the machine!
        """  # noqa: W505
        # Check if the machine is in an Alarm state before attempting a move
        if self.get_state() == XYZ_STATE.ALARM:
            raise RuntimeError(
                "Cannot execute move: Machine is in an Alarm state. "
                "Please clear the alarm before moving."
            )

        # Validate that machine is homed
        if not self.is_homed():
            raise RuntimeError("All 3 axis need to be homed before performing a move.")

        # Validate position
        if len(position) != 3:
            raise ValueError("position must be of length 3. Use None to skip an axis.")
        for i, pos in enumerate(position):
            if pos is not None and not isinstance(pos, (int, float)):
                raise ValueError(f"position[{i}] must be of type int, float or None.")
            if isinstance(pos, int):
                position[i] = float(pos)

        # Validate axis_sequence
        if axis_sequence is None:
            axis_sequence = self.configuration.default_axis_sequence
        else:
            axis_sequence = [group.lower() for group in axis_sequence]
            found_axes = {char for group in axis_sequence for char in group}
            if not {"x", "y", "z"}.issubset(found_axes):
                raise ValueError("axis_sequence must contain x, y, and z.")
            if len(found_axes) != 3:
                raise ValueError("axis_sequence must contain x, y, and z exactly once.")

        # Feedrate
        if feedrate is None:
            if rapid:
                feedrate = self.configuration.default_rapid_feedrate
            else:
                feedrate = self.configuration.default_feedrate

        # Z_Hop
        if z_hop is None:
            z_hop = self.configuration.default_z_hop
        if z_hop_height is None:
            z_hop_height = self.configuration.default_z_hop_height

        # Check if there is movement in x, y
        has_x_y = (position[0] is not None and (absolute or position[0] != 0)) or (
            position[1] is not None and (absolute or position[1] != 0)
        )

        if has_x_y:
            if z_hop:
                if z_hop_height is None:
                    raise RuntimeError("z_hop is True but z_hop_height is not set.")
                # Get current Z position
                current_z = self.get_mpos()[2]

                # Adjust Z position to compensate z_hop
                target_z_pos = position[2]
                if target_z_pos is None:
                    if absolute:
                        position[2] = current_z
                    else:
                        position[2] = current_z - z_hop_height
                else:
                    if not absolute:
                        position[2] = current_z - z_hop_height + target_z_pos

                # Follow axis_sequence for x and y but ensure that z is moved last
                for i, group in enumerate(axis_sequence):
                    axis_sequence[i] = group.replace("z", "")
                axis_sequence.append("z")

                # Move to safe Z height
                self._validate_move_path(
                    [None, None, z_hop_height], absolute=True, coordinate_system=0
                )
                self.send_gcode(f"G53 G0 G90 Z{z_hop_height:.4f}")
                self.wait_until_idle()  # Wait until z_hop height is reached

        if len(axis_sequence) > 1:
            for axes_group in axis_sequence:
                sub_pos: list[float | None] = [None, None, None]
                if "x" in axes_group:
                    sub_pos[0] = position[0]
                if "y" in axes_group:
                    sub_pos[1] = position[1]
                if "z" in axes_group:
                    sub_pos[2] = position[2]

                if any(p is not None for p in sub_pos):
                    self.move(
                        position=sub_pos,
                        feedrate=feedrate,
                        rapid=rapid,
                        absolute=absolute,
                        axis_sequence=["xyz"],
                        z_hop=False,
                        blocking=False,  # Queue up the whole sequence instantly
                    )

            # Wait for the final motion sequence to complete
            if blocking:
                self.wait_until_idle()
            return

        commands: list[str] = []

        if absolute and self.active_coordinate_system == 0:
            commands.append("G53")  # machine coordinates

        commands.append("G90" if absolute else "G91")  # absolute / incremental
        commands.append("G0" if rapid else "G1")  # rapid / linear

        if not rapid and feedrate is not None:
            commands.append(f"F{feedrate}")  # feedrate

        axes_labels = ["X", "Y", "Z"]
        should_move = False
        for i, val in enumerate(position):
            if val is not None:
                commands.append(f"{axes_labels[i]}{val:.4f}")
                should_move = True

        if not should_move:
            return

        self._validate_move_path(position, absolute, self.active_coordinate_system)

        command_string = " ".join(commands)
        self.send_gcode(command_string)

        # Wait for the final motion sequence to complete
        if blocking:
            self.wait_until_idle()

    def get_mpos(self, timeout: float = 2.0) -> list[float]:
        """Get the current machine position.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            Current machine position [X, Y, Z]
        """
        self.wait_until_idle()

        status = self._get_status(timeout=timeout)
        if not isinstance(status.mpos, list) or len(status.mpos) != 3:
            raise RuntimeError(f"Machine position `{status.mpos}` is invalid.")
        return status.mpos

    def get_wpos(self, timeout: float = 2.0) -> list[float]:
        """Get the current work position.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            Current work position [X, Y, Z]
        """
        mpos = self.get_mpos(timeout=timeout)
        active_cs = self.active_coordinate_system
        wcos = self.get_wcos(timeout=timeout)

        wco = wcos[active_cs]
        if not isinstance(wco, list) or len(wco) != 3:
            raise RuntimeError(
                f"Work coordinate offset for WCS {active_cs} is invalid."
            )

        return [m - w for m, w in zip(mpos, wco)]

    def get_wcos(
        self, timeout: float = 2.0
    ) -> list[list[float] | None]:  # TODO: WCOMixin
        """Fetch all available Work Coordinate System offsets.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            List of coordinate system offsets.
                The first entry is always [0,0,0] for the machine coordinate system.
        """
        params = self._get_parameters(timeout=timeout)
        wcos: list[list[float] | None] = [
            [0, 0, 0],
            params.G54,
            params.G55,
            params.G56,
            params.G57,
            params.G58,
            params.G59,
            params.G59_1,
            params.G59_2,
            params.G59_3,
        ]
        return wcos[: (self.capabilities.supported_number_of_wcs + 1)]

    def set_wco(
        self,
        offset: list[float | None],
        coordinate_system: int | None = None,
    ) -> None:
        """Set the Work Coordinate Offset (WCO) for a coordinate system.

        Uses ``G10 L2`` to write the offset directly into the controller's
        non-volatile WCS table without moving the machine.

        Args:
            offset: Desired [X, Y, Z] WCO values. Pass ``None`` for any axis
                to leave that axis's offset unchanged.
            coordinate_system: Target WCS number (1-9).
                Defaults to the currently active coordinate system.

        Raises:
            ValueError: If coordinate_system is 0 (machine) or out of range,
                or if offset is not length 3.
        """
        self.wait_until_idle()

        if coordinate_system is None:
            coordinate_system = self.active_coordinate_system

        self._validate_wcs(coordinate_system)

        if len(offset) != 3:
            raise ValueError(
                "Offset must contain x, y, and z offsets. Use None to skip an axis."
            )

        axes_labels = ["X", "Y", "Z"]
        axis_parts = [
            f"{axes_labels[i]}{v:.4f}" for i, v in enumerate(offset) if v is not None
        ]

        if not axis_parts:
            return  # nothing to change

        # G10 L2 P<n>: set WCS n offset (P1 = G54, …, P9 = G59.3)
        self.send_gcode(f"G10 L2 P{coordinate_system} {' '.join(axis_parts)}")

    @property
    def active_coordinate_system(self) -> int:
        """The currently active Work Coordinate System (WCS) index.

        Returns:
            The active coordinate system (0-:attr:`self.capabilities.supported_number_of_wcs <faultsmith.drivers.positioning.xyz_stage.XYZ_CAPABILITIES.supported_number_of_wcs>`).

        Raises:
            RuntimeError: If an unknown coordinate system is reported by the controller.
            ValueError: If an unsupported coordinate system is provided.
        """  # noqa: W505
        parser_state = self._get_parser_state(timeout=2.0)
        coord_sys = parser_state.coordinate_system
        if coord_sys in WCS_CODES:
            coord_sys_index = WCS_CODES.index(coord_sys)
            return coord_sys_index
        raise RuntimeError(
            f"Unknown coordinate system reported by controller: {coord_sys}"
        )

    @active_coordinate_system.setter
    def active_coordinate_system(self, coordinate_system: int) -> None:
        if (
            coordinate_system < 0
            or coordinate_system > self.capabilities.supported_number_of_wcs
        ):
            raise ValueError(
                f"Coordinate system {coordinate_system} is not supported. "
                f"This controller only supports WCS 0 - {self.capabilities.supported_number_of_wcs}."
            )

        if coordinate_system != 0:
            self.send_gcode(WCS_CODES[coordinate_system], timeout=2.0)

    def get_state(self, timeout: float = 2.0) -> XYZ_STATE:
        """Get the current operational state of the machine.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            The current state (IDLE, BUSY, or ALARM).
        """
        status = self._get_status(timeout=timeout)
        if not status.state or not isinstance(status.state, str):
            raise RuntimeError(
                f"Machine state is unavailable or invalid: {status.state}"
            )

        if status.state == "Idle":
            return XYZ_STATE.IDLE
        elif status.state in ("Run", "Jog", "Home", "Hold"):
            return XYZ_STATE.BUSY
        else:
            return XYZ_STATE.ALARM

    def wait_until_idle(self, timeout: float = 10.0) -> None:
        """Block until the controller reports 'Idle' state or timeout is reached.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 10.0.

        Raises:
            TimeoutError: If the controller does not become idle in time.
        """
        if timeout == 0:  # No timeout case
            while self.get_state() != XYZ_STATE.IDLE:
                time.sleep(0.1)
            return

        start_time = time.perf_counter()
        while True:
            elapsed = time.perf_counter() - start_time
            remaining_seconds = timeout - elapsed
            if remaining_seconds <= 0:
                raise TimeoutError(
                    f"Controller failed to reach 'Idle' state within {timeout}."
                )

            if self.get_state(timeout=remaining_seconds) == XYZ_STATE.IDLE:
                return

            time.sleep(min(0.1, remaining_seconds))

    # ---------------------------------------------------------------------------- #
    #                              Controller Specific                             #
    # ---------------------------------------------------------------------------- #
    def unlock_alarm(self) -> None:
        """Unlock the GRBL alarm state.

        Raises:
            RuntimeError: If unlocking the alarm fails.
        """
        try:
            self.send_realtime(b"\x18")
            self.send_gcode("$X")
            self.wait_until_idle()
        except Exception as err:
            raise RuntimeError(
                "Failed to unlock alarm. "
                "The controller may be in an unsafe state."
                "Power cycling the machine may be required to clear the alarm."
            ) from err

    def send_gcode(
        self, command: str, wait_ok: bool = True, timeout: float = 2.0
    ) -> list[str] | None:
        """Send a G-code or GRBL command over the buffered command channel.

        Args:
            command: G-code or GRBL command (e.g., 'G1 X10').
            wait_ok: If True, block until 'ok' or 'error' is received.
                Defaults to True.
            timeout: Timeout in seconds
                Only used when ``wait_ok`` is True. Defaults to 2.0.

        Returns:
            All response lines received until 'ok',
                or None if ``wait_ok`` is False.

        Raises:
            RuntimeError: If the controller returns an error response.

        Notes:
            Commands are queued and executed in order by the GRBL planner.
        """
        self.serial.write_line(command)

        if not wait_ok:
            return None

        lines: list[str] = []
        start_time = time.perf_counter()
        deadline = start_time + timeout

        while time.perf_counter() < deadline:
            line = (
                self.serial.read_line(timeout=(deadline - time.perf_counter()) * 1000)
                .decode("latin-1")
                .strip()
            )
            if line is None:
                time.sleep(0.01)
                continue
            if line == "ok":
                return lines

            lines.append(line)

            if line.startswith("error:"):
                raise RuntimeError(f"GRBL rejected command '{command}' with `{line}`")

            if line.startswith("ALARM"):
                if "ALARM:2" in line:
                    raise RuntimeError(
                        "G-Code motion target exceeds machine travel. "
                        "Machine position safely retained. "
                        "Alarm state may be unlocked with `unlock_alarm()`"
                    )

                # Fallback for other types of ALARM signals
                raise RuntimeError(f"GRBL command '{command}' triggered alarm `{line}`")

        raise TimeoutError(f"Timeout waiting for response to command: {command}.")

    def send_realtime(
        self, cmd: bytes, wait_ok: bool = False, timeout: float = 2.0
    ) -> None:
        r"""Send a realtime command directly to the controller.

        Realtime commands bypass the planner buffer and are executed immediately.

        Args:
            cmd: Single-byte realtime command.
            wait_ok: If True, block until 'ok' or 'error' is received.
                Defaults to False.
            timeout: Timeout in seconds.
                Only used when ``wait_ok`` is True. Defaults to 2.0.

        Raises:
            ValueError: If cmd is not exactly one byte.
            TimeoutError: GRBL did not answer with "ok" or "error:" within timeout.
            RuntimeError: GRBL responded with error message.

        Examples:
                b'?'  -> status report
                b'!'  -> feed hold
                b'~'  -> resume
                b'\\x18' -> soft reset
        """
        if len(cmd) != 1:
            raise ValueError("Realtime commands must be single byte")
        self.serial.write(cmd)

        if wait_ok:
            try:
                raw_resp = self.serial.read_until(
                    ["ok\r\n", "ok\n", "error:"], timeout=timeout
                )

            except TimeoutError:
                raise TimeoutError(
                    f"Timeout waiting for response to realtime command: {cmd}"
                ) from None

            if raw_resp.endswith(b"error:"):
                # Read the rest of the error line
                error_remainder = self.serial.read_until(b"\n", timeout=1.0)

                # Combine, decode, and extract just the error string?
                full_error_bytes = raw_resp + error_remainder
                error_str = full_error_bytes.decode("latin-1").strip()

                # Isolate the GRBL error from any preceding garbage
                clean_err_msg = error_str[error_str.find("error:") :]

                raise RuntimeError(
                    f"GRBL rejected realtime command {cmd} with `{clean_err_msg}`"
                )

    # ---------------------------------------------------------------------------- #
    #                                Private Helpers                               #
    # ---------------------------------------------------------------------------- #
    def _get_status(self, timeout: float = 1.0) -> GRBLStatus:
        """Request a status report from the controller.

        Sends the realtime '?' command and then reads until a status
        string (`<...>`) is received or timeout is reached.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 1.0.

        Returns:
            The most recently parsed status object.
        """
        self.send_realtime(b"?")

        raw_resp = self.serial.read_until(
            [
                # Predicate checks if the last read line contains a <...>\n or <...>\r\n
                lambda b: b.endswith(b">\n")
                or b.endswith(b">\r\n")
                and b.rfind(b"<", b.rfind(b"\n", 0, -2) + 1) != -1,
                b"error:",
            ],
            timeout=timeout * 1000,
        )
        if raw_resp.endswith(b"error:"):
            # Read the rest of the error line
            error_remainder = self.serial.read_until(b"\n", timeout=1.0)

            # Combine, decode, and extract just the error string?
            full_error_bytes = raw_resp + error_remainder
            error_str = full_error_bytes.decode("latin-1").strip()

            # Isolate the GRBL error from any preceding garbage
            clean_err_msg = error_str[error_str.find("error:") :]

            raise RuntimeError(
                f"GRBL rejected status check (`?`) with `{clean_err_msg}`"
            )

        # Isolate status report
        start_idx = raw_resp.rfind(b"<")
        status_line = raw_resp[start_idx:].decode("latin-1").strip()
        parsed_status = parse_status_report(status_line)

        return parsed_status

    def _get_parser_state(self, timeout: float = 2.0) -> GRBLParserState:
        """Request and parse the G-code parser state via the $G command.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            Fully populated parser state dataclass.

        Example::

            state = controller.get_parser_state()
            print(state.coordinate_system)   # e.g. 'G54'
            print(state.distance_mode)       # e.g. 'G90'
            print(state.feedrate)            # e.g. 500.0
        """
        lines = self.send_gcode("$G", wait_ok=True, timeout=timeout) or []
        gc_line = next(
            (line for line in lines if line.startswith("[GC:") and line.endswith("]")),
            None,
        )
        if gc_line is None:
            raise RuntimeError("'$G' received 'ok' but no [GC:...] line was found.")
        return parse_parser_state(gc_line)

    def _get_parameters(self, timeout: float = 2.0) -> GRBLParameters:
        """Request and parse all G-code parameters via the $# command.

        Args:
            timeout: Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            Populated dataclass with all parsed fields.
                Fields absent from the controller response remain None.

        Example response from controller::

            [G54:0.000,0.000,0.000]
            [G55:0.000,0.000,0.000]
            [G56:0.000,0.000,0.000]
            [G57:0.000,0.000,0.000]
            [G58:0.000,0.000,0.000]
            [G59:0.000,0.000,0.000]
            [G28:0.000,0.000,0.000]
            [G30:0.000,0.000,0.000]
            [G92:0.000,0.000,0.000]
            [TLO:0.000]
            [PRB:0.000,0.000,0.000:0]
            ok
        """
        lines = self.send_gcode("$#", wait_ok=True, timeout=timeout) or []
        return parse_parameters(lines)

    def _validate_move_path(
        self,
        target_pos: list[float | None],
        absolute: bool = True,
        coordinate_system: int | None = None,
    ) -> None:
        """Validate a linear move against configured safe and unsafe zones.

        Converts the requested move into an absolute Machine Coordinate (MPos) segment,
        then uses geometric intersection matching to ensure all path intrusions into an
        unsafe zone are fully exempted by overlapping safe zones.

        Notes:
            Only safe when all axes move with the same speed, acceleration and
            deceleration. This function is only meant to be called from the
            ``move`` method.

        Args:
            target_pos: The requested target position or offset
                [X, Y, Z]. None indicates that the axis is not involved in the move.
            absolute: True if target_pos contains absolute position,
                False if relative to current position. Defaults to True.
            coordinate_system: Coordinate system of target_pos.
                - 0: Machine coordinates (MPos)
                - 1-9: Work Coordinate Systems (WCS)
                - None (Default): Use currently active coordinate system

        Raises:
            RuntimeError: If the move intersects an unsafe zone
                that is not overridden by a safe zone.
        """
        # Short-circuit return if there are no unsafe zones configured to collide with
        if not self.unsafe_zones:
            return

        # Extract the exact starting location in Machine Coordinates
        current_mpos = self.get_mpos()
        target_mpos = current_mpos.copy()

        # Calculate the absolute target Machine Coordinate position
        if absolute:
            if coordinate_system is None:
                coordinate_system = self.active_coordinate_system

            # coordinate system 0 is machine coordinates
            if coordinate_system == 0:
                for i, val in enumerate(target_pos):
                    if val is not None:
                        target_mpos[i] = val
            else:
                # Retrieve the active WCO to convert WPos to MPos
                wco = self.get_wcos()[coordinate_system]
                if wco is None:
                    raise RuntimeError(
                        f"Work Coordinate Offset for WCS {coordinate_system} is not set or unavailable."
                    )

                # Apply the WCO shift: MPos = WPos + WCO
                for i, val in enumerate(target_pos):
                    if val is not None:
                        target_mpos[i] = val + wco[i]
        else:
            # For incremental moves, just add the offset vector to the current mpos
            for i, val in enumerate(target_pos):
                if val is not None:
                    target_mpos[i] = current_mpos[i] + val

        if self._is_move_unsafe(current_mpos, target_mpos):
            raise RuntimeError(
                f"Move from mpos: {current_mpos} to {target_mpos} intersects an unsafe zone that is not entirely overridden by a safe zone."
            )
