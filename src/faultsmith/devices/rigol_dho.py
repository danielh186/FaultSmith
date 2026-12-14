# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Minimal SCPI device driver for Rigol DHO-series oscilloscopes.

Demonstrates how a concrete dual-interface SCPI instrument builds on
:class:`~faultsmith.devices.abstract.scpi_device.SCPIDevice` together with
:class:`~faultsmith.devices.abstract.scpi_device.TCPConnectable` and
:class:`~faultsmith.devices.abstract.scpi_device.USBTMCConnectable`.

Examples:
    Connect over Ethernet (raw SCPI port ``5555``):

    .. code-block:: python

        from faultsmith.devices.rigol_dho import RigolDHO

        with RigolDHO.from_tcp("192.168.2.157") as scope:
            print(scope.identity)
            print("Timebase:", scope.timebase_scale, "s/div")
            scope.timebase_scale = 1e-6

    Connect over Linux USBTMC (auto-discovered by ``VENDOR_ID``/``PRODUCT_ID``):

    .. code-block:: python

        from faultsmith.devices.rigol_dho import RigolDHO

        with RigolDHO.from_usbtmc() as scope:
            print("Trigger:", scope.trigger_status)
"""

from __future__ import annotations

__doc_title__ = "Rigol DHO Oscilloscope"

from typing import ClassVar, override

from faultsmith.core import (
    DeviceError,
    requires_connection,
    validate_int,
    validate_positive_finite,
)
from faultsmith.devices.abstract import (
    SCPIDevice,
    TCPConnectable,
    USBTMCConnectable,
)
from faultsmith.drivers.communication.scpi import SCPIIdentity, SCPITransport
from faultsmith.drivers.power.power_switch import PowerSwitch


class RigolDHO(SCPIDevice, TCPConnectable, USBTMCConnectable):
    """Minimal SCPI controller for Rigol DHO800/DHO900 oscilloscopes."""

    #: Default raw SCPI TCP port on Rigol oscilloscopes.
    DEFAULT_PORT: ClassVar[int] = 5555

    #: Rigol USB vendor ID for USBTMC auto-discovery.
    VENDOR_ID: ClassVar[str | None] = "1ab1"

    #: Rigol DHO900 USB product ID for USBTMC auto-discovery.
    PRODUCT_ID: ClassVar[str | None] = "044c"

    #: Number of analog input channels.
    CHANNEL_COUNT: ClassVar[int] = 4

    def __init__(
        self,
        transport: SCPITransport,
        *,
        verify_idn: bool = True,
        power: PowerSwitch | None = None,
        id: str | None = None,
        label: str | None = None,
    ) -> None:
        """Initialize a :class:`RigolDHO` controller around ``transport``.

        Prefer :meth:`from_tcp`, :meth:`from_usbtmc`, or :meth:`from_visa` in
        normal usage; pass a transport directly for dependency injection or
        unit testing.

        Args:
            transport: Underlying :class:`SCPITransport` instance.
            verify_idn: Whether :meth:`connect` verifies ``*IDN?`` reports a
                Rigol DHO oscilloscope. Defaults to ``True``.
            power: Optional controllable :class:`PowerSwitch`. Defaults to None.
            id: Optional device identifier override. Defaults to None.
            label: Optional custom structured-log label. Defaults to None.
        """
        super().__init__(
            transport,
            verify_idn=verify_idn,
            power=power,
            id=id,
            label=label,
        )

    @override
    def _validate_identity(self, identity: SCPIIdentity) -> None:
        if "RIGOL" not in identity.manufacturer.upper() or not (
            identity.model.upper().startswith("DHO")
        ):
            raise DeviceError(
                self,
                f"Expected a Rigol DHO oscilloscope, got {identity.raw!r}.",
            )

    def _validate_channel(self, channel: int) -> int:
        """Validate a 1-based analog channel index.

        Args:
            channel: Analog channel number (``1..CHANNEL_COUNT``).

        Returns:
            Validated integer channel number.
        """
        return validate_int(
            channel, "channel", min_value=1, max_value=self.CHANNEL_COUNT
        )

    @property
    @requires_connection
    def timebase_scale(self) -> float:
        """Main horizontal timebase scale in seconds per division."""
        return self._scpi.query_float(":TIM:MAIN:SCAL?")

    @timebase_scale.setter
    @requires_connection
    def timebase_scale(self, seconds_per_div: float) -> None:
        value = validate_positive_finite(seconds_per_div, "seconds_per_div")
        self._scpi.write(f":TIM:MAIN:SCAL {value:.9e}")

    @property
    @requires_connection
    def trigger_status(self) -> str:
        """Current trigger state (e.g. ``"AUTO"``, ``"TD"``, ``"STOP"``)."""
        return self._scpi.query(":TRIG:STAT?")

    @requires_connection
    def get_channel_enabled(self, channel: int) -> bool:
        """Return whether analog ``channel`` display is enabled.

        Args:
            channel: 1-based analog channel number (1–4).

        Returns:
            ``True`` if the channel is displayed, ``False`` otherwise.
        """
        ch = self._validate_channel(channel)
        return self._scpi.query_bool(f":CHAN{ch}:DISP?")

    @requires_connection
    def set_channel_enabled(self, channel: int, enabled: bool) -> None:
        """Enable or disable display of analog ``channel``.

        Args:
            channel: 1-based analog channel number (1–4).
            enabled: ``True`` to display the channel, ``False`` to hide it.
        """
        ch = self._validate_channel(channel)
        state = "ON" if enabled else "OFF"
        self._scpi.write(f":CHAN{ch}:DISP {state}")

    @requires_connection
    def get_channel_scale(self, channel: int) -> float:
        """Return the vertical scale of analog ``channel`` in volts per division.

        Args:
            channel: 1-based analog channel number (1–4).

        Returns:
            Vertical scale in volts per division.
        """
        ch = self._validate_channel(channel)
        return self._scpi.query_float(f":CHAN{ch}:SCAL?")

    @requires_connection
    def set_channel_scale(self, channel: int, volts_per_div: float) -> None:
        """Set the vertical scale of analog ``channel`` in volts per division.

        Args:
            channel: 1-based analog channel number (1–4).
            volts_per_div: Positive finite vertical scale in volts per division.
        """
        ch = self._validate_channel(channel)
        value = validate_positive_finite(volts_per_div, "volts_per_div")
        self._scpi.write(f":CHAN{ch}:SCAL {value:.9e}")

    @requires_connection
    def capture_screenshot(self, *, timeout: float = 5.0) -> bytes:
        """Capture the oscilloscope display as raw PNG bytes.

        Args:
            timeout: Transfer timeout in seconds. Defaults to ``5.0``.

        Returns:
            Raw PNG image bytes.
        """
        return self._scpi.query_binary_block(":DISP:DATA? PNG", timeout=timeout)


__all__ = [
    "RigolDHO",
]
