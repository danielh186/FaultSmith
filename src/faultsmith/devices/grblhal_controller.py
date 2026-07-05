# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Interface for controlling a GRBLHAL-based CNC motion controller.

Provides a robust, object-oriented API for managing serial communication, executing
G-Code commands, and querying real-time positions/states. Core features include
automatic coordinate system resolution, advanced boundary collision avoidance utilizing
mathematically defined safe/unsafe regions, and integrated Z-hop safety for complex
hardware movements.
"""

__doc_title__ = "grblHAL Controller"

import time
from typing import Any, Optional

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
from ..drivers.positioning.xyz_stage import XYZ_CAPABILITIES, XYZ_CONFIG, XYZ_Stage
from ..drivers.power.usb_power import USBPower
from .abstract.device_base import Resettable, requires_connection
from .abstract.tty_device import TTYDevice


class GRBLHAL_CONTROLLER(TTYDevice, Resettable, USBPower, XYZ_Stage):
    """Interface for controlling a GRBLHAL-based CNC controller."""

    capabilities = XYZ_CAPABILITIES(
        supports_individual_axis_homing=True,
        supported_number_of_wcs=9,
        supports_wcs_rotation=False,
        # TODO: get from grblhal config
        max_travel=(194, 344, -64),  # TODO: Z axis is negative (0 to -64)
        max_accel=(0, 0, 0),
        default_accel=(0, 0, 0),
        max_feedrate=(0, 0, 0),
    )

    configuration = XYZ_CONFIG(
        feedrate=6000.0,  # TODO
        rapid_feedrate=6000.0,  # TODO
        # min_safe_z_height=capabilities.max_travel[2],
        min_safe_z_height=None,
        # TODO: use as defaults for move command!
        move_absolute=True,
        move_rapid=False,
        move_z_hop_safe=True,
        move_axis_sequence=["xyz"],
    )

    def __init__(self, tty_or_id: str) -> None:
        """Initialize the GRBLHAL controller.

        Args:
            tty_or_id (str): The TTY device or identifier for the controller.
        """
        TTYDevice.__init__(self, tty_or_id)  # resolves tty_or_id to self._tty
        USBPower.__init__(self, self._tty)
        self.ser = LinuxTTY(self._tty)
        XYZ_Stage.__init__(self)

    def _handle_error(
        self,
        error: Exception,
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Handler function for errors raised by a device's methods.

        This method is the heart of the automated error-handling system. It is
        automatically invoked by the `@handle_device_errors` decorator whenever
        a wrapped method or property raises an exception. It allows subclasses
        to define specific recovery logic, silence non-critical errors, or
        translate raw hardware errors into meaningful context.

        The methods and property setters/getters of all classes that inherit
        from the ``Device`` base class are automatically wrapped by the
        ``handle_device_errors`` decorator.

        This decorator will then call the device's ``handle_error`` method
        (this method), if existant. The decorator interprets the outcome of
        this method to decide the fate of the original function call:

        1. **Suppression (Return Strategy):**
        If this method returns a value (including `None`), the error is
        considered 'Resolved'. The original function call is terminated
        early, and the caller receives whatever value this handler returns.

        2. **Escalation (Raise Strategy):**
        If this method raises an exception (via a bare `raise` or by
        raising a new error type), the decorator catches that exception
        and wraps it in a `DeviceError`. This preserves the traceback
        while adding device-specific metadata.


        Args:
            error (Exception): The original exception caught by the decorator.
            func_name (str | None): The name of the method or property that
                the error was caught from. Defaults to None.
            func_args (tuple[Any, ...]): The arguments passed to the method.
                Defaults to an empty tuple.
            func_kwargs (dict[str, Any] | None): The keyword arguments passed to
                the method. Defaults to None.

        Returns:
            Any: A fallback value provided to the original caller if the
                error is suppressed.

        Raises:
            Exception: The original error or a new translated error.
                Will be wrapped in a ``DeviceError`` by the decorator.

        Example::

            def _handle_error(self, error, func_name):
                msg = str(error).lower()

                # 1. Recover and return a fallback
                if "timeout" in msg and func_name == "is_connected":
                    return False

                # 2. Translate to a more descriptive error
                if "timeout" in msg:
                    # We use the captured func_name to provide high-level context
                    raise ConnectionError(
                        f"The {self.__class__.__name__} timed out during '{func_name}'."
                        f"Check physical connections and power."
                    ) from error

                # 3. Fallback: Re-raise to ensure the error is reported
                # as a DeviceError instead of being accidentally silenced.
                raise
        """
        # ruff: noqa: DOC502
        # TODO: implement error handling
        # - machine not homed
        # - move out of machine bounds
        # - ...
        raise
        return None

    # ---------------------------------------------------------------------------- #
    #                                  Connection                                  #
    # ---------------------------------------------------------------------------- #
    # TODO: generalize to mixin -> xyz_stage.py

    def disconnect(self) -> None:
        """Close the serial connection to the GRBL controller."""
        return self.ser.disconnect()

    @property
    def is_connected(self) -> bool:
        """Check if the GRBL controller is connected."""
        return self.ser.is_connected

    @requires_connection  # TODO
    def reset(self) -> None:
        """Reset GRBL controller (0x18 command and initialize WCOs).

        Halt all motion, clear the planner buffer, and re-initialize the system state.
        Reset all WCOs to 0 and switch to WCO 1.
        """
        self.send_realtime(b"\x18")

        # TODO: Factory reset all EEPROM parameters (optional)
        # self.send_gcode("$RST=*")
        # time.sleep(1.0) # Allow controller time to write to EEPROM and re-initialize
        # self.ser.flush_input() # Clear out the startup messages from the reset reboot

        # Zero out all WCOs and switch to WCO 1 to ensure same state on startup
        for i in range(1, self.capabilities.supported_number_of_wcs + 1):
            self.set_wco([0.0, 0.0, 0.0], coordinate_system=i)

        if self.get_wcos() != [[0.0, 0.0, 0.0]] * (
            self.capabilities.supported_number_of_wcs + 1
        ):
            raise RuntimeError("Failed to zero out WCOs.")

        self._switch_coordinate_system(1)
        if self._get_active_coordinate_system() != 1:
            raise RuntimeError("Failed to switch to work coordinate system 1.")

    def unlock_alarm(self) -> None:
        try:
            self.send_realtime(b"\x18")
            self.send_gcode("$X")
            self.wait_until_idle()
        except:
            raise RuntimeError(
                "Failed to unlock alarm. "
                "The controller may be in an unsafe state."
                "Power cycling the machine may be required to clear the alarm."
            )

    def connect(self) -> None:
        r"""Connect to the GRBL controller and perform initialization.

        In addition to opening the serial connection, this method:
        - Connects to TTY interface
        - Sends wake-up sequence (\\r\\n\\r\\n)
        - Flushes any startup messages
        """
        self.ser.connect()

        time.sleep(2)  # GRBL boot
        self.ser.write(b"\r\n\r\n")  # Wake up
        time.sleep(0.5)
        self.ser.flush_input()

        self.reset()

    def wait_until_idle(self, timeout: float = 10.0) -> None:
        """Block until the controller reports 'Idle' state or timeout is reached.

        Args:
            timeout (float, optional): Timeout in seconds.
                No timeout if 0. Defaults to 10.0.

        Raises:
            TimeoutError: If the controller does not become idle in time.
        """
        if timeout == 0:  # No timeout case
            while self.get_status().state != "Idle":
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

            status = self.get_status(timeout=remaining_seconds)
            if status.state == "Idle":
                return

            time.sleep(min(0.1, remaining_seconds))

    # ---------------------------------------------------------------------------- #
    #                         State & Configuration Queries                        #
    # ---------------------------------------------------------------------------- #

    def get_status(self, timeout: float = 1.0) -> GRBLStatus:
        """Request a status report from the controller.

        Sends the realtime '?' command and then reads until a status
        string (`<...>`) is received or timeout is reached.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 1.0.

        Returns:
            GRBLStatus: The most recently parsed status object.
        """
        self.send_realtime(b"?")

        raw_resp = self.ser.read_until(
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
            error_remainder = self.ser.read_until(b"\n", timeout=1.0)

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

    def get_mpos(self, timeout: float = 2.0) -> list[float]:

        """Get the current machine position.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 2.0.

        Returns:
            list[float]: Current machine position [X, Y, Z]
        """
        # TODO:  should probably add wait_until_idle here since this uses get_status (realtime command)
        # If get_mpos is executed rigth after non-blocking move, this will create problems!!!
        self.wait_until_idle()
        status = self.get_status(timeout=timeout)
        if not isinstance(status.mpos, list) or len(status.mpos) != 3:
            raise RuntimeError(f"Machine position `{status.mpos}` is invalid.")
        return status.mpos

    def get_state(self, timeout: float = 2.0) -> str:
        """Get the current operational state of the machine.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 2.0.

        Returns:
            str: The current state (e.g., 'Idle', 'Run', 'Alarm').
        """
        status = self.get_status(timeout=timeout)
        if not status.state or not isinstance(status.state, str):
            raise RuntimeError(
                f"Machine state is unavailable or invalid: {status.state}"
            )
        return status.state

    def is_homed(self, timeout: float = 10.0) -> bool:
        """Check if the machine has been homed.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 10.0.

        Returns:
            bool: True if the home position is valid, False otherwise.
        """
        try:
            params = self.get_parameters(timeout=timeout)
            return bool(params.home_valid)
        except Exception:
            return False

    def get_parameters(self, timeout: float = 2.0) -> GRBLParameters:
        """Request and parse all G-code parameters via the $# command.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 2.0.

        Returns:
            GRBLParameters: Populated dataclass with all parsed fields.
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

    def get_wcos(self, timeout: float = 2.0) -> list[Optional[list[float]]]:
        """Fetch all available Work Coordinate System offsets.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 2.0.

        Returns:
            list[Optional[list[float]]]: List of coordinate system offsets.
                The first entry is always [0,0,0] for the machine coordinate system.
        """
        params = self.get_parameters(timeout=timeout)
        wcos: list[Optional[list[float]]] = [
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

    def get_parser_state(self, timeout: float = 2.0) -> GRBLParserState:
        """Request and parse the G-code parser state via the $G command.

        Args:
            timeout (float, optional): Timeout in seconds
                No timeout if 0. Defaults to 2.0.

        Returns:
            GRBLParserState: Fully populated parser state dataclass.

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

    # ---------------------------------------------------------------------------- #
    #                                 Communication                                #
    # ---------------------------------------------------------------------------- #

    def send_gcode(
        self, command: str, wait_ok: bool = True, timeout: float = 2.0
    ) -> Optional[list[str]]:
        """Send a G-code or GRBL command over the buffered command channel.

        Args:
            command (str): G-code or GRBL command (e.g., 'G1 X10').
            wait_ok (bool, optional): If True, block until 'ok' or 'error' is received.
                Defaults to True.
            timeout (float, optional): Timeout in seconds
                Only used when ``wait_ok`` is True. Defaults to 2.0.

        Returns:
            Optional[list[str]]: All response lines received until 'ok',
                or None if ``wait_ok`` is False.

        Raises:
            RuntimeError: If the controller returns an error response.

        Notes:
            Commands are queued and executed in order by the GRBL planner.
        """
        self.ser.write_line(command)

        if not wait_ok:
            return None

        lines: list[str] = []
        start_time = time.perf_counter()
        deadline = start_time + timeout

        while time.perf_counter() < deadline:
            line = (
                self.ser.read_line(timeout=(deadline - time.perf_counter()) * 1000)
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
            cmd (bytes): Single-byte realtime command.
            wait_ok (bool, optional): If True, block until 'ok' or 'error' is received.
                Defaults to False.
            timeout (float, optional): Timeout in seconds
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
        self.ser.write(cmd)

        if wait_ok:
            try:
                raw_resp = self.ser.read_until(
                    ["ok\r\n", "ok\n", "error:"], timeout=timeout
                )

            except TimeoutError:
                raise TimeoutError(
                    f"Timeout waiting for response to realtime command: {cmd}"
                ) from None

            if raw_resp.endswith(b"error:"):
                # Read the rest of the error line
                error_remainder = self.ser.read_until(b"\n", timeout=1.0)

                # Combine, decode, and extract just the error string?
                full_error_bytes = raw_resp + error_remainder
                error_str = full_error_bytes.decode("latin-1").strip()

                # Isolate the GRBL error from any preceding garbage
                clean_err_msg = error_str[error_str.find("error:") :]

                raise RuntimeError(
                    f"GRBL rejected realtime command {cmd} with `{clean_err_msg}`"
                )

    # ---------------------------------------------------------------------------- #
    #                                 SAFETY                                       #
    # ---------------------------------------------------------------------------- #
    def _validate_move_path(
        self,
        target_pos: list[Optional[float]],
        absolute: bool = True,
        coordinate_system: Optional[int] = None,
    ) -> None:
        """Validate a linear move against configured safe and unsafe zones.

        Converts the requested move into an absolute Machine Coordinate (MPos) segment,
        then uses geometric intersection matching to ensure all path intrusions into an
        unsafe zone are fully exempted by overlapping safe zones.

        Args:
            target_pos(list[Optional[float]]): The requested target position or offset
                [X, Y, Z]. None indicates that the axis is not involved in the move.
            absolute(bool, optional): True if target_pos contains absolute position,
                False if relative to current position. Defaults to True.
            coordinate_system(Optional[int]): Coordinate system of target_pos.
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

    # ---------------------------------------------------------------------------- #
    #                                MOTION CONTROL                                #
    # ---------------------------------------------------------------------------- #

    def home(self, axes: Optional[str] = None, timeout: float = 30.0) -> None:
        """Execute homing cycle with a global timeout for the entire process."""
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

    def move(
        self,
        position: list[Optional[float]],
        feedrate: Optional[float] = None,
        rapid: bool = False,
        absolute: bool = True,
        axis_sequence: Optional[list[str]] = None,
        z_hop_safe: bool = True,
        blocking: bool = True,
    ) -> None:
        """Execute a coordinated move.

        Args:
            position (list[Optional[float]]): Target [X, Y, Z] position.
                Use None to skip an axis.
            feedrate (Optional[float]): Feedrate in mm/min.
                Defaults to ``feedrate`` or ``rapid_feedrate``
                from ``self.configuration``.
            rapid (bool): If True, use rapid move (G0) and different default feedrate.
            absolute (bool): If True, use absolute positioning (G90),
                else use relative positioning (G91).
            axis_sequence (Optional[list[str]]): Sequence of axes to move.
                e.g.: ["xy", "z"]. ``z_hop_safe`` is prioritized over ``axis_sequence``.
            z_hop_safe (bool): If True, moves Z to safe height before X/Y.
                Defaults to True.
            blocking (bool): If True, blocks Python execution until the physical
                motion is complete. Defaults to True.

        Notes:
            - If current coordinate system is machine (0), G53 is prepended.
            - G53 is applied as a non-modal modifier to the motion command.
            - Safe and unsafe zones are validated individually for each sub-move defined
                by axis_sequence and z_hop_safe. If a safety error is raised, earlier
                sub-moves may have already been executed by the machine!
        """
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
            axis_sequence = ["xyz"]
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
                feedrate = self.configuration.rapid_feedrate
            else:
                feedrate = self.configuration.feedrate

        # Check if there is movement in x, y
        has_x_y = (position[0] is not None and (absolute or position[0] != 0)) or (
            position[1] is not None and (absolute or position[1] != 0)
        )

        min_safe_z_height = self.configuration.min_safe_z_height
        if has_x_y:
            if z_hop_safe:
                if min_safe_z_height is None:
                    raise RuntimeError(
                        "z_hop_safe is True but min_safe_z_height is not set."
                    )
                # Get current Z position
                current_z = self.get_mpos()[2]

                # Adjust Z position to compensate z_hop
                target_z_pos = position[2]
                if target_z_pos is None:
                    if absolute:
                        position[2] = current_z
                    else:
                        position[2] = current_z - min_safe_z_height
                else:
                    if not absolute:
                        position[2] = current_z - min_safe_z_height + target_z_pos

                # Follow axis_sequence for x and y but ensure that z is moved last
                for i, group in enumerate(axis_sequence):
                    axis_sequence[i] = group.replace("z", "")
                axis_sequence.append("z")

                # Move to safe Z height
                self._validate_move_path(
                    [None, None, min_safe_z_height], absolute=True, coordinate_system=0
                )
                self.send_gcode(f"G53 G0 G90 Z{min_safe_z_height:.4f}")
                self.wait_until_idle()  # Wait until z_hop height is reached

            elif min_safe_z_height is not None:
                current_z = self.get_mpos()[2]

                if current_z < min_safe_z_height:
                    raise RuntimeError(
                        f"Unsafe to move X/Y: Z is at {current_z:.4f}, but min_safe_z_height is {min_safe_z_height:.4f}"
                    )

        if len(axis_sequence) > 1:
            for axes_group in axis_sequence:
                sub_pos: list[Optional[float]] = [None, None, None]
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
                        z_hop_safe=False,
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

    # ---------------------------------------------------------------------------- #
    #                              COORDINATE SYSTEMS                              #
    # ---------------------------------------------------------------------------- #

    @property
    def active_coordinate_system(self) -> int:
        """Get the active coordinate system.

        Returns:
            int: The active coordinate system (0-``self.capabilities.number_of_wcos``).
        """
        return self._get_active_coordinate_system()

    @active_coordinate_system.setter
    def active_coordinate_system(self, coordinate_system: int) -> None:
        """Set the active coordinate system.

        Args:
            coordinate_system (int): The coordinate system to set
                (0-``self.capabilities.number_of_wcos``).
        """
        self._switch_coordinate_system(coordinate_system)

    def _get_active_coordinate_system(self, timeout: float = 2.0) -> int:
        """Get the active coordinate system.

        Args:
            timeout (float, optional): Timeout in seconds.
                No timeout if 0. Defaults to 2.0.

        Returns:
            int: The active coordinate system (0-``self.capabilities.number_of_wcos``).
        """
        parser_state = self.get_parser_state(timeout=timeout)
        coord_sys = parser_state.coordinate_system
        if coord_sys in WCS_CODES:
            coord_sys_index = WCS_CODES.index(coord_sys)
            return coord_sys_index
        raise RuntimeError(
            f"Unknown coordinate system reported by controller: {coord_sys}"
        )

    def _switch_coordinate_system(
        self, coordinate_system: int, timeout: float = 2.0
    ) -> None:
        """Switch to a different coordinate system.

        Args:
            coordinate_system (int): The coordinate system to switch to
                (0-``self.capabilities.number_of_wcos``).
            timeout (float, optional): Timeout in seconds.
                No timeout if 0. Defaults to 2.0.
        """
        if (
            coordinate_system < 0
            or coordinate_system > self.capabilities.supported_number_of_wcs
        ):
            raise ValueError(
                f"Coordinate system {coordinate_system} is not supported. "
                f"This controller only supports WCS 0 - {self.capabilities.supported_number_of_wcs}."
            )

        if coordinate_system != 0:
            self.send_gcode(WCS_CODES[coordinate_system], timeout=timeout)

    def _validate_coordinate_system(self, coordinate_system: int) -> None:
        """Validate that the coordinate system index is valid.

        Args:
            coordinate_system (int): The coordinate system index to validate.

        Raises:
            ValueError: If the coordinate system index is out of range.
        """
        if (
            coordinate_system < 0
            or coordinate_system > self.capabilities.supported_number_of_wcs
        ):
            raise ValueError(
                f"Coordinate system {coordinate_system} is not supported. "
                f"This controller only supports WCS 0 - {self.capabilities.supported_number_of_wcs}."
            )

    def _validate_wcs(self, coordinate_system: int) -> None:
        """Validate that the coordinate system is a WCS.

        Args:
            coordinate_system (int): The coordinate system index to validate.

        Raises:
            ValueError: If the coordinate system index is not a valid WCS.
        """
        self._validate_coordinate_system(coordinate_system)
        if coordinate_system == 0:
            raise ValueError(
                "0 is reserved for machine coordinates and is not a valid WCS index. "
                f"Choose a WCS (1-{self.capabilities.supported_number_of_wcs}) instead."
            )

    def set_wco(
        self,
        offset: list[Optional[float]],
        coordinate_system: Optional[int] = None,
    ) -> None:
        """Set the Work Coordinate Offset (WCO) for a coordinate system.

        Uses ``G10 L2`` to write the offset directly into the controller's
        non-volatile WCS table without moving the machine.

        The relationship between positions is::

            WPos = MPos - WCO  #TODO is this correct or is it #WCO ??

        so setting the WCO changes how the controller reports work-position
        without altering physical machine position.

        Args:
            offset (list[Optional[float]]): Desired [X, Y, Z] WCO values
                expressed in machine coordinates. Pass ``None`` for any axis
                to leave that axis's offset unchanged.
            coordinate_system (Optional[int]): Target WCS number (1-9).
                Defaults to the currently active coordinate system.

        Raises:
            ValueError: If coordinate_system is 0 (machine) or out of range,
                or if offset is not length 3.
        """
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

    def set_mpos(
        self,
        position: list[Optional[float]],
        coordinate_system: Optional[int] = None,
    ) -> None:
        """Define the current machine position as a specific work position.

        Computes and applies a WCO so that the controller's current MPos
        maps to *position* in the target WCS::

            WCO = MPos - desired_WPos

        This is the programmatic equivalent of "touching off": after this
        call, querying WPos will return *position* for every axis specified.

        Args:
            position (list[Optional[float]]): Desired [X, Y, Z] work-position
                values at the current machine location. Pass ``None`` for any
                axis to leave that axis's WCO unchanged.
            coordinate_system (Optional[int]): Target WCS (1-9). Defaults to
                the currently active coordinate system.

        Example::

            # The machine is somewhere in space. Declare "you are now at
            # X=0 Y=0 Z=0 in WCS 1 (G54)".
            controller.set_mpos([0.0, 0.0, 0.0], coordinate_system=1)
        """
        self.wait_until_idle()
        if coordinate_system is None:
            coordinate_system = self.active_coordinate_system

        self._validate_wcs(coordinate_system)

        if len(position) != 3:
            raise ValueError("position must be of length 3. Use None to skip an axis.")

        # Retrieve current absolute machine position
        current_mpos = self.get_mpos()

        offset: list[Optional[float]] = [None, None, None]
        for i, desired_wpos in enumerate(position):
            if desired_wpos is not None:
                offset[i] = current_mpos[i] - desired_wpos

        self.set_wco(offset, coordinate_system)
