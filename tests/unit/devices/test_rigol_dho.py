# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :class:`RigolDHO`."""

from __future__ import annotations

import pytest

from faultsmith.core import DeviceError, NotConnectedError
from faultsmith.devices.rigol_dho import RigolDHO
from faultsmith.drivers.communication.scpi import (
    SCPISerialTransport,
    SCPISocketTransport,
    SCPIUSBTMCTransport,
    encode_binary_block,
)
from faultsmith.drivers.communication.serial import LinuxTTY
from tests.fakes.scpi import FakeSCPITransport


class TestRigolDHO:
    """Tests for :class:`RigolDHO` connectivity, identity, and basic controls."""

    def test_supported_transports_and_factories(self) -> None:
        """Verify TCP and USBTMC are supported while serial is rejected."""
        assert RigolDHO.SUPPORTED_TRANSPORTS == frozenset({"tcp", "usbtmc"})

        lan = RigolDHO.from_tcp("192.168.2.157")
        assert isinstance(lan.scpi.transport, SCPISocketTransport)
        assert lan.scpi.transport.port == 5555

        usb = RigolDHO.from_usbtmc("/dev/usbtmc4")
        assert isinstance(usb.scpi.transport, SCPIUSBTMCTransport)

        with pytest.raises(TypeError, match="does not support 'serial'"):
            RigolDHO(SCPISerialTransport(LinuxTTY("/dev/ttyUSB0")))

    def test_identity_validation(self) -> None:
        """Verify non-Rigol-DHO instruments are rejected on ``connect()``."""
        bad = FakeSCPITransport(responses={"*IDN?": "KEYSIGHT,34461A,MY1,1.0"})
        scope = RigolDHO(bad)
        with pytest.raises(DeviceError, match="Expected a Rigol DHO"):
            scope.connect()
        assert scope.is_connected is False

    def test_getters_setters_and_screenshot(self) -> None:
        """Verify timebase, trigger status, channel controls, and screenshot."""
        png = b"\x89PNG\r\n\x1a\nFAKE"
        transport = FakeSCPITransport(
            responses={
                "*IDN?": "RIGOL TECHNOLOGIES,DHO924,DHO9A256548559,00.01.04",
                ":TIM:MAIN:SCAL?": "2.000000E-6",
                ":TRIG:STAT?": "AUTO",
                ":CHAN1:DISP?": "1",
                ":CHAN2:SCAL?": "5.000000E-02",
                ":DISP:DATA? PNG": encode_binary_block(png) + b"\n",
            }
        )
        scope = RigolDHO(transport)
        with pytest.raises(NotConnectedError):
            _ = scope.timebase_scale

        with scope:
            assert scope.identity is not None
            assert scope.identity.model == "DHO924"
            assert scope.timebase_scale == pytest.approx(2e-6)
            assert scope.trigger_status == "AUTO"
            assert scope.get_channel_enabled(1) is True
            assert scope.get_channel_scale(2) == pytest.approx(0.05)

            scope.timebase_scale = 1e-6
            assert transport.sent[-1] == b":TIM:MAIN:SCAL 1.000000000e-06\n"

            scope.set_channel_enabled(1, False)
            assert transport.sent[-1] == b":CHAN1:DISP OFF\n"

            scope.set_channel_scale(2, 0.1)
            assert transport.sent[-1] == b":CHAN2:SCAL 1.000000000e-01\n"

            assert scope.capture_screenshot() == png

            with pytest.raises(ValueError):
                scope.timebase_scale = -1.0
            with pytest.raises(ValueError):
                scope.get_channel_enabled(0)
            with pytest.raises(ValueError):
                scope.set_channel_scale(5, 1.0)
