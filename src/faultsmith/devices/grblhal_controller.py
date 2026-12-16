# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Device controller for grblHAL / GRBL-based CNC positioning stages.

This module provides :class:`GrblHalController`, implementing
:class:`~faultsmith.drivers.positioning.xyz_stage.XYZStage` over a
:class:`~faultsmith.drivers.communication.serial.serial_base.SerialInterface`
(defaulting to :class:`~faultsmith.drivers.communication.serial.linux_tty.LinuxTTY`).

Non-Destructive Connection & Explicit Reset
-------------------------------------------
:meth:`GrblHalController.connect` is intentionally **non-destructive**: it opens
the serial link, wakes the controller, drains any startup banner, queries ``$$``
settings to populate :attr:`~GrblHalController.capabilities`, and verifies that
status reports include machine position (``MPos``). It does **not** issue a soft
reset (``0x18``), unlock active alarms, or wipe saved Work Coordinate Offsets
(``G54``–``G59.3``).

Call :meth:`GrblHalController.reset` explicitly when you want a soft reset.
By default, :meth:`~GrblHalController.reset` unlocks any post-reset alarm
(``$X``), zeroes all Work Coordinate Offsets (``G54``–``G59.3``), and selects
WCS 1 (``G54``). Note that ``$X`` does **not** mark the stage as homed —
:meth:`~GrblHalController.move` still raises
:class:`~faultsmith.drivers.positioning.xyz_stage.NotHomedError` until
:meth:`~GrblHalController.home` is run — whereas raw
:meth:`~GrblHalController.send_gcode` calls are no longer firmware-locked.
Pass ``clear_wcos=False`` or ``unlock_alarm=False`` to opt out.

Compatibility Warning
---------------------
While this controller is designed and tested for **grblHAL**, it may also work
with other GRBL-compatible firmwares. Because firmware builds and machine
configurations (axis directions, limit switches, ``$10`` status masks) vary
widely, always validate behavior with low speed and clear travel before running
automated campaigns.

.. danger::
    This software commands physical hardware that can move with significant
    force and speed. Always verify limit switches, soft limits, and safety
    zones before executing automated motion.
"""

from __future__ import annotations

__doc_title__ = "grblHAL Controller"

import os
import time
from collections.abc import Sequence
from typing import ClassVar, override

from faultsmith.core import (
    DeviceError,
    NotConnectedError,
    requires_connection,
    tag_errors,
    validate_finite_real,
    validate_non_negative_finite,
    validate_positive_finite,
)
from faultsmith.devices.abstract import Device, Resettable
from faultsmith.drivers.communication.serial import LinuxTTY, SerialInterface
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.drivers.positioning import (
    WCS_CODES,
    AlarmError,
    GRBLParameters,
    GRBLParserState,
    GRBLSettings,
    GRBLStatus,
    NotHomedError,
    Point3D,
    StageState,
    XYZStage,
    XYZStageCapabilities,
    XYZStageConfig,
    parse_parameters,
    parse_parser_state,
    parse_settings,
    parse_status_report,
    plan_move_segments,
    validate_axis_sequence,
    validate_optional_point3d,
)
from faultsmith.drivers.power.power_switch import PowerSwitch
from faultsmith.log import fmt

#: GRBL base states classified as actively busy rather than idle or alarmed.
_BUSY_STATES: frozenset[str] = frozenset({"Run", "Jog", "Home", "Hold"})

#: Valid single-axis identifiers accepted by :meth:`GrblHalController.home`.
_HOMING_AXES: frozenset[str] = frozenset({"X", "Y", "Z"})


def _derive_device_id(
    port: USBPort | str | os.PathLike[str] | SerialInterface,
) -> str:
    """Derive a concise device identifier string from ``port``.

    Args:
        port: USB port, path/ID string, or pre-built :class:`SerialInterface`.

    Returns:
        Identifier string for :class:`~faultsmith.devices.abstract.Device`.
    """
    if isinstance(port, USBPort):
        return port.name
    if isinstance(port, SerialInterface):
        inner = port.port
        if isinstance(inner, USBPort):
            return inner.name
        if isinstance(inner, (str, os.PathLike)):
            return os.fspath(inner).strip()
        return ""
    return os.fspath(port).strip()


class GrblHalController(Device, Resettable, XYZStage):
    """Controller for grblHAL / GRBL-based 3-axis CNC positioning stages."""

    #: Default serial baudrate for grblHAL controllers.
    DEFAULT_BAUDRATE: ClassVar[int] = 115200

    #: Default timeout in seconds for standard G-code / status queries.
    DEFAULT_COMMAND_TIMEOUT: ClassVar[float] = 2.0

    #: Default timeout in seconds for waiting until motion completes.
    DEFAULT_MOTION_TIMEOUT: ClassVar[float] = 30.0

    #: Default timeout in seconds for homing cycles.
    DEFAULT_HOMING_TIMEOUT: ClassVar[float] = 60.0

    #: Default delay in seconds after opening serial before sending wake-up.
    DEFAULT_BOOT_DELAY: ClassVar[float] = 2.0

    #: Default delay in seconds after wake-up before flushing startup banner.
    DEFAULT_WAKE_DELAY: ClassVar[float] = 0.5

    #: Default delay in seconds after soft reset (``0x18``) before flushing.
    DEFAULT_RESET_DELAY: ClassVar[float] = 1.0

    #: Number of Work Coordinate Systems supported by grblHAL (``G54``–``G59.3``).
    SUPPORTED_NUMBER_OF_WCS: ClassVar[int] = 9

    #: Physical USB port when constructed from a :class:`USBPort`, else ``None``.
    _usb_port: USBPort | None

    #: Underlying serial transport used for GRBL communication.
    _serial: SerialInterface

    #: Immutable motion defaults for :meth:`move`.
    _config: XYZStageConfig

    #: Optional caller-supplied capabilities fallback/override.
    _configured_capabilities: XYZStageCapabilities | None

    #: Active capabilities populated from ``$$`` on :meth:`connect`.
    _capabilities: XYZStageCapabilities | None

    #: Most recently queried ``$$`` controller settings, or ``None``.
    _settings: GRBLSettings | None

    #: Whether coordinate system ``0`` (machine coordinates) is currently selected.
    _machine_coords_selected: bool

    def __init__(
        self,
        port: USBPort | str | os.PathLike[str] | SerialInterface,
        *,
        baudrate: int = DEFAULT_BAUDRATE,
        power: PowerSwitch | None = None,
        config: XYZStageConfig | None = None,
        capabilities: XYZStageCapabilities | None = None,
        command_timeout: float = DEFAULT_COMMAND_TIMEOUT,
        motion_timeout: float = DEFAULT_MOTION_TIMEOUT,
        homing_timeout: float = DEFAULT_HOMING_TIMEOUT,
        boot_delay: float = DEFAULT_BOOT_DELAY,
        wake_delay: float = DEFAULT_WAKE_DELAY,
        reset_delay: float = DEFAULT_RESET_DELAY,
        poll_interval: float = 0.05,
        label: str | None = None,
    ) -> None:
        """Initialize the grblHAL controller without opening hardware I/O.

        Args:
            port: Physical :class:`~faultsmith.drivers.misc.usb_utils.USBPort`,
                TTY device path or USB serial ID string, or an existing
                :class:`~faultsmith.drivers.communication.serial.serial_base.SerialInterface`
                instance (useful for custom transports or deterministic tests).
            baudrate: Serial baudrate in bits per second (ignored when a
                :class:`SerialInterface` is passed). Defaults to ``115200``.
            power: Optional controllable power switch attached to this device.
                Defaults to ``None``.
            config: Optional :class:`XYZStageConfig` defining default feedrates,
                axis sequence, and Z-hop settings. Defaults to
                ``XYZStageConfig()``.
            capabilities: Optional fallback :class:`XYZStageCapabilities` used
                when ``$$`` settings do not report travel bounds. Defaults to
                ``None``.
            command_timeout: Default timeout in seconds for G-code and status
                queries. Defaults to ``2.0``.
            motion_timeout: Default timeout in seconds for
                :meth:`wait_until_idle`. Defaults to ``30.0``.
            homing_timeout: Default timeout in seconds for :meth:`home`.
                Defaults to ``60.0``.
            boot_delay: Seconds to wait after opening the serial port before
                sending the wake-up sequence. Defaults to ``2.0``.
            wake_delay: Seconds to wait after wake-up before flushing the
                startup banner. Defaults to ``0.5``.
            reset_delay: Seconds to wait after soft reset (``0x18``) before
                flushing startup output. Defaults to ``1.0``.
            poll_interval: Seconds between status polls in
                :meth:`wait_until_idle`. Defaults to ``0.05``.
            label: Optional custom logger label. Defaults to ``None``.

        Raises:
            TypeError: If ``config`` or ``capabilities`` has an invalid type.
            ValueError: If any timeout or delay parameter is invalid.
        """
        self._command_timeout = validate_positive_finite(
            command_timeout, "command_timeout"
        )
        self._motion_timeout = validate_positive_finite(
            motion_timeout, "motion_timeout"
        )
        self._homing_timeout = validate_positive_finite(
            homing_timeout, "homing_timeout"
        )
        self._boot_delay = validate_non_negative_finite(boot_delay, "boot_delay")
        self._wake_delay = validate_non_negative_finite(wake_delay, "wake_delay")
        self._reset_delay = validate_non_negative_finite(reset_delay, "reset_delay")
        self._poll_interval = validate_positive_finite(poll_interval, "poll_interval")

        if config is not None and not isinstance(config, XYZStageConfig):
            raise TypeError(
                f"config must be an XYZStageConfig or None, got {type(config).__name__}."
            )
        if capabilities is not None and not isinstance(
            capabilities, XYZStageCapabilities
        ):
            raise TypeError(
                "capabilities must be an XYZStageCapabilities or None, "
                f"got {type(capabilities).__name__}."
            )

        Device.__init__(self, id=_derive_device_id(port), label=label)
        XYZStage.__init__(self)

        if isinstance(port, SerialInterface):
            self._serial = port
            self._usb_port = port.usb_port if isinstance(port, LinuxTTY) else None
        else:
            self._usb_port = port if isinstance(port, USBPort) else None
            self._serial = LinuxTTY(
                port,
                baudrate=baudrate,
                read_timeout=self._command_timeout,
                write_timeout=self._command_timeout,
            )

        self.power = power
        self._config = config if config is not None else XYZStageConfig()
        self._configured_capabilities = capabilities
        self._capabilities = capabilities
        self._settings = None
        self._machine_coords_selected = False

    # ------------------------------------------------------------------------ #
    #                             Read-Only Info                               #
    # ------------------------------------------------------------------------ #

    @property
    def usb_port(self) -> USBPort | None:
        """Physical :class:`USBPort` bound to this controller, if any."""
        return self._usb_port

    @property
    def tty(self) -> str | None:
        """Resolved ``/dev/tty*`` path when using :class:`LinuxTTY`, else ``None``."""
        if isinstance(self._serial, LinuxTTY):
            return self._serial.tty
        return None

    @property
    def baudrate(self) -> int:
        """Configured serial baudrate in bits per second."""
        return self._serial.baudrate

    @property
    def settings(self) -> GRBLSettings | None:
        """Most recently queried ``$$`` controller settings, or ``None``."""
        return self._settings

    # ------------------------------------------------------------------------ #
    #                            Device Lifecycle                              #
    # ------------------------------------------------------------------------ #

    @property
    @override
    def is_connected(self) -> bool:
        """Whether the underlying serial transport is connected."""
        return self._serial.is_connected

    @tag_errors
    @override
    def connect(self) -> None:
        r"""Open the serial connection and query controller capabilities.

        This method is intentionally **non-destructive**: it wakes GRBL with
        ``\r\n\r\n``, drains any startup banner, queries ``$$`` settings to
        populate :attr:`capabilities`, and verifies that ``$10`` reports
        ``MPos``. It does **not** send a soft reset (``0x18``), unlock active
        alarms, or modify saved Work Coordinate Offsets (``G54``–``G59.3``).

        Raises:
            ~faultsmith.core.errors.DeviceError: If the controller is
                configured to report ``WPos`` instead of ``MPos``, or if travel
                bounds cannot be determined.
        """
        if self.is_connected:
            return

        self._serial.connect()
        try:
            if self._boot_delay > 0:
                time.sleep(self._boot_delay)
            self._serial.write(b"\r\n\r\n")
            if self._wake_delay > 0:
                time.sleep(self._wake_delay)
            self._serial.flush_input()

            settings = self.get_settings()
            if settings.reports_mpos is False:
                raise DeviceError(
                    self,
                    "Controller is configured to report WPos instead of MPos "
                    "($10 bit 0 is 0). Enable MPos reporting (e.g. '$10=511').",
                )

            self._settings = settings
            self._capabilities = self._build_capabilities(settings)
            self._machine_coords_selected = False
        except Exception:
            self._serial.disconnect()
            raise

        self._logger.info(fmt.State("disconnected", "connected"))

    def _build_capabilities(self, settings: GRBLSettings) -> XYZStageCapabilities:
        """Construct :class:`XYZStageCapabilities` from ``$$`` settings.

        Args:
            settings: Parsed ``$$`` controller settings.

        Returns:
            Populated :class:`XYZStageCapabilities`.

        Raises:
            ~faultsmith.core.errors.DeviceError: If neither ``$$`` nor
                constructor fallback provides ``max_travel``.
        """
        fallback = self._configured_capabilities
        max_travel = settings.max_travel or (
            fallback.max_travel if fallback is not None else None
        )
        if max_travel is None:
            raise DeviceError(
                self,
                "Controller '$$' settings did not report axis travel bounds "
                "($130-$132) and no fallback capabilities were configured.",
            )
        max_accel = settings.max_accel or (
            fallback.max_accel if fallback is not None else None
        )
        max_feedrate = settings.max_feedrate or (
            fallback.max_feedrate if fallback is not None else None
        )
        return XYZStageCapabilities(
            supports_individual_axis_homing=(
                fallback.supports_individual_axis_homing
                if fallback is not None
                else True
            ),
            supported_number_of_wcs=(
                fallback.supported_number_of_wcs
                if fallback is not None
                else self.SUPPORTED_NUMBER_OF_WCS
            ),
            supports_wcs_rotation=(
                fallback.supports_wcs_rotation if fallback is not None else False
            ),
            max_travel=max_travel,
            max_accel=max_accel,
            max_feedrate=max_feedrate,
        )

    @tag_errors
    @override
    def disconnect(self) -> None:
        """Close the serial connection cleanly."""
        self._serial.disconnect()
        self._logger.info(fmt.State("connected", "disconnected"))

    @requires_connection
    @override
    def reset(
        self,
        *,
        clear_wcos: bool = True,
        unlock_alarm: bool = True,
    ) -> None:
        """Soft-reset the grblHAL controller (``0x18``).

        Halts all motion, clears the planner buffer, and re-initializes the
        firmware state. By default, any post-reset alarm is unlocked via ``$X``,
        all Work Coordinate Offsets (``G54``–``G59.3``) are zeroed, and WCS 1
        (``G54``) is selected.

        Unlocking with ``$X`` does **not** mark axes as homed, so
        :meth:`move` still raises
        :class:`~faultsmith.drivers.positioning.xyz_stage.NotHomedError` until
        :meth:`home` runs; however, raw :meth:`send_gcode` commands are no
        longer blocked by the firmware's alarm lock. Pass ``clear_wcos=False``
        and/or ``unlock_alarm=False`` to preserve offsets or keep alarms active.

        Args:
            clear_wcos: If ``True``, zero all WCS offsets (``G54``–``G59.3``)
                and switch to WCS 1 after reset. Defaults to ``True``.
            unlock_alarm: If ``True`` and the controller wakes into
                :attr:`StageState.ALARM`, send ``$X`` to unlock it before
                clearing WCS offsets. Defaults to ``True``.

        Raises:
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If
                ``clear_wcos`` is ``True`` while the controller is still in
                :attr:`StageState.ALARM` (``unlock_alarm=False``), because
                ``G10`` is locked in that state.
        """
        self._logger.warning(fmt.Safety("Soft-resetting grblHAL controller (0x18)"))
        self.send_realtime(b"\x18")
        if self._reset_delay > 0:
            time.sleep(self._reset_delay)
        self._serial.flush_input()
        self._machine_coords_selected = False

        in_alarm = self.state == StageState.ALARM
        if unlock_alarm and in_alarm:
            self._logger.warning(
                fmt.Safety("Controller in Alarm state after reset; unlocking ($X)")
            )
            self.unlock_alarm(soft_reset=False)
            in_alarm = False

        if clear_wcos:
            if in_alarm:
                raise AlarmError(
                    "Cannot clear Work Coordinate Offsets while the controller "
                    "is in Alarm state. Use unlock_alarm=True or clear_wcos=False."
                )
            self.clear_wcos()
            self.active_coordinate_system = 1

    @requires_connection
    def clear_wcos(self) -> None:
        """Zero all Work Coordinate Offsets (``G54``–``G59.3``) and verify readback.

        Raises:
            ~faultsmith.core.errors.DeviceError: If readback after zeroing does
                not match ``(0.0, 0.0, 0.0)`` for all supported WCS indices.
        """
        max_wcs = self.capabilities.supported_number_of_wcs
        for wcs in range(1, max_wcs + 1):
            self.set_wco((0.0, 0.0, 0.0), coordinate_system=wcs)

        expected = tuple((0.0, 0.0, 0.0) for _ in range(max_wcs + 1))
        if self.get_wcos() != expected:
            raise DeviceError(self, "Failed to verify zeroed Work Coordinate Offsets.")

    # ------------------------------------------------------------------------ #
    #                          XYZStage Interface                              #
    # ------------------------------------------------------------------------ #

    @property
    @override
    def capabilities(self) -> XYZStageCapabilities:
        """Frozen hardware capabilities queried from ``$$`` on :meth:`connect`."""
        if self._capabilities is None:
            raise NotConnectedError(
                self,
                "capabilities are populated from controller settings on connect()",
            )
        return self._capabilities

    @property
    @override
    def configuration(self) -> XYZStageConfig:
        """Immutable motion defaults for this controller."""
        return self._config

    @property
    @requires_connection
    @override
    def is_homed(self) -> bool:
        """Whether all three primary axes (X, Y, Z) are currently homed."""
        params = self.get_parameters()
        return params.home_valid

    @property
    @requires_connection
    @override
    def state(self) -> StageState:
        """Current operational state mapped from GRBL real-time status."""
        status = self.get_status()
        if status.state == "Idle":
            return StageState.IDLE
        if status.state in _BUSY_STATES:
            return StageState.BUSY
        return StageState.ALARM

    @requires_connection
    @override
    def home(self, axes: str | None = None, *, timeout: float | None = None) -> None:
        """Execute a homing cycle for all axes or a specified subset.

        Args:
            axes: Optional string of axis letters (e.g. ``"X"``, ``"XY"``).
                Homes all axes (``$H``) when ``None``. Defaults to ``None``.
            timeout: Total time budget in seconds for the homing sequence.
                Uses the configured homing timeout when ``None``. Defaults to
                ``None``.

        Raises:
            ValueError: If ``axes`` is empty, contains invalid axis letters,
                or ``timeout`` is non-positive/non-finite.
            ~faultsmith.core.errors.DeviceError: If single-axis homing is
                requested on a controller that does not support it.
            TimeoutError: If homing exceeds ``timeout``.
        """
        timeout_s = validate_positive_finite(
            self._homing_timeout if timeout is None else timeout, "timeout"
        )
        deadline = time.monotonic() + timeout_s

        def _remaining() -> float:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"Homing sequence timed out after {timeout_s:.3f}s.")
            return rem

        if axes is not None:
            if not isinstance(axes, str) or not axes.strip():
                raise ValueError("axes must be a non-empty string of 'X', 'Y', 'Z'.")
            normalized = axes.strip().upper()
            if any(ch not in _HOMING_AXES for ch in normalized):
                raise ValueError(
                    f"Invalid homing axes {axes!r}; expected characters from 'XYZ'."
                )
            if not self.capabilities.supports_individual_axis_homing:
                raise DeviceError(
                    self, "Controller does not support individual axis homing."
                )
            seen: list[str] = []
            for axis in normalized:
                if axis not in seen:
                    seen.append(axis)
                    self.send_gcode(f"$H{axis}", timeout=_remaining())
        else:
            self.send_gcode("$H", timeout=_remaining())

        self.wait_until_idle(timeout=_remaining())

    @requires_connection
    @override
    def wait_until_idle(self, *, timeout: float | None = None) -> None:
        """Block until the controller reports :attr:`StageState.IDLE`.

        Args:
            timeout: Maximum seconds to wait. Uses the configured motion
                timeout when ``None``. Defaults to ``None``.

        Raises:
            ValueError: If ``timeout`` is non-positive or non-finite.
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If the
                controller enters :attr:`StageState.ALARM` while waiting.
            TimeoutError: If the controller does not reach ``IDLE`` before
                ``timeout`` expires.
        """
        timeout_s = validate_positive_finite(
            self._motion_timeout if timeout is None else timeout, "timeout"
        )
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Controller did not reach Idle state within {timeout_s:.3f}s."
                )
            status = self.get_status(timeout=remaining)
            if status.state == "Idle":
                return
            if status.state not in _BUSY_STATES:
                detail = (
                    f"{status.state}:{status.substate}"
                    if status.substate is not None
                    else status.state
                )
                raise AlarmError(
                    f"Controller entered non-idle alarm/interlock state '{detail}' "
                    "while waiting for idle."
                )
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(self._poll_interval, remaining))

    @requires_connection
    @override
    def stop(self) -> None:
        """Immediately halt all stage motion via GRBL soft reset (``0x18``)."""
        self._logger.warning(fmt.Safety("Emergency stop requested (0x18)"))
        self.send_realtime(b"\x18")
        if self._reset_delay > 0:
            time.sleep(self._reset_delay)
        self._serial.flush_input()

    @requires_connection
    def feed_hold(self) -> None:
        """Send the GRBL real-time feed-hold command (``!``)."""
        self.send_realtime(b"!")

    @requires_connection
    def resume(self) -> None:
        """Send the GRBL real-time cycle-start/resume command (``~``)."""
        self.send_realtime(b"~")

    def _require_no_extra_offsets(self) -> None:
        """Reject active ``G92`` and tool length offsets.

        GRBL adds both on top of the ``G5x`` offset, but this driver only
        tracks ``G5x``. Moving or reading work positions with them active would
        make the safety-checked path differ from the real one.

        Raises:
            ~faultsmith.core.errors.DeviceError: If ``G92`` or a tool length
                offset (``TLO``) is non-zero.
        """
        params = self.get_parameters()
        if params.G92 is not None and any(v != 0.0 for v in params.G92):
            raise DeviceError(
                self,
                f"G92 offset {params.G92} is active and unsupported. "
                "Clear it with 'G92.1' via send_gcode().",
            )
        if params.TLO is not None and any(v != 0.0 for v in params.TLO):
            raise DeviceError(
                self,
                f"Tool length offset {params.TLO} is active and unsupported. "
                "Clear it with 'G49' via send_gcode().",
            )

    @requires_connection
    @override
    def move(
        self,
        position: Sequence[float | None],
        *,
        feedrate: float | None = None,
        absolute: bool = True,
        axis_sequence: Sequence[str] | None = None,
        z_hop: bool | None = None,
        z_hop_height: float | None = None,
        blocking: bool = True,
        rapid: bool = False,
    ) -> None:
        """Plan, safety-check, and execute a coordinated stage move.

        Every segment of the planned trajectory (including Z-hop lift,
        sequential axis groups, and Z-hop descent) is validated against all
        configured safety zones **before** any G-code is transmitted.

        Args:
            position: Target ``(x, y, z)`` coordinates (absolute) or offsets
                (relative) in mm. Pass ``None`` for axes that should not move.
            feedrate: Linear feedrate in mm/min. Defaults to
                :attr:`XYZStageConfig.default_feedrate` (or
                :attr:`XYZStageConfig.default_rapid_feedrate` if ``rapid``).
            absolute: ``True`` for absolute coordinates, ``False`` for relative
                displacement. Defaults to ``True``.
            axis_sequence: Optional sequence of axis groups (e.g.
                ``("xy", "z")``). Defaults to
                :attr:`XYZStageConfig.default_axis_sequence`.
            z_hop: Whether to lift Z to ``z_hop_height`` before XY movement.
                Defaults to :attr:`XYZStageConfig.default_z_hop`.
            z_hop_height: Safe Z height in machine coordinates (MPos, mm).
                Defaults to :attr:`XYZStageConfig.default_z_hop_height`.
            blocking: If ``True``, block until motion completes. If ``False``,
                return after queuing; the next :meth:`move` then waits for
                the stage to become idle before planning. Defaults to
                ``True``.
            rapid: If ``True``, use rapid motion (``G0``) instead of linear
                (``G1``). Defaults to ``False``.

        Raises:
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If the
                controller is in :attr:`StageState.ALARM`.
            ~faultsmith.drivers.positioning.xyz_stage.NotHomedError: If the
                stage is not homed.
            ~faultsmith.drivers.positioning.xyz_stage.OutOfTravelError: If any
                planned segment ends outside the machine travel range (no
                motion commands are sent).
            ~faultsmith.drivers.positioning.xyz_stage.SafetyZoneError: If any
                planned segment intersects an unexempted unsafe zone (no motion
                commands are sent).
            ValueError: If ``position``, ``feedrate``, ``axis_sequence``, or
                ``z_hop_height`` is invalid.
            ~faultsmith.core.errors.DeviceError: If the active WCS offset is
                unavailable, or a ``G92`` / tool length offset is active.
            TimeoutError: If a previous motion does not finish in time.
        """
        target = validate_optional_point3d(position, "position")
        seq = (
            self._config.default_axis_sequence
            if axis_sequence is None
            else validate_axis_sequence(axis_sequence, "axis_sequence")
        )
        eff_feedrate = (
            (
                self._config.default_rapid_feedrate
                if rapid
                else self._config.default_feedrate
            )
            if feedrate is None
            else validate_positive_finite(feedrate, "feedrate")
        )
        eff_z_hop = self._config.default_z_hop if z_hop is None else bool(z_hop)
        eff_z_hop_height = (
            self._config.default_z_hop_height
            if z_hop_height is None
            else validate_finite_real(z_hop_height, "z_hop_height", allow_negative=True)
        )

        if self.state == StageState.ALARM:
            raise AlarmError(
                "Cannot execute move while controller is in Alarm state. "
                "Clear the alarm with unlock_alarm() first."
            )
        if not self.is_homed:
            raise NotHomedError("All 3 axes must be homed before executing a move.")

        # Queued G-code runs only after earlier motion ends, so plan and
        # safety-check from the position where the stage will actually start.
        self.wait_until_idle()

        active_cs = self.active_coordinate_system
        machine_coords = active_cs == 0
        start_mpos = self.get_mpos()
        if machine_coords:
            wco: Point3D = (0.0, 0.0, 0.0)
        else:
            self._require_no_extra_offsets()
            raw_wco = self.get_wcos()[active_cs]
            if raw_wco is None:
                raise DeviceError(
                    self, f"Work Coordinate Offset for WCS {active_cs} is unavailable."
                )
            wco = raw_wco

        segments = plan_move_segments(
            start_mpos,
            target,
            absolute=absolute,
            wco=wco,
            axis_sequence=seq,
            z_hop=eff_z_hop,
            z_hop_height=eff_z_hop_height,
            rapid=rapid,
            machine_coordinates=machine_coords,
        )
        if not segments:
            return

        self._validate_segments_in_workspace(segments)
        self._validate_segments_safe(segments)

        axis_names = ("X", "Y", "Z")
        for seg in segments:
            tokens: list[str] = []
            if seg.machine_coordinates:
                tokens.append("G53")
            tokens.append("G90")
            tokens.append("G0" if seg.rapid else "G1")
            if not seg.rapid:
                tokens.append(f"F{eff_feedrate:.4f}")
            for i, axis_char in enumerate("xyz"):
                if axis_char in seg.axes:
                    coord = (
                        seg.end_mpos[i]
                        if seg.machine_coordinates
                        else seg.end_mpos[i] - wco[i]
                    )
                    tokens.append(f"{axis_names[i]}{coord:.4f}")
            self.send_gcode(" ".join(tokens))

        if blocking:
            self.wait_until_idle()

    @requires_connection
    @override
    def get_mpos(self, *, timeout: float | None = None) -> Point3D:
        """Query the current Machine Position (MPos) without waiting for idle.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Current machine position ``(x, y, z)`` in mm.

        Raises:
            ~faultsmith.core.errors.DeviceError: If the status report does not
                contain ``MPos``.
        """
        status = self.get_status(timeout=timeout)
        if status.mpos is None:
            raise DeviceError(
                self,
                "Status report did not include MPos. Verify '$10' enables MPos reporting.",
            )
        return status.mpos

    @requires_connection
    @override
    def get_wpos(self, *, timeout: float | None = None) -> Point3D:
        """Query the current Work Position (WPos) without waiting for idle.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Current work position ``(x, y, z)`` in mm.

        Raises:
            ~faultsmith.core.errors.DeviceError: If ``MPos`` or the active WCS
                offset is unavailable, or a ``G92`` / tool length offset is
                active.
        """
        mpos = self.get_mpos(timeout=timeout)
        active_cs = self.active_coordinate_system
        if active_cs == 0:
            return mpos
        self._require_no_extra_offsets()
        wco = self.get_wcos(timeout=timeout)[active_cs]
        if wco is None:
            raise DeviceError(
                self, f"Work Coordinate Offset for WCS {active_cs} is unavailable."
            )
        return (mpos[0] - wco[0], mpos[1] - wco[1], mpos[2] - wco[2])

    @requires_connection
    @override
    def get_wcos(self, *, timeout: float | None = None) -> tuple[Point3D | None, ...]:
        """Query Work Coordinate Offsets for machine coordinates and all WCSs.

        Args:
            timeout: Optional query timeout in seconds. Defaults to ``None``.

        Returns:
            Tuple where index ``0`` is ``(0.0, 0.0, 0.0)`` and indices
            ``1..supported_number_of_wcs`` hold WCS offsets.
        """
        params = self.get_parameters(timeout=timeout)
        all_wcos: tuple[Point3D | None, ...] = (
            (0.0, 0.0, 0.0),
            params.G54,
            params.G55,
            params.G56,
            params.G57,
            params.G58,
            params.G59,
            params.G59_1,
            params.G59_2,
            params.G59_3,
        )
        return all_wcos[: self.capabilities.supported_number_of_wcs + 1]

    @requires_connection
    @override
    def set_wpos(
        self,
        position: Sequence[float | None],
        *,
        coordinate_system: int | None = None,
    ) -> None:
        """Touch off a WCS so the current location equals ``position``.

        Args:
            position: Desired ``(x, y, z)`` work coordinates at the current
                physical location. Pass ``None`` to leave an axis unchanged.
            coordinate_system: Target WCS index (``1..9``). Defaults to the
                currently active coordinate system when ``None``.

        Raises:
            ~faultsmith.core.errors.DeviceError: If a ``G92`` / tool length
                offset is active.
        """
        self._require_no_extra_offsets()
        super().set_wpos(position, coordinate_system=coordinate_system)

    @requires_connection
    @override
    def set_wco(
        self,
        offset: Sequence[float | None],
        *,
        coordinate_system: int | None = None,
    ) -> None:
        """Write a Work Coordinate Offset via ``G10 L2 P<n>`` without moving.

        Args:
            offset: Desired ``(x, y, z)`` WCO values in machine coordinates.
                Pass ``None`` to leave an axis unchanged.
            coordinate_system: Target WCS index (``1..9``). Defaults to the
                currently active coordinate system when ``None``.
        """
        validated = validate_optional_point3d(offset, "offset")
        self.wait_until_idle()

        target_cs = (
            self.active_coordinate_system
            if coordinate_system is None
            else coordinate_system
        )
        self._validate_wcs(target_cs)

        axis_labels = ("X", "Y", "Z")
        parts = [
            f"{axis_labels[i]}{val:.4f}"
            for i, val in enumerate(validated)
            if val is not None
        ]
        if not parts:
            return
        self.send_gcode(f"G10 L2 P{target_cs} {' '.join(parts)}")

    @property
    @requires_connection
    @override
    def active_coordinate_system(self) -> int:
        """Active coordinate system index (``0`` = machine, ``1..9`` = WCS)."""
        if self._machine_coords_selected:
            return 0
        parser_state = self.get_parser_state()
        coord_sys = parser_state.coordinate_system
        if coord_sys is not None and coord_sys in WCS_CODES[1:]:
            return WCS_CODES.index(coord_sys)
        raise DeviceError(
            self, f"Unknown coordinate system reported by controller: {coord_sys!r}."
        )

    @active_coordinate_system.setter
    @requires_connection
    @override
    def active_coordinate_system(self, coordinate_system: int) -> None:
        cs = self._validate_coordinate_system(coordinate_system)
        if cs == 0:
            self._machine_coords_selected = True
            return
        self.send_gcode(WCS_CODES[cs])
        self._machine_coords_selected = False

    # ------------------------------------------------------------------------ #
    #                         GRBL-Specific Operations                         #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def unlock_alarm(self, *, soft_reset: bool = False) -> None:
        """Unlock a GRBL alarm state using ``$X`` (and optional soft reset).

        A travel-limit alarm (``ALARM:2``) is only cleared by ``$X`` after a
        soft reset, so use ``soft_reset=True`` for it. The soft reset also
        stops motion and discards queued commands.

        Args:
            soft_reset: If ``True``, send soft reset (``0x18``) before ``$X``.
                Defaults to ``False``.

        Raises:
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If the
                controller rejects ``$X`` or does not reach ``Idle`` afterwards.
            TimeoutError: If the controller does not answer in time. Passed
                through unchanged.
            OSError: If the serial link fails. Passed through unchanged.
        """
        try:
            if soft_reset:
                self.send_realtime(b"\x18")
                if self._reset_delay > 0:
                    time.sleep(self._reset_delay)
                self._serial.flush_input()
            self.send_gcode("$X")
            self.wait_until_idle(timeout=self._command_timeout)
        except (AlarmError, DeviceError) as err:
            raise AlarmError(
                f"Failed to unlock alarm: {err} If the alarm was a travel limit "
                "(ALARM:2), the controller needs a soft reset (0x18) first."
            ) from err

    @requires_connection
    def send_gcode(
        self,
        command: str,
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """Send a buffered G-code or GRBL ``$`` command line and await its reply.

        The call is strictly synchronous: it returns only after the controller
        answered with ``ok`` or ``error:``, so replies never shift between
        commands. A restart banner instead of a reply means that a soft reset
        (``0x18``) discarded the command, for example one written by another
        thread through :meth:`send_realtime`.

        Args:
            command: G-code or GRBL command string (e.g. ``"G1 X10 F1000"``).
            timeout: Maximum seconds to wait for ``ok``. Uses
                :attr:`_command_timeout` when ``None``.

        Returns:
            List of response lines received before ``ok``.

        Raises:
            ValueError: If ``timeout`` is non-positive or non-finite.
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If the
                controller emits an ``ALARM:...`` line, or restarts before it
                answered the command.
            ~faultsmith.core.errors.DeviceError: If the controller rejects the
                command with ``error:...``.
            TimeoutError: If ``ok`` is not received within ``timeout``. The
                input buffer is flushed so a late reply cannot be mistaken for
                the answer to the next command.
        """
        timeout_s = validate_positive_finite(
            self._command_timeout if timeout is None else timeout, "timeout"
        )
        self._serial.write_line(command)

        lines: list[str] = []
        alarm: str | None = None
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise TimeoutError
                raw_line = self._serial.read_line(timeout=remaining)
            except TimeoutError as err:
                self._serial.flush_input()
                if alarm is not None:
                    raise self._alarm_error(command, alarm) from err
                raise TimeoutError(
                    f"Timeout after {timeout_s:.3f}s waiting for response to '{command}'."
                ) from err

            line = raw_line.decode("latin-1").strip()
            if not line:
                continue
            if line.startswith("ALARM:"):
                # GRBL still terminates the command with ok/error: after the
                # alarm line. Keep reading so that reply is not left buffered.
                alarm = line
                continue
            if line.startswith("Grbl"):
                # "Grbl 1.1h [...]" or "GrblHAL 1.1f [...]": no ok will follow.
                self._serial.flush_input()
                raise AlarmError(f"Controller restarted before answering '{command}'.")
            if line == "ok":
                if alarm is not None:
                    raise self._alarm_error(command, alarm)
                return lines
            if line.startswith("error:"):
                if alarm is not None:
                    raise self._alarm_error(command, alarm)
                raise DeviceError(self, f"GRBL rejected '{command}' with '{line}'.")
            lines.append(line)

    @staticmethod
    def _alarm_error(command: str, alarm_line: str) -> AlarmError:
        """Build the :class:`AlarmError` for an ``ALARM:<n>`` reply line.

        Args:
            command: The command that was being answered.
            alarm_line: The raw ``ALARM:<n>`` line.

        Returns:
            The exception to raise.
        """
        if alarm_line == "ALARM:2":
            return AlarmError(
                "G-code motion target exceeds machine travel (ALARM:2). "
                "Unlock with unlock_alarm()."
            )
        return AlarmError(f"GRBL command '{command}' triggered '{alarm_line}'.")

    @requires_connection
    def send_realtime(self, cmd: bytes) -> None:
        r"""Send a single-byte GRBL real-time command (bypassing the planner).

        Examples: ``b"?"`` (status), ``b"!"`` (feed hold), ``b"~"`` (resume),
        ``b"\x18"`` (soft reset).

        Args:
            cmd: Single-byte real-time command.

        Raises:
            TypeError: If ``cmd`` is not ``bytes`` or ``bytearray``.
            ValueError: If ``cmd`` is not exactly 1 byte long.
        """
        if not isinstance(cmd, (bytes, bytearray)):
            raise TypeError(
                f"Realtime command must be bytes, got {type(cmd).__name__}."
            )
        if len(cmd) != 1:
            raise ValueError(
                f"Realtime command must be a single byte, got {len(cmd)} bytes."
            )
        self._serial.write(cmd)

    @requires_connection
    def get_status(self, *, timeout: float | None = None) -> GRBLStatus:
        """Request and parse a real-time ``?`` status report.

        Args:
            timeout: Maximum seconds to wait for a ``<...>`` line. Defaults to
                :attr:`_command_timeout`.

        Returns:
            Parsed immutable :class:`GRBLStatus`.

        Raises:
            ValueError: If ``timeout`` is non-positive or non-finite.
            ~faultsmith.core.errors.DeviceError: If the controller responds
                with ``error:`` or an unparsable status report.
            ~faultsmith.drivers.positioning.xyz_stage.AlarmError: If the
                controller emits an ``ALARM:`` line.
            TimeoutError: If no status line arrives within ``timeout``.
        """
        timeout_s = validate_positive_finite(
            self._command_timeout if timeout is None else timeout, "timeout"
        )
        # Drop leftovers (e.g. a status report that arrived after an earlier
        # timeout) so the line read below answers *this* query. Commands are
        # strictly synchronous, so no command reply can be pending here.
        self._serial.flush_input()
        self.send_realtime(b"?")
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timeout after {timeout_s:.3f}s waiting for GRBL status report."
                )
            try:
                raw_line = self._serial.read_line(timeout=remaining)
            except TimeoutError as err:
                raise TimeoutError(
                    f"Timeout after {timeout_s:.3f}s waiting for GRBL status report."
                ) from err

            line = raw_line.decode("latin-1").strip()
            if not line:
                continue
            if line.startswith("<") and line.endswith(">"):
                try:
                    return parse_status_report(line)
                except ValueError as err:
                    raise DeviceError(self, f"Malformed status report: {err}") from err
            if line.startswith("error:"):
                raise DeviceError(self, f"GRBL rejected status query with '{line}'.")
            if line.startswith("ALARM:"):
                raise AlarmError(f"GRBL reported '{line}' during status query.")

    @requires_connection
    def get_parser_state(self, *, timeout: float | None = None) -> GRBLParserState:
        """Query and parse the active modal G-code state via ``$G``.

        Args:
            timeout: Optional command timeout in seconds. Defaults to ``None``.

        Returns:
            Parsed immutable :class:`GRBLParserState`.

        Raises:
            ~faultsmith.core.errors.DeviceError: If ``$G`` returns no
                ``[GC:...]`` line or a malformed one.
        """
        lines = self.send_gcode("$G", timeout=timeout)
        gc_line = next(
            (ln for ln in lines if ln.startswith("[GC:") and ln.endswith("]")),
            None,
        )
        if gc_line is None:
            raise DeviceError(self, "'$G' succeeded but returned no '[GC:...]' line.")
        try:
            return parse_parser_state(gc_line)
        except ValueError as err:
            raise DeviceError(self, f"Malformed '$G' response: {err}") from err

    @requires_connection
    def get_parameters(self, *, timeout: float | None = None) -> GRBLParameters:
        """Query and parse G-code parameters via ``$#``.

        Args:
            timeout: Optional command timeout in seconds. Defaults to ``None``.

        Returns:
            Parsed immutable :class:`GRBLParameters`.

        Raises:
            ~faultsmith.core.errors.DeviceError: If any parameter line is
                malformed.
        """
        lines = self.send_gcode("$#", timeout=timeout)
        try:
            return parse_parameters(lines)
        except ValueError as err:
            raise DeviceError(self, f"Malformed '$#' response: {err}") from err

    @requires_connection
    def get_settings(self, *, timeout: float | None = None) -> GRBLSettings:
        """Query and parse controller settings via ``$$``.

        Args:
            timeout: Optional command timeout in seconds. Defaults to ``None``.

        Returns:
            Parsed immutable :class:`GRBLSettings`.
        """
        lines = self.send_gcode("$$", timeout=timeout)
        return parse_settings(lines)


__all__ = ["GrblHalController"]
