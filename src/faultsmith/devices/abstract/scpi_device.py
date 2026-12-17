# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and transport factory mixins for SCPI devices.

:class:`SCPIDevice` bridges :class:`~faultsmith.devices.abstract.Device` and
:class:`~faultsmith.drivers.communication.scpi.SCPIClient` so concrete lab
instruments (oscilloscopes, power supplies, multimeters, function generators,
power switches) share uniform connection lifecycle, logging ownership chains,
``*IDN?`` identity validation, and transport-capability enforcement.

Concrete devices declare which physical interfaces they support by inheriting
the matching factory mixin(s):

* :class:`TCPConnectable` — adds :meth:`~TCPConnectable.from_tcp` (network/LXI).
* :class:`USBTMCConnectable` — adds :meth:`~USBTMCConnectable.from_usbtmc`
  (Linux ``/dev/usbtmc*`` with optional :class:`USBPort` auto-discovery).
* :class:`SerialConnectable` — adds :meth:`~SerialConnectable.from_serial`
  (USB-serial / UART via :class:`LinuxTTY`).

Example:
    .. code-block:: python

        from typing import ClassVar

        from faultsmith.devices.abstract import (
            SCPIDevice,
            TCPConnectable,
            USBTMCConnectable,
        )


        class DualInterfaceScope(SCPIDevice, TCPConnectable, USBTMCConnectable):
            DEFAULT_PORT: ClassVar[int] = 5025
            VENDOR_ID: ClassVar[str] = "1ab1"
            PRODUCT_ID: ClassVar[str] = "044c"


        # Network connection:
        scope_lan = DualInterfaceScope.from_tcp("192.168.2.157")
        # USBTMC auto-discovery:
        # scope_usb = DualInterfaceScope.from_usbtmc()
"""

from __future__ import annotations

__doc_title__ = "SCPI Device"

import os
from contextlib import suppress
from typing import Any, ClassVar, Self, cast, override

from faultsmith.core import DeviceError, requires_connection, tag_errors
from faultsmith.drivers.communication.scpi import (
    DEFAULT_SCPI_PORT,
    SCPIClient,
    SCPICommandError,
    SCPIIdentity,
    SCPISerialTransport,
    SCPISocketTransport,
    SCPITransport,
    SCPITransportKind,
    SCPIUSBTMCTransport,
    SCPIVISATransport,
)
from faultsmith.drivers.communication.serial import LinuxTTY
from faultsmith.drivers.misc.usb_utils import USBPort
from faultsmith.drivers.power.power_switch import PowerSwitch

from .device_base import Device

#: Transport kinds always permitted by :class:`SCPIDevice` (fakes / escape hatches).
_UNRESTRICTED_TRANSPORT_KINDS: frozenset[SCPITransportKind] = frozenset(
    {"custom", "visa"}
)


class _TransportConnectableMixin:
    """Internal marker base for SCPI transport factory mixins."""

    #: Transport kind contributed to ``SCPIDevice.SUPPORTED_TRANSPORTS``.
    _TRANSPORT_KIND: ClassVar[SCPITransportKind]


class TCPConnectable(_TransportConnectableMixin):
    """Mixin adding :meth:`from_tcp` for SCPI-over-LAN (LXI) devices."""

    _TRANSPORT_KIND: ClassVar[SCPITransportKind] = "tcp"

    #: Default raw SCPI TCP port for this device.
    DEFAULT_PORT: ClassVar[int] = DEFAULT_SCPI_PORT

    @classmethod
    def from_tcp(
        cls,
        host: str,
        *,
        port: int | None = None,
        timeout: float = 5.0,
        connect_timeout: float | None = None,
        **kwargs: Any,
    ) -> Self:
        """Create a device connected over a raw SCPI TCP / LXI socket.

        Args:
            host: Instrument hostname or IP address.
            port: Target TCP port. Defaults to :attr:`DEFAULT_PORT`.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            connect_timeout: Optional TCP connect timeout in seconds. Defaults
                to ``timeout`` when ``None``.
            **kwargs: Additional keyword arguments forwarded to the device
                constructor (such as ``label``, ``power``, or ``verify_idn``).

        Returns:
            Disconnected device instance backed by :class:`SCPISocketTransport`.
        """
        transport = SCPISocketTransport(
            host,
            cls.DEFAULT_PORT if port is None else port,
            timeout=timeout,
            connect_timeout=connect_timeout,
        )
        return cast(Any, cls)(transport, **kwargs)


class USBTMCConnectable(_TransportConnectableMixin):
    """Mixin adding :meth:`from_usbtmc` for USBTMC SCPI devices."""

    _TRANSPORT_KIND: ClassVar[SCPITransportKind] = "usbtmc"

    #: Default 4-hex-digit USB vendor ID for auto-discovery, or ``None``.
    VENDOR_ID: ClassVar[str | None] = None

    #: Default 4-hex-digit USB product ID for auto-discovery, or ``None``.
    PRODUCT_ID: ClassVar[str | None] = None

    @classmethod
    def from_usbtmc(
        cls,
        usb_port: USBPort | str | os.PathLike[str] | None = None,
        *,
        serial: str | None = None,
        timeout: float = 5.0,
        **kwargs: Any,
    ) -> Self:
        """Create a device connected over Linux USBTMC (``/dev/usbtmc*``).

        When ``usb_port`` is omitted, the device is auto-discovered via
        :meth:`USBPort.find` using :attr:`VENDOR_ID`, :attr:`PRODUCT_ID`, and
        optional ``serial``.

        Args:
            usb_port: Explicit :class:`USBPort`, USB topology name (e.g.
                ``"3-1"``), direct ``/dev/usbtmc*`` path, or ``None`` for
                auto-discovery. Defaults to None.
            serial: Optional USB serial number filter used during
                auto-discovery. Defaults to None.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            **kwargs: Additional keyword arguments forwarded to the device
                constructor.

        Returns:
            Disconnected device instance backed by :class:`SCPIUSBTMCTransport`.

        Raises:
            ValueError: If ``usb_port`` is ``None`` and no discovery criteria
                (``VENDOR_ID``, ``PRODUCT_ID``, or ``serial``) are available.
        """
        if usb_port is None:
            if cls.VENDOR_ID is None and cls.PRODUCT_ID is None and serial is None:
                raise ValueError(
                    f"{cls.__name__}.from_usbtmc() requires usb_port or at least "
                    "one of VENDOR_ID, PRODUCT_ID, or serial for auto-discovery."
                )
            target: USBPort | str | os.PathLike[str] = USBPort.find(
                vendor_id=cls.VENDOR_ID,
                product_id=cls.PRODUCT_ID,
                serial=serial,
            )
        else:
            target = usb_port
        transport = SCPIUSBTMCTransport(target, timeout=timeout)
        return cast(Any, cls)(transport, **kwargs)


class SerialConnectable(_TransportConnectableMixin):
    """Mixin adding :meth:`from_serial` for SCPI-over-serial devices."""

    _TRANSPORT_KIND: ClassVar[SCPITransportKind] = "serial"

    #: Default 4-hex-digit USB vendor ID for auto-discovery, or ``None``.
    VENDOR_ID: ClassVar[str | None] = None

    #: Default 4-hex-digit USB product ID for auto-discovery, or ``None``.
    PRODUCT_ID: ClassVar[str | None] = None

    #: Default serial baud rate in bits per second.
    DEFAULT_BAUDRATE: ClassVar[int] = 9600

    @classmethod
    def from_serial(
        cls,
        port: USBPort | str | os.PathLike[str] | None = None,
        *,
        baudrate: int | None = None,
        serial: str | None = None,
        timeout: float = 5.0,
        **kwargs: Any,
    ) -> Self:
        """Create a device connected over a serial / USB-serial port.

        When ``port`` is omitted, the device is auto-discovered via
        :meth:`USBPort.find` using :attr:`VENDOR_ID`, :attr:`PRODUCT_ID`, and
        optional ``serial``.

        Args:
            port: Explicit :class:`USBPort`, ``/dev/tty*`` path, or ``None``
                for auto-discovery. Defaults to None.
            baudrate: Serial baud rate. Defaults to :attr:`DEFAULT_BAUDRATE`.
            serial: Optional USB serial number filter used during
                auto-discovery. Defaults to None.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            **kwargs: Additional keyword arguments forwarded to the device
                constructor.

        Returns:
            Disconnected device instance backed by :class:`SCPISerialTransport`.

        Raises:
            ValueError: If ``port`` is ``None`` and no discovery criteria are
                available.
        """
        if port is None:
            if cls.VENDOR_ID is None and cls.PRODUCT_ID is None and serial is None:
                raise ValueError(
                    f"{cls.__name__}.from_serial() requires port or at least "
                    "one of VENDOR_ID, PRODUCT_ID, or serial for auto-discovery."
                )
            resolved_port: USBPort | str = USBPort.find(
                vendor_id=cls.VENDOR_ID,
                product_id=cls.PRODUCT_ID,
                serial=serial,
            )
        elif isinstance(port, USBPort):
            resolved_port = port
        else:
            resolved_port = os.fspath(port)
        tty = LinuxTTY(
            resolved_port,
            baudrate=cls.DEFAULT_BAUDRATE if baudrate is None else baudrate,
            read_timeout=timeout,
            write_timeout=timeout,
        )
        transport = SCPISerialTransport(tty, timeout=timeout)
        return cast(Any, cls)(transport, **kwargs)


class SCPIDevice(Device):
    """Abstract base class for SCPI-controlled laboratory instruments.

    Composes an :class:`SCPIClient` over any :class:`SCPITransport`. Subclasses
    that inherit :class:`TCPConnectable`, :class:`USBTMCConnectable`, and/or
    :class:`SerialConnectable` automatically populate
    :attr:`SUPPORTED_TRANSPORTS` and reject unsupported physical transports at
    construction time.
    """

    #: Allowed physical transport kinds; empty accepts any transport.
    SUPPORTED_TRANSPORTS: ClassVar[frozenset[SCPITransportKind]] = frozenset()

    #: Underlying SCPI protocol client.
    _scpi: SCPIClient

    #: Whether ``connect()`` queries ``*IDN?`` and invokes ``_validate_identity``.
    _verify_idn: bool

    #: Cached ``*IDN?`` identity from the most recent ``connect()``, or ``None``.
    _identity: SCPIIdentity | None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Collect supported transport kinds from any connectable mixins.

        Args:
            **kwargs: Forwarded to ``super().__init_subclass__``.
        """
        super().__init_subclass__(**kwargs)
        if "SUPPORTED_TRANSPORTS" not in cls.__dict__:
            kinds = {
                base._TRANSPORT_KIND
                for base in cls.__mro__
                if issubclass(base, _TransportConnectableMixin)
                and base is not _TransportConnectableMixin
            }
            if kinds:
                cls.SUPPORTED_TRANSPORTS = frozenset(kinds)

    def __init__(
        self,
        transport: SCPITransport,
        *,
        write_terminator: bytes = b"\n",
        read_terminator: bytes = b"\n",
        encoding: str = "ascii",
        command_delay: float = 0.0,
        verify_idn: bool = True,
        power: PowerSwitch | None = None,
        id: str | None = None,
        label: str | None = None,
    ) -> None:
        r"""Initialize an :class:`SCPIDevice` around ``transport``.

        Args:
            transport: Underlying :class:`SCPITransport` instance.
            write_terminator: Terminator appended to outgoing commands.
                Defaults to ``b"\n"``.
            read_terminator: Terminator delimiting incoming text replies.
                Defaults to ``b"\n"``.
            encoding: Character encoding for SCPI commands and replies.
                Defaults to ``"ascii"``.
            command_delay: Optional minimum interval in seconds between
                consecutive commands. Defaults to ``0.0``.
            verify_idn: Whether :meth:`connect` queries ``*IDN?`` and calls
                :meth:`_validate_identity`. Defaults to ``True``.
            power: Optional controllable :class:`PowerSwitch` for this device.
                Defaults to None.
            id: Optional device identifier override. Defaults to
                ``transport.endpoint``.
            label: Optional custom structured-log label. Defaults to None.

        Raises:
            TypeError: If ``transport`` has a physical transport kind not in
                :attr:`SUPPORTED_TRANSPORTS`.
        """
        if (
            self.SUPPORTED_TRANSPORTS
            and transport.transport_kind not in _UNRESTRICTED_TRANSPORT_KINDS
            and transport.transport_kind not in self.SUPPORTED_TRANSPORTS
        ):
            supported = ", ".join(sorted(self.SUPPORTED_TRANSPORTS))
            raise TypeError(
                f"{type(self).__name__} does not support "
                f"{transport.transport_kind!r} transport (supported: {supported})."
            )
        super().__init__(
            id=transport.endpoint if id is None else id,
            label=label,
        )
        self.power = power
        self._verify_idn = verify_idn
        self._identity = None
        self._scpi = SCPIClient(
            transport,
            write_terminator=write_terminator,
            read_terminator=read_terminator,
            encoding=encoding,
            command_delay=command_delay,
        )

    @classmethod
    def from_visa(
        cls,
        resource_name: str,
        *,
        backend: str = "@py",
        timeout: float = 5.0,
        **kwargs: Any,
    ) -> Self:
        """Create a device backed by the optional :class:`SCPIVISATransport`.

        Works for any :class:`SCPIDevice` regardless of its native transport
        mixins, enabling VXI-11, HiSLIP, GPIB, and VISA resource strings when
        the ``visa`` optional extra (``pyvisa`` + ``pyvisa-py``) is installed.

        Args:
            resource_name: VISA resource string (for example
                ``"TCPIP0::192.168.2.157::inst0::INSTR"``).
            backend: PyVISA backend selector. Defaults to ``"@py"``.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            **kwargs: Additional keyword arguments forwarded to the device
                constructor.

        Returns:
            Disconnected device instance backed by :class:`SCPIVISATransport`.
        """
        transport = SCPIVISATransport(
            resource_name,
            backend=backend,
            timeout=timeout,
        )
        return cls(transport, **kwargs)

    @property
    def scpi(self) -> SCPIClient:
        """Underlying :class:`SCPIClient` session for this device."""
        return self._scpi

    @property
    def timeout(self) -> float:
        """Default I/O timeout in seconds.

        Raises:
            ValueError: If set to a non-positive or non-finite value.
        """
        return self._scpi.timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        self._scpi.timeout = value

    @property
    def identity(self) -> SCPIIdentity | None:
        """Cached :class:`SCPIIdentity` from ``connect()``, or ``None``."""
        return self._identity

    @property
    @override
    def is_connected(self) -> bool:
        return self._scpi.is_connected

    def _validate_identity(self, identity: SCPIIdentity) -> None:
        """Validate ``*IDN?`` on :meth:`connect`; override in concrete devices.

        Raise :class:`~faultsmith.core.DeviceError` if ``identity`` does not
        match the expected instrument family or model.

        Args:
            identity: Parsed ``*IDN?`` response from the connected instrument.
        """

    @tag_errors
    @override
    def connect(self) -> None:
        if self.is_connected:
            return
        self._scpi.connect()
        if self._verify_idn:
            try:
                idn = self._scpi.identify()
                self._validate_identity(idn)
            except Exception:
                with suppress(Exception):
                    self._scpi.disconnect()
                self._identity = None
                raise
            self._identity = idn
            self._logger.info("Identified %s", idn.raw)

    @tag_errors
    @override
    def disconnect(self) -> None:
        self._identity = None
        self._scpi.disconnect()

    @requires_connection
    def identify(self, *, timeout: float | None = None) -> SCPIIdentity:
        """Query ``*IDN?`` live and refresh :attr:`identity`.

        Args:
            timeout: Optional timeout override in seconds. Defaults to None.

        Returns:
            Parsed :class:`SCPIIdentity`.
        """
        idn = self._scpi.identify(timeout=timeout)
        self._identity = idn
        return idn

    @requires_connection
    def reset(self, *, wait: bool = True, timeout: float | None = None) -> None:
        """Reset the instrument via ``*RST``.

        Args:
            wait: Whether to wait for completion via ``*OPC?``. Defaults to
                ``True``.
            timeout: Optional timeout override in seconds. Defaults to None.
        """
        self._scpi.reset(wait=wait, timeout=timeout)

    @requires_connection
    def clear_status(self) -> None:
        """Clear the instrument status and error queues via ``*CLS``."""
        self._scpi.clear_status()

    @requires_connection
    def check_errors(
        self,
        *,
        max_errors: int = 32,
        timeout: float | None = None,
    ) -> None:
        """Drain ``SYST:ERR?`` and raise ``DeviceError`` if errors exist.

        Args:
            max_errors: Maximum number of error queue entries to read.
                Defaults to ``32``.
            timeout: Optional timeout override in seconds per query. Defaults
                to None.

        Raises:
            ~faultsmith.core.errors.DeviceError: If one or more non-zero SCPI
                errors were queued (chaining the underlying
                :class:`SCPICommandError`).
        """
        try:
            self._scpi.check_errors(max_errors=max_errors, timeout=timeout)
        except SCPICommandError as err:
            raise DeviceError(self, f"SCPI error queue: {err}") from err


__all__ = [
    "SCPIDevice",
    "SerialConnectable",
    "TCPConnectable",
    "USBTMCConnectable",
]
