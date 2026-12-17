# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :class:`SCPIDevice` and transport factory mixins."""

from __future__ import annotations

from typing import ClassVar, override

import pytest

from faultsmith.core import DeviceError, NotConnectedError
from faultsmith.devices.abstract import (
    SCPIDevice,
    SerialConnectable,
    TCPConnectable,
    USBTMCConnectable,
)
from faultsmith.drivers.communication.scpi import (
    SCPIIdentity,
    SCPISerialTransport,
    SCPISocketTransport,
    SCPIUSBTMCTransport,
    SCPIVISATransport,
)
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.log import InstanceFilter, SourceFilter, fmt, get_logger
from faultsmith.log.testing import LogCapture
from tests.fakes.scpi import FakeSCPITransport


class _LanOnlyDevice(SCPIDevice, TCPConnectable):
    """Test device supporting only TCP / LXI."""

    DEFAULT_PORT: ClassVar[int] = 5025


class _UsbOnlyDevice(SCPIDevice, USBTMCConnectable):
    """Test device supporting only USBTMC."""

    VENDOR_ID: ClassVar[str | None] = "1ab1"
    PRODUCT_ID: ClassVar[str | None] = "044c"


class _SerialOnlyDevice(SCPIDevice, SerialConnectable):
    """Test device supporting only serial."""

    VENDOR_ID: ClassVar[str | None] = "0403"
    PRODUCT_ID: ClassVar[str | None] = "6001"
    DEFAULT_BAUDRATE: ClassVar[int] = 115200


class _DualDevice(SCPIDevice, TCPConnectable, USBTMCConnectable):
    """Test device supporting both TCP and USBTMC with ``*IDN?`` validation."""

    DEFAULT_PORT: ClassVar[int] = 5025
    VENDOR_ID: ClassVar[str | None] = "1ab1"
    PRODUCT_ID: ClassVar[str | None] = "044c"

    @override
    def _validate_identity(self, identity: SCPIIdentity) -> None:
        if "RIGOL" not in identity.manufacturer.upper():
            raise DeviceError(self, f"Expected Rigol instrument, got {identity.raw!r}")


class TestSCPIDeviceTransportCapabilities:
    """Tests for ``SUPPORTED_TRANSPORTS`` collection and factory mixins."""

    def test_supported_transports_collected_from_mixins(self) -> None:
        """Verify ``__init_subclass__`` populates ``SUPPORTED_TRANSPORTS``."""
        assert _LanOnlyDevice.SUPPORTED_TRANSPORTS == frozenset({"tcp"})
        assert _UsbOnlyDevice.SUPPORTED_TRANSPORTS == frozenset({"usbtmc"})
        assert _SerialOnlyDevice.SUPPORTED_TRANSPORTS == frozenset({"serial"})
        assert _DualDevice.SUPPORTED_TRANSPORTS == frozenset({"tcp", "usbtmc"})

    def test_unsupported_transport_rejected_at_construction(self) -> None:
        """Verify passing a mismatched physical transport raises ``TypeError``."""
        with pytest.raises(TypeError, match="does not support 'tcp'"):
            _UsbOnlyDevice(SCPISocketTransport("192.168.2.157"))

        with pytest.raises(TypeError, match="does not support 'usbtmc'"):
            _LanOnlyDevice(SCPIUSBTMCTransport("/dev/usbtmc0"))

    def test_fake_custom_transport_always_accepted(self) -> None:
        """Verify ``FakeSCPITransport`` works with any restricted device class."""
        dev = _UsbOnlyDevice(FakeSCPITransport())
        assert dev.is_connected is False

    def test_factory_classmethods_construct_expected_transports(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify ``from_tcp``, ``from_usbtmc``, and ``from_serial`` factories."""
        lan = _DualDevice.from_tcp("192.168.2.157")
        assert isinstance(lan.scpi.transport, SCPISocketTransport)
        assert lan.scpi.transport.host == "192.168.2.157"
        assert lan.scpi.transport.port == 5025
        assert lan.id == "192.168.2.157:5025"

        usb_explicit = _DualDevice.from_usbtmc("/dev/usbtmc4")
        assert isinstance(usb_explicit.scpi.transport, SCPIUSBTMCTransport)
        assert usb_explicit.scpi.transport.device_path == "/dev/usbtmc4"

        monkeypatch.setattr(
            USBPort,
            "find",
            classmethod(lambda cls, **kwargs: USBPort("3-1")),
        )
        usb_auto = _UsbOnlyDevice.from_usbtmc()
        assert isinstance(usb_auto.scpi.transport, SCPIUSBTMCTransport)
        assert usb_auto.scpi.transport.usb_port == USBPort("3-1")

        serial_explicit = _SerialOnlyDevice.from_serial("/dev/ttyUSB0")
        assert isinstance(serial_explicit.scpi.transport, SCPISerialTransport)
        assert serial_explicit.scpi.transport.serial.baudrate == 115200

        serial_auto = _SerialOnlyDevice.from_serial()
        assert isinstance(serial_auto.scpi.transport, SCPISerialTransport)

        visa = _UsbOnlyDevice.from_visa("TCPIP0::192.168.2.157::inst0::INSTR")
        assert isinstance(visa.scpi.transport, SCPIVISATransport)
        assert (
            visa.scpi.transport.resource_name == "TCPIP0::192.168.2.157::inst0::INSTR"
        )

    def test_usb_auto_discovery_without_criteria_raises(self) -> None:
        """Verify ``from_usbtmc()`` / ``from_serial()`` fail without VID/PID/serial."""

        class _NoVidUsb(SCPIDevice, USBTMCConnectable):
            pass

        class _NoVidSerial(SCPIDevice, SerialConnectable):
            pass

        with pytest.raises(ValueError, match="VENDOR_ID"):
            _NoVidUsb.from_usbtmc()
        with pytest.raises(ValueError, match="VENDOR_ID"):
            _NoVidSerial.from_serial()


class TestSCPIDeviceLifecycleAndIdentity:
    """Tests for ``connect()``, identity verification, errors, and logging."""

    def test_connect_verifies_identity_and_caches_it(self) -> None:
        """Verify ``connect()`` queries ``*IDN?`` and caches :attr:`identity`."""
        transport = FakeSCPITransport(
            responses={
                "*IDN?": "RIGOL TECHNOLOGIES,DHO924,DHO9A256548559,00.01.02",
                "*OPC?": "1",
                "SYST:ERR?": '0,"No error"',
            }
        )
        dev = _DualDevice(transport)
        assert dev.identity is None

        with dev:
            assert dev.is_connected is True
            assert dev.identity is not None
            assert dev.identity.model == "DHO924"
            dev.reset()
            dev.clear_status()
            dev.check_errors()
            assert dev.identify().serial == "DHO9A256548559"

        assert dev.is_connected is False
        assert dev.identity is None

    def test_failed_identity_check_disconnects_cleanly(self) -> None:
        """Verify ``_validate_identity`` failure closes the transport."""
        transport = FakeSCPITransport(responses={"*IDN?": "KEYSIGHT,34461A,MY123,1.0"})
        dev = _DualDevice(transport)
        with pytest.raises(DeviceError, match="Expected Rigol"):
            dev.connect()
        assert dev.is_connected is False
        assert dev.identity is None

    def test_verify_idn_can_be_disabled(self) -> None:
        """Verify ``verify_idn=False`` skips ``*IDN?`` during ``connect()``."""
        transport = FakeSCPITransport()
        dev = _DualDevice(transport, verify_idn=False)
        with dev:
            assert dev.is_connected is True
            assert dev.identity is None
            assert transport.sent == []

    def test_check_errors_wraps_command_error_in_device_error(self) -> None:
        """Verify ``check_errors()`` chains :class:`SCPICommandError` in DeviceError."""
        transport = FakeSCPITransport(
            responses={
                "SYST:ERR?": ['-113,"Undefined header"', '0,"No error"'],
            }
        )
        dev = _LanOnlyDevice(transport, verify_idn=False)
        with dev:
            with pytest.raises(DeviceError, match="-113"):
                dev.check_errors()

    def test_disconnected_helpers_raise_not_connected(self) -> None:
        """Verify SCPI helpers require an active connection."""
        dev = _LanOnlyDevice(FakeSCPITransport())
        with pytest.raises(NotConnectedError):
            dev.identify()
        with pytest.raises(NotConnectedError):
            dev.reset()
        with pytest.raises(NotConnectedError):
            dev.check_errors()

    def test_logger_ownership_chain_attaches_client_and_transport(
        self, fs_logs: LogCapture
    ) -> None:
        """Verify ``SCPIDevice > SCPIClient > SCPITransport`` chain and label updates.

        Args:
            fs_logs: FaultSmith structured log capture fixture.
        """
        _ = fs_logs
        dev = _DualDevice.from_tcp("192.168.2.157", label="RigolDHO(bench)")
        assert dev._logger.source == "RigolDHO(bench)"
        assert dev.scpi._logger.source == (
            "RigolDHO(bench) > SCPIClient(192.168.2.157:5025)"
        )
        assert dev.scpi.transport._logger.source == (
            "RigolDHO(bench) > SCPIClient(192.168.2.157:5025) > "
            "SCPISocketTransport(192.168.2.157:5025)"
        )

        # Mutating device.label propagates to every adopted descendant link.
        dev.label = "RigolDHO(renamed)"
        assert dev.scpi.transport._logger.source.startswith("RigolDHO(renamed) > ")

        # Serial chain also adopts LinuxTTY under SCPISerialTransport.
        serial_dev = _SerialOnlyDevice.from_serial("/dev/ttyUSB0", label="PSU(1)")
        assert isinstance(serial_dev.scpi.transport, SCPISerialTransport)
        assert serial_dev.scpi.transport.serial._logger.source == (
            "PSU(1) > SCPIClient(serial:/dev/ttyUSB0) > "
            "SCPISerialTransport(/dev/ttyUSB0) > LinuxTTY(/dev/ttyUSB0)"
        )

    def test_pre_owned_transport_is_not_reparented(self) -> None:
        """Verify a transport already owned by another component keeps its parent."""

        class _ExternalOwner:
            def __init__(self) -> None:
                self._logger = get_logger(self, label="ExternalOwner")
                self.transport = FakeSCPITransport(endpoint="shared:1")

        ext = _ExternalOwner()
        dev = _DualDevice(ext.transport, verify_idn=False)
        assert dev.scpi.transport._logger.source == (
            "ExternalOwner > FakeSCPITransport(shared:1)"
        )

    def test_instance_and_source_filters_capture_device_and_transport_logs(
        self,
    ) -> None:
        """Verify ``InstanceFilter`` and ``SourceFilter`` match adopted child logs."""
        transport = FakeSCPITransport(
            responses={"*IDN?": "RIGOL TECHNOLOGIES,DHO924,SN1,00.01"},
            endpoint="192.168.2.157:5555",
        )
        dev = _DualDevice(transport, label="RigolDHO(test)")
        with LogCapture(logger_name="") as logs:
            with dev:
                dev.scpi.transport._logger.info(fmt.State("disconnected", "connected"))
                dev.scpi.transport._logger.debug(fmt.Tx(b"*IDN?\n"))

        inst_filter = InstanceFilter(include=[dev])
        src_filter = SourceFilter(include=["RigolDHO(test)*"])
        state_records = logs.find(message_type=fmt.State)
        tx_records = logs.find(message_type=fmt.Tx)
        assert len(state_records) == 1
        assert len(tx_records) == 1
        assert inst_filter.filter(state_records[0]) is True
        assert inst_filter.filter(tx_records[0]) is True
        assert src_filter.filter(state_records[0]) is True
        assert src_filter.filter(tx_records[0]) is True
        logs.assert_logged(
            source="RigolDHO(test)",
            message_contains="RIGOL TECHNOLOGIES,DHO924",
            count=1,
        )

    def test_connect_cleanup_disconnect_error_does_not_mask_original(self) -> None:
        """Verify a failing cleanup ``disconnect()`` preserves the connect error."""

        class _FailingDisconnectTransport(FakeSCPITransport):
            def disconnect(self) -> None:
                super().disconnect()
                raise OSError("close failed")

        transport = _FailingDisconnectTransport(
            responses={"*IDN?": "OTHER,MODEL,SN,1.0"}
        )
        dev = _DualDevice(transport)
        with pytest.raises(DeviceError, match="Expected Rigol instrument"):
            dev.connect()
        assert dev.identity is None
