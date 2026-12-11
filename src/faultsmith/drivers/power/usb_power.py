# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Per-port USB power control via ``uhubctl``.

This module provides :class:`USBPower`, a :class:`~.power_switch.PowerSwitch`
driver that controls and queries the power state of a physical
:class:`~faultsmith.drivers.misc.usb_utils.USBPort` on Linux using the
``uhubctl`` command-line utility.

Examples:
    Standalone power control for a discovered USB port:

    .. code-block:: python

        from faultsmith.drivers.misc.usb_utils import USBPort
        from faultsmith.drivers.power import USBPower

        port = USBPort.find(vendor_id="0403", product_id="6001")
        power = USBPower(port)

        if power.is_available():
            power.power_cycle(delay=2.0)

    Composed inside a :class:`~faultsmith.devices.abstract.device_base.Device`
    with :class:`~faultsmith.devices.abstract.device_mixins.Resettable`.
    Exposing ``self.power`` as a :class:`~.power_switch.PowerSwitch` lets
    callers swap in any power backend (USB hub, relay, or lab PSU) while
    automatically chaining log sources (``USBDevice(3-1.4) > USBPower(3-1.4)``):

    .. code-block:: python

        from typing import ClassVar, override

        from faultsmith.devices.abstract import Device, Resettable
        from faultsmith.drivers.misc.usb_utils import USBPort
        from faultsmith.drivers.power import PowerSwitch, USBPower


        class USBDevice(Device, Resettable):
            VENDOR_ID: ClassVar[str] = "0403"
            PRODUCT_ID: ClassVar[str] = "6001"

            def __init__(
                self,
                port: USBPort | None = None,
                *,
                serial: str | None = None,
                power: PowerSwitch | None = None,
            ) -> None:
                if port is None:
                    port = USBPort.find(
                        vendor_id=self.VENDOR_ID,
                        product_id=self.PRODUCT_ID,
                        serial=serial,
                    )
                super().__init__(id=port.name)
                self._port = port
                self._connected = False
                self.power: PowerSwitch = power or USBPower(port)

            @override
            def connect(self) -> None:
                _tty = self._port.tty()  # re-query after any power cycle
                self._connected = True

            @override
            def disconnect(self) -> None:
                self._connected = False

            @property
            @override
            def is_connected(self) -> bool:
                return self._connected

            @override
            def reset(self) -> None:
                was_connected = self.is_connected
                if was_connected:
                    self.disconnect()
                self.power.power_cycle(delay=1.0)
                if was_connected:
                    self.connect()


        # Controlling power on the device:
        with USBDevice() as target:
            if target.power.is_powered:
                target.reset()
            target.power.power_off()
            target.power.power_on()
"""

from __future__ import annotations

__doc_title__ = "USB Power"

import math
import re
import subprocess
from typing import Literal, override

from faultsmith.core import tag_errors
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.log import SourceLogger, get_logger

from .power_switch import PowerControlError, PowerSwitch

#: Default timeout in seconds for each ``uhubctl`` subprocess invocation.
_DEFAULT_TIMEOUT: float = 10.0

#: Matches a ``uhubctl`` hub header (e.g. ``Current status for hub 3-1 [...]``).
_HUB_HEADER_RE: re.Pattern[str] = re.compile(
    r"^(?:Current|New)\s+status\s+for\s+hub\s+(?P<hub>\S+)\b"
)

#: Matches a ``uhubctl`` port line (e.g. ``  Port 2: 0503 power ...``).
_PORT_LINE_RE: re.Pattern[str] = re.compile(
    r"^\s*Port\s+(?P<port>\d+):\s+(?P<rest>.+)$"
)

#: Matches the leading 4-hex-digit port status register value in ``uhubctl`` output.
_HEX_STATUS_RE: re.Pattern[str] = re.compile(r"^[0-9a-fA-F]{4}$")

#: Substring emitted by ``uhubctl`` when USB device permissions are insufficient.
_PERMISSION_ERROR_MARKER: str = "permission"

#: Documentation link included in permission error messages.
_PERMISSIONS_DOC_URL: str = "https://github.com/mvp/uhubctl#linux-usb-permissions"


# ---------------------------------------------------------------------------- #
#                             uhubctl Output Parsers                           #
# ---------------------------------------------------------------------------- #


def _parse_port_status_tokens(rest: str) -> tuple[str, ...]:
    """Extract lowercase status flag tokens from a ``uhubctl`` port status line.

    Everything from the first ``[`` onward (the attached USB device description,
    which may contain words such as ``"Power"`` or ``"Off"``) is stripped before
    tokenizing, and the leading 4-hex-digit status word is discarded.

    Args:
        rest: Text following ``Port <N>:`` on a ``uhubctl`` output line.

    Returns:
        Lowercase status flag tokens (e.g. ``("power", "highspeed", "enable")``
        or ``("off",)``).
    """
    status_part = rest.split("[", 1)[0].strip()
    tokens = status_part.split()
    if tokens and _HEX_STATUS_RE.fullmatch(tokens[0]):
        tokens = tokens[1:]
    return tuple(token.lower() for token in tokens)


def _parse_hub_port_states(stdout: str, hub: str) -> dict[str, bool | None]:
    """Parse per-port power states for ``hub`` from ``uhubctl`` stdout.

    When ``uhubctl`` prints multiple status sections (for example both
    ``Current status for hub <hub>`` and ``New status for hub <hub>``, or
    companion USB 2.0/3.0 hubs), only lines belonging to ``hub`` are parsed,
    and each new section for ``hub`` replaces the previous snapshot.

    Args:
        stdout: Standard output captured from ``uhubctl``.
        hub: Target upstream hub location (e.g. ``"3-1"`` or ``"3"``).

    Returns:
        Mapping of port number string (e.g. ``"2"``) to ``True`` (powered),
        ``False`` (off), or ``None`` (port listed without a recognized power
        flag). Empty if ``hub`` was not present in ``stdout``.
    """
    states: dict[str, bool | None] = {}
    in_target_hub = False

    for line in stdout.splitlines():
        header = _HUB_HEADER_RE.match(line)
        if header is not None:
            in_target_hub = header.group("hub") == hub
            if in_target_hub:
                states = {}
            continue

        if not in_target_hub:
            continue

        port_match = _PORT_LINE_RE.match(line)
        if port_match is None:
            continue

        tokens = _parse_port_status_tokens(port_match.group("rest"))
        if "power" in tokens:
            state: bool | None = True
        elif "off" in tokens:
            state = False
        else:
            state = None
        states[port_match.group("port")] = state

    return states


def _parse_port_power_state(stdout: str, hub: str, port: str) -> bool | None:
    """Return the parsed power state of ``port`` on ``hub``, or ``None``.

    Args:
        stdout: Standard output captured from ``uhubctl``.
        hub: Target upstream hub location.
        port: Target port number on ``hub``.

    Returns:
        ``True`` if powered on, ``False`` if off, or ``None`` if absent or
        undetermined.
    """
    return _parse_hub_port_states(stdout, hub).get(port)


# ---------------------------------------------------------------------------- #
#                                USBPower Driver                               #
# ---------------------------------------------------------------------------- #


class USBPower(PowerSwitch):
    """Control power for a single physical USB port via ``uhubctl``.

    Constructing :class:`USBPower` is side-effect-free and does not invoke
    ``uhubctl``. Call :meth:`is_available` to probe whether ``uhubctl`` is
    installed, permitted, and supports per-port power switching on
    :attr:`port`. All switching methods raise
    :class:`~.power_switch.PowerControlError` on failure instead of silently
    ignoring errors. Note that hubs which falsely report ``off`` while still
    driving VBUS cannot be detected in software.
    """

    #: Physical USB port controlled by this switch.
    _port: USBPort

    #: Subprocess timeout in seconds for each ``uhubctl`` call.
    _timeout: float

    #: Structured component logger for this power switch instance.
    _logger: SourceLogger

    def __init__(
        self,
        port: USBPort | str,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        label: str | None = None,
    ) -> None:
        """Initialize USB power control for a physical USB port.

        Args:
            port: Target :class:`~faultsmith.drivers.misc.usb_utils.USBPort` or
                its topology name string (e.g. ``"3-1.4"``).
            timeout: Timeout in seconds for each ``uhubctl`` invocation. Must
                be finite and strictly positive. Defaults to ``10.0``.
            label: Optional custom log source label. A blank value means not
                set (uses the default ``USBPower(<port>)`` label). Defaults to
                ``None``.

        Raises:
            ValueError: If ``port`` is not a valid USB topology name, ``timeout``
                is not finite and positive, or ``label`` contains ``" > "``.
        """
        resolved_port = port if isinstance(port, USBPort) else USBPort(port)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                f"timeout must be a finite positive number, got {timeout!r}."
            )
        normalized_label = (label or "").strip() or None
        self._port = resolved_port
        self._timeout = timeout
        self._logger = get_logger(
            self, instance_id=self._port.name, label=normalized_label
        )

    @property
    def port(self) -> USBPort:
        """Physical :class:`~faultsmith.drivers.misc.usb_utils.USBPort` controlled."""
        return self._port

    @property
    def timeout(self) -> float:
        """Subprocess timeout in seconds for each ``uhubctl`` invocation."""
        return self._timeout

    def is_available(self) -> bool:
        """Return whether ``uhubctl`` power switching is available for :attr:`port`.

        Returns:
            ``True`` if ``uhubctl`` is installed, permitted, and lists
            :attr:`port` as switchable, ``False`` otherwise.
        """
        try:
            result = self._run_uhubctl(["-l", self._port.hub])
        except PowerControlError as err:
            self._logger.debug("USB power switching unavailable: %s", err)
            return False
        states = _parse_hub_port_states(result.stdout, self._port.hub)
        if self._port.port not in states:
            self._logger.debug(
                "USB port %s (hub %s, port %s) does not support uhubctl power switching",
                self._port.name,
                self._port.hub,
                self._port.port,
            )
            return False
        return True

    @override
    @tag_errors
    def power_on(self) -> None:
        """Turn power on for :attr:`port` via ``uhubctl``.

        Raises:
            PowerControlError: If ``uhubctl`` fails, does not recognize the
                hub/port as switchable, or reports the port still powered off.
        """
        self._set_power("on")
        self._logger.info("USB port %s powered on", self._port.name)

    @override
    @tag_errors
    def power_off(self) -> None:
        """Turn power off for :attr:`port` via ``uhubctl``.

        Raises:
            PowerControlError: If ``uhubctl`` fails, does not recognize the
                hub/port as switchable, or reports the port still powered on.
        """
        self._set_power("off")
        self._logger.info("USB port %s powered off", self._port.name)

    @override
    @tag_errors
    def power_cycle(self, delay: float = 1.0) -> None:
        """Power cycle :attr:`port` by turning it off, waiting, and turning it on.

        Args:
            delay: Time in seconds to wait while powered off. Must be finite
                and non-negative. Defaults to ``1.0``.

        Raises:
            ValueError: If ``delay`` is negative or not finite.
            PowerControlError: If turning power off or back on fails.
        """
        super().power_cycle(delay)

    @property
    @override
    @tag_errors
    def is_powered(self) -> bool | None:
        """Whether :attr:`port` is currently powered according to ``uhubctl``.

        Returns ``True`` if powered on, ``False`` if powered off, or ``None``
        if the port is not listed or its state flags cannot be determined.

        Raises:
            PowerControlError: If ``uhubctl`` cannot be executed or exits with
                an error.
        """
        result = self._run_uhubctl(["-l", self._port.hub])
        return _parse_port_power_state(result.stdout, self._port.hub, self._port.port)

    # ------------------------------------------------------------------------ #
    #                              Private Helpers                             #
    # ------------------------------------------------------------------------ #

    def _set_power(self, action: Literal["on", "off"]) -> None:
        """Invoke ``uhubctl`` to switch :attr:`port` ``"on"`` or ``"off"``.

        Args:
            action: ``"on"`` or ``"off"``.

        Raises:
            PowerControlError: If ``uhubctl`` fails, reports no matching
                switchable port for :attr:`port`, or reports a post-switch
                power state that does not match ``action``.
        """
        result = self._run_uhubctl(
            ["-l", self._port.hub, "-p", self._port.port, "-a", action]
        )
        states = _parse_hub_port_states(result.stdout, self._port.hub)
        if self._port.port not in states:
            raise PowerControlError(
                f"uhubctl did not report port {self._port.port} on hub "
                f"{self._port.hub} after '-a {action}'; the hub may not "
                "support per-port power switching."
            )
        expected = action == "on"
        actual = states[self._port.port]
        if actual is None:
            self._logger.warning(
                "uhubctl reported unrecognized status flags for USB port %s "
                "after '-a %s'; unable to verify new power state",
                self._port.name,
                action,
            )
        elif actual is not expected:
            actual_label = "on" if actual else "off"
            raise PowerControlError(
                f"uhubctl reported port {self._port.port} on hub "
                f"{self._port.hub} as '{actual_label}' after '-a {action}'; "
                "the hub may ignore per-port power switching or the USB "
                "control transfer failed."
            )

    def _run_uhubctl(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        """Run ``uhubctl`` and translate failures to :class:`PowerControlError`.

        Args:
            args: Command-line arguments passed after ``uhubctl``.

        Returns:
            Completed process result from ``subprocess.run``.

        Raises:
            PowerControlError: If ``uhubctl`` is not installed, times out, or
                exits with a non-zero status code.
        """
        cmd = ["uhubctl", *args]
        self._logger.debug("Running %s", " ".join(cmd))
        try:
            return subprocess.run(
                cmd,
                text=True,
                capture_output=True,
                check=True,
                timeout=self._timeout,
            )
        except FileNotFoundError as err:
            raise PowerControlError(
                "'uhubctl' is not installed or not on PATH. "
                "Install it (for example: 'sudo apt install uhubctl')."
            ) from err
        except subprocess.TimeoutExpired as err:
            raise PowerControlError(
                f"uhubctl timed out after {self._timeout}s while running "
                f"'{' '.join(cmd)}'."
            ) from err
        except subprocess.CalledProcessError as err:
            detail = (err.stderr or err.stdout or "").strip()
            if _PERMISSION_ERROR_MARKER in detail.lower():
                raise PowerControlError(
                    f"Permission denied running uhubctl for USB port "
                    f"{self._port.name}. Configure Linux USB permissions "
                    f"({_PERMISSIONS_DOC_URL}). Details: {detail}"
                ) from err
            suffix = f": {detail}" if detail else ""
            raise PowerControlError(
                f"uhubctl failed (exit {err.returncode}) for USB port "
                f"{self._port.name}{suffix}"
            ) from err


__all__ = ["USBPower"]
