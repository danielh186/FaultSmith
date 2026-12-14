# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Linux USB port discovery and TTY path resolution via sysfs.

When a USB device is power-cycled or re-plugged, Linux can assign it a new bus
device number and a different ``/dev/tty*`` name (for example ``ttyACM0``
becoming ``ttyACM1``). Its **physical USB port**—identified by the kernel
topology name ``<bus>-<port>[.<port>...]`` (such as ``3-1.4``)—does not change.

This module reads Linux sysfs (``/sys``) directly, without calling ``udevadm``
or other external tools, and provides two main entry points:

* :class:`USBPort`: A lightweight handle for a physical USB port. It stores
  only the port name and reads live state (connection status, USB descriptors,
  and TTYs) from sysfs on demand, so it stays valid across re-plugs.
* :func:`resolve_tty_path`: Turns a user-supplied path (``/dev/ttyUSB0``),
  short name (``ttyUSB0``), or USB serial ID into a canonical ``/dev/tty*``
  path.

Finding Devices and Ports
-------------------------

Look up a unique device by USB attributes, or list all connected devices:

.. code-block:: python

    from faultsmith.drivers.misc.usb_utils import USBPort

    # Find one specific device (raises if 0 or >1 devices match)
    port = USBPort.find(vendor_id="0403", product_id="6010", serial="FT1234")

    # List every connected USB device (or pass criteria to filter)
    for dev_port in USBPort.find_all():
        info = dev_port.info()
        print(dev_port.name, info.vendor_id, info.product_id, info.product)

You can also construct a :class:`USBPort` from an existing device node (a TTY,
``/dev/serial/by-id/...`` symlink, or ``/dev/bus/usb/...`` node):

.. code-block:: python

    from faultsmith.drivers.misc.usb_utils import USBPort, resolve_tty_path

    tty = resolve_tty_path("ttyUSB0")  # or "/dev/ttyUSB0", or a serial ID
    port = USBPort.from_devnode(tty)

    # Or directly from an lsusb bus/device node:
    port = USBPort.from_devnode("/dev/bus/usb/003/012")

Querying Live State and TTYs
----------------------------

Read descriptors or TTY paths whenever you need them. Re-query :meth:`USBPort.tty`
after any power cycle or reset in case the kernel assigned a new TTY number:

.. code-block:: python

    if port.is_connected:
        info = port.info()
        tty = port.tty()  # single TTY, e.g. "/dev/ttyACM0"

    # Multi-port adapters (e.g. FT2232H) expose multiple TTYs in interface order:
    jtag_tty, uart_tty = port.ttys()

Port Topology and ``uhubctl``
-----------------------------

Port names encode the upstream hub and port number directly—matching the
``-l`` (hub location) and ``-p`` (port number) flags of ``uhubctl``:

>>> from faultsmith.drivers.misc.usb_utils import USBPort
>>> port = USBPort("3-1.4")
>>> port.hub, port.port
('3-1', '4')
>>> USBPort("3-1").hub
'3'
>>> USBPort.from_hub_port("3-1", "4")
USBPort(name='3-1.4')

Exceptions
----------

* **Invalid input or missing paths**:

  * :class:`ValueError`: Malformed port name, empty or missing search criteria,
    or a path that does not point to a USB device or numbered TTY.
  * :class:`FileNotFoundError`: A caller-supplied path or sysfs directory does
    not exist.

* **Lookup failures** (both subclass :class:`LookupError`):

  * :class:`USBDeviceNotFoundError`: No matching device, empty port, or no TTY
    attached to the device.
  * :class:`USBDeviceAmbiguousError`: Multiple devices or TTYs matched where a
    single result was required.
"""

from __future__ import annotations

__doc_title__ = "USB Utilities"

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

#: Default root of the sysfs tree.
_DEFAULT_SYS_ROOT: Path = Path("/sys")

#: Default root of the device tree.
_DEFAULT_DEV_ROOT: Path = Path("/dev")

#: Kernel name of a USB device on a port (e.g. ``3-1``, ``3-1.4.2``).
_PORT_NAME_RE: re.Pattern[str] = re.compile(r"\d+-\d+(?:\.\d+)*")

#: Upstream hub location: a bus number or a port name (e.g. ``3``, ``3-1``).
_HUB_RE: re.Pattern[str] = re.compile(r"\d+(?:-\d+(?:\.\d+)*)?")

#: Port number on a hub (e.g. ``4``).
_PORT_NUM_RE: re.Pattern[str] = re.compile(r"\d+")

#: TTY device name (e.g. ``ttyACM0``, ``ttyUSB12``), excluding ``tty`` itself.
_TTY_NAME_RE: re.Pattern[str] = re.compile(r"tty[A-Za-z]*\d+")

#: USBTMC device name (e.g. ``usbtmc0``, ``usbtmc4``).
_USBTMC_NAME_RE: re.Pattern[str] = re.compile(r"usbtmc\d+")

#: Search criteria of :meth:`USBPort.find_all` mapped to sysfs attribute files.
_CRITERIA_ATTRS: dict[str, str] = {
    "vendor_id": "idVendor",
    "product_id": "idProduct",
    "serial": "serial",
    "manufacturer": "manufacturer",
    "product": "product",
}

#: Search criteria compared as case-insensitive hexadecimal IDs.
_HEX_CRITERIA: frozenset[str] = frozenset({"vendor_id", "product_id"})


class USBDeviceNotFoundError(LookupError):
    """Raised when a USB lookup finds no device, port, or TTY."""


class USBDeviceAmbiguousError(LookupError):
    """Raised when a USB lookup that needs exactly one result finds several."""


@dataclass(frozen=True)
class USBDeviceInfo:
    """Snapshot of a connected USB device's descriptors, read from sysfs."""

    #: Kernel USB bus number (sysfs ``busnum``), as printed by ``lsusb``.
    bus_num: int

    #: Kernel device number on the bus (sysfs ``devnum``); changes on re-plug.
    dev_num: int

    #: Vendor ID as 4-digit lowercase hex (sysfs ``idVendor``).
    vendor_id: str | None = None

    #: Product ID as 4-digit lowercase hex (sysfs ``idProduct``).
    product_id: str | None = None

    #: Serial number string (sysfs ``serial``), if the device reports one.
    serial: str | None = None

    #: Manufacturer string (sysfs ``manufacturer``).
    manufacturer: str | None = None

    #: Product string (sysfs ``product``).
    product: str | None = None

    #: Negotiated link speed in Mbit/s (sysfs ``speed``, e.g. ``"480"``).
    speed: str | None = None

    #: USB specification version (sysfs ``version``, e.g. ``"2.00"``).
    version: str | None = None

    #: Interface names (e.g. ``("3-1.4:1.0", "3-1.4:1.1")``) in interface order.
    interfaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class USBPort:
    """Handle for a physical USB port, identified by its kernel topology name.

    A :class:`USBPort` stores only its topology :attr:`name` (such as
    ``"3-1.4"``) and reads live state (:attr:`is_connected`, :meth:`info`,
    :meth:`tty`, :meth:`ttys`) from sysfs on each access. Because the physical
    port does not change when a device is power-cycled or re-plugged, the same
    :class:`USBPort` instance remains usable across re-enumeration.

    Equality and hashing compare only :attr:`name` (:attr:`sys_root` is
    ignored).
    """

    #: Kernel port name ``<bus>-<port>[.<port>...]`` (e.g. ``"3-1.4"``).
    name: str

    #: Root of the sysfs tree. Defaults to ``/sys``; tests pass a fake tree.
    sys_root: Path = field(default=_DEFAULT_SYS_ROOT, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Validate :attr:`name`.

        Raises:
            ValueError: If :attr:`name` is not a USB port name (for example a
                root hub ``"usb3"`` or an interface ``"3-1:1.0"``).
        """
        if not isinstance(self.name, str) or not _PORT_NAME_RE.fullmatch(self.name):
            raise ValueError(
                f"Invalid USB port name {self.name!r} "
                "(expected <bus>-<port>[.<port>...], e.g. '3-1.4')."
            )

    # -- Constructors ------------------------------------------------------- #

    @classmethod
    def from_hub_port(
        cls, hub: str, port: str, *, sys_root: Path = _DEFAULT_SYS_ROOT
    ) -> USBPort:
        """Build a port from its upstream hub location and port number.

        This is the inverse of :attr:`hub` and :attr:`port`, and accepts the
        location format of ``uhubctl`` (``-l``/``-p``).

        Args:
            hub: Bus number for root ports (``"3"``) or the hub's port name
                (``"3-1"``).
            port: Port number on that hub (``"4"``).
            sys_root: Root of the sysfs tree. Defaults to ``Path("/sys")``.

        Returns:
            The port, e.g. ``USBPort("3-4")`` or ``USBPort("3-1.4")``.

        Raises:
            ValueError: If ``hub`` or ``port`` is malformed.
        """
        if not _HUB_RE.fullmatch(hub):
            raise ValueError(f"Invalid USB hub location {hub!r}.")
        if not _PORT_NUM_RE.fullmatch(port):
            raise ValueError(f"Invalid USB port number {port!r}.")
        separator = "." if "-" in hub else "-"
        return cls(f"{hub}{separator}{port}", sys_root=sys_root)

    @classmethod
    def from_devnode(
        cls, path: str | os.PathLike[str], *, sys_root: Path = _DEFAULT_SYS_ROOT
    ) -> USBPort:
        """Return the port of the USB device that owns a device node.

        Accepts any character device the kernel attributes to a USB device:
        TTYs (``/dev/ttyACM0``), persistent links (``/dev/serial/by-id/...``)
        and raw USB nodes (``/dev/bus/usb/003/012``). The lookup uses
        ``<sys_root>/dev/char/<major>:<minor>``; ``udevadm`` is not needed.

        Args:
            path: Device node path. Symlinks are followed.
            sys_root: Root of the sysfs tree. Defaults to ``Path("/sys")``.

        Returns:
            The port the owning USB device is plugged into.

        Raises:
            FileNotFoundError: If ``path`` does not exist.
            ValueError: If ``path`` is not a character device or does not
                belong to a USB device on a port (e.g. ``/dev/ttyS0`` or a
                root hub node).
        """
        st = os.stat(path)
        if not stat.S_ISCHR(st.st_mode):
            raise ValueError(f"'{path}' is not a character device.")

        dev_id = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
        char_link = sys_root / "dev" / "char" / dev_id
        if not char_link.exists():
            raise ValueError(f"No sysfs entry for '{path}' (device {dev_id}).")

        stop = sys_root.resolve()
        current = char_link.resolve()
        while current not in (stop, current.parent):
            if (
                _PORT_NAME_RE.fullmatch(current.name)
                and (current / "idVendor").exists()
            ):
                return cls(current.name, sys_root=sys_root)
            current = current.parent
        raise ValueError(f"'{path}' does not belong to a USB device on a port.")

    @classmethod
    def find_all(
        cls,
        *,
        vendor_id: str | None = None,
        product_id: str | None = None,
        serial: str | None = None,
        manufacturer: str | None = None,
        product: str | None = None,
        sys_root: Path = _DEFAULT_SYS_ROOT,
    ) -> list[USBPort]:
        """Return the ports of all connected devices matching every given criterion.

        Criteria left at ``None`` are ignored, so a call without criteria lists
        every connected device. Root hubs (``usbN``) are never listed. Values
        are compared exactly after stripping whitespace; vendor and product
        IDs are case-insensitive and may carry a ``0x`` prefix.

        Args:
            vendor_id: Vendor ID (e.g. ``"0403"``). Defaults to None.
            product_id: Product ID (e.g. ``"6001"``). Defaults to None.
            serial: Serial number string. Defaults to None.
            manufacturer: Manufacturer string. Defaults to None.
            product: Product string. Defaults to None.
            sys_root: Root of the sysfs tree. Defaults to ``Path("/sys")``.

        Returns:
            Matching ports in natural topology order (``3-2`` before ``3-10``).

        Raises:
            ValueError: If a criterion is empty or whitespace only.
            FileNotFoundError: If ``<sys_root>/bus/usb/devices`` does not exist.
        """
        criteria = _build_criteria(
            vendor_id=vendor_id,
            product_id=product_id,
            serial=serial,
            manufacturer=manufacturer,
            product=product,
        )
        return cls._find_matching(criteria, sys_root)

    @classmethod
    def find(
        cls,
        *,
        vendor_id: str | None = None,
        product_id: str | None = None,
        serial: str | None = None,
        manufacturer: str | None = None,
        product: str | None = None,
        sys_root: Path = _DEFAULT_SYS_ROOT,
    ) -> USBPort:
        """Return the port of the one connected device matching every criterion.

        Matching works as in :meth:`find_all`, but at least one criterion is
        required and exactly one device must match.

        Args:
            vendor_id: Vendor ID (e.g. ``"0403"``). Defaults to None.
            product_id: Product ID (e.g. ``"6001"``). Defaults to None.
            serial: Serial number string. Defaults to None.
            manufacturer: Manufacturer string. Defaults to None.
            product: Product string. Defaults to None.
            sys_root: Root of the sysfs tree. Defaults to ``Path("/sys")``.

        Returns:
            The port of the matching device.

        Raises:
            ValueError: If no criterion is given or a criterion is empty.
            FileNotFoundError: If ``<sys_root>/bus/usb/devices`` does not exist.
            USBDeviceNotFoundError: If no connected device matches.
            USBDeviceAmbiguousError: If several connected devices match.
        """
        criteria = _build_criteria(
            vendor_id=vendor_id,
            product_id=product_id,
            serial=serial,
            manufacturer=manufacturer,
            product=product,
        )
        if not criteria:
            raise ValueError(
                "USBPort.find() needs at least one criterion; "
                "use USBPort.find_all() to list every device."
            )
        matches = cls._find_matching(criteria, sys_root)
        described = ", ".join(f"{key}={value!r}" for key, value in criteria.items())
        if not matches:
            raise USBDeviceNotFoundError(
                f"No connected USB device matches {described}."
            )
        if len(matches) > 1:
            names = ", ".join(port.name for port in matches)
            raise USBDeviceAmbiguousError(
                f"{len(matches)} USB devices match {described} (ports {names}); "
                "add a criterion such as serial=..."
            )
        return matches[0]

    @classmethod
    def _find_matching(cls, criteria: dict[str, str], sys_root: Path) -> list[USBPort]:
        """Return the ports of all connected devices matching normalized criteria.

        Args:
            criteria: Normalized criteria from :func:`_build_criteria`.
            sys_root: Root of the sysfs tree.

        Returns:
            Matching ports in natural topology order.

        Raises:
            FileNotFoundError: If ``<sys_root>/bus/usb/devices`` does not exist.
        """
        devices_dir = sys_root / "bus" / "usb" / "devices"
        if not devices_dir.is_dir():
            raise FileNotFoundError(f"USB sysfs directory '{devices_dir}' not found.")

        names = sorted(
            (e.name for e in devices_dir.iterdir() if _PORT_NAME_RE.fullmatch(e.name)),
            key=_natural_key,
        )
        ports = [cls(name, sys_root=sys_root) for name in names]
        return [port for port in ports if _matches(port.sysfs_dir, criteria)]

    # -- Topology (pure) ---------------------------------------------------- #

    @property
    def hub(self) -> str:
        """Upstream hub location: the bus number for root ports, else the hub's name.

        This is the value ``uhubctl`` expects for ``-l`` (e.g. ``"3"`` for
        ``3-1`` and ``"3-1"`` for ``3-1.4``).
        """
        head, separator, _ = self.name.rpartition(".")
        return head if separator else self.name.split("-", 1)[0]

    @property
    def port(self) -> str:
        """Port number on the upstream hub, as ``uhubctl`` expects for ``-p``."""
        return re.split(r"[-.]", self.name)[-1]

    # -- Live state (reads sysfs) ------------------------------------------- #

    @property
    def sysfs_dir(self) -> Path:
        """Sysfs directory of the device on this port (exists only while connected)."""
        return self.sys_root / "bus" / "usb" / "devices" / self.name

    @property
    def is_connected(self) -> bool:
        """Whether a USB device is currently enumerated on this port."""
        return self.sysfs_dir.is_dir()

    def info(self) -> USBDeviceInfo:
        """Read the descriptors of the device currently on this port.

        Returns:
            A snapshot of the device's descriptors. Attributes the device does
            not report (or that cannot be read) are ``None``.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port.
        """
        device_dir = self._connected_dir()
        bus_num = _read_attr(device_dir, "busnum")
        dev_num = _read_attr(device_dir, "devnum")
        if bus_num is None or dev_num is None:
            raise USBDeviceNotFoundError(
                f"USB device on port {self.name} disappeared while being read."
            )
        return USBDeviceInfo(
            bus_num=int(bus_num),
            dev_num=int(dev_num),
            vendor_id=_read_attr(device_dir, "idVendor"),
            product_id=_read_attr(device_dir, "idProduct"),
            serial=_read_attr(device_dir, "serial"),
            manufacturer=_read_attr(device_dir, "manufacturer"),
            product=_read_attr(device_dir, "product"),
            speed=_read_attr(device_dir, "speed"),
            version=_read_attr(device_dir, "version"),
            interfaces=tuple(i.name for i in self._interface_dirs(device_dir)),
        )

    def ttys(self, *, dev_root: Path = _DEFAULT_DEV_ROOT) -> list[str]:
        """Return the TTY paths of the device on this port, in interface order.

        Only the device's own interfaces are searched. If the port holds a
        hub, TTYs of devices behind that hub are not included.

        Args:
            dev_root: Root of the devfs tree. Defaults to ``Path("/dev")``.

        Returns:
            TTY paths such as ``["/dev/ttyACM0"]``; empty if the device has no
            TTY.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port.
        """
        interface_dirs = self._interface_dirs(self._connected_dir())
        try:
            names = [name for iface in interface_dirs for name in _tty_names(iface)]
        except FileNotFoundError as err:
            raise USBDeviceNotFoundError(
                f"USB device on port {self.name} disappeared while being read."
            ) from err
        return [str(dev_root / name) for name in dict.fromkeys(names)]

    def tty(self, *, dev_root: Path = _DEFAULT_DEV_ROOT) -> str:
        """Return the single TTY path of the device on this port.

        Args:
            dev_root: Root of the devfs tree. Defaults to ``Path("/dev")``.

        Returns:
            The TTY path, e.g. ``"/dev/ttyACM0"``.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port or
                the device has no TTY.
            USBDeviceAmbiguousError: If the device has several TTYs; pick one
                from :meth:`ttys` instead.
        """
        ttys = self.ttys(dev_root=dev_root)
        if not ttys:
            raise USBDeviceNotFoundError(f"USB device on port {self.name} has no TTY.")
        if len(ttys) > 1:
            raise USBDeviceAmbiguousError(
                f"USB device on port {self.name} has several TTYs "
                f"({', '.join(ttys)}); pick one from ttys()."
            )
        return ttys[0]

    def usbtmcs(self, *, dev_root: Path = _DEFAULT_DEV_ROOT) -> list[str]:
        """Return the USBTMC device paths of the device on this port.

        Only the device's own interfaces are searched. If the port holds a
        hub, USBTMC nodes of devices behind that hub are not included.

        Args:
            dev_root: Root of the devfs tree. Defaults to ``Path("/dev")``.

        Returns:
            USBTMC device paths such as ``["/dev/usbtmc0"]``; empty if the
            device has no USBTMC interface.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port.
        """
        interface_dirs = self._interface_dirs(self._connected_dir())
        try:
            names = [name for iface in interface_dirs for name in _usbtmc_names(iface)]
        except FileNotFoundError as err:
            raise USBDeviceNotFoundError(
                f"USB device on port {self.name} disappeared while being read."
            ) from err
        return [str(dev_root / name) for name in dict.fromkeys(names)]

    def usbtmc(self, *, dev_root: Path = _DEFAULT_DEV_ROOT) -> str:
        """Return the single USBTMC device path of the device on this port.

        Args:
            dev_root: Root of the devfs tree. Defaults to ``Path("/dev")``.

        Returns:
            The USBTMC path, e.g. ``"/dev/usbtmc0"``.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port or
                the device has no USBTMC interface.
            USBDeviceAmbiguousError: If the device has several USBTMC nodes;
                pick one from :meth:`usbtmcs` instead.
        """
        nodes = self.usbtmcs(dev_root=dev_root)
        if not nodes:
            raise USBDeviceNotFoundError(
                f"USB device on port {self.name} has no USBTMC interface."
            )
        if len(nodes) > 1:
            raise USBDeviceAmbiguousError(
                f"USB device on port {self.name} has several USBTMC nodes "
                f"({', '.join(nodes)}); pick one from usbtmcs()."
            )
        return nodes[0]

    def _connected_dir(self) -> Path:
        """Return :attr:`sysfs_dir`, checking that a device is connected.

        Returns:
            The sysfs directory of the connected device.

        Raises:
            USBDeviceNotFoundError: If no device is connected to this port.
        """
        if not self.is_connected:
            raise USBDeviceNotFoundError(
                f"No USB device connected to port {self.name}."
            )
        return self.sysfs_dir

    def _interface_dirs(self, device_dir: Path) -> list[Path]:
        """Return the device's interface directories in interface order.

        Args:
            device_dir: Sysfs directory of the device on this port.

        Returns:
            Interface directories (e.g. ``.../3-1.4:1.0``), naturally sorted.

        Raises:
            USBDeviceNotFoundError: If the device disappears while being read.
        """
        prefix = f"{self.name}:"
        try:
            interfaces = [e for e in device_dir.iterdir() if e.name.startswith(prefix)]
        except FileNotFoundError as err:
            raise USBDeviceNotFoundError(
                f"USB device on port {self.name} disappeared while being read."
            ) from err
        return sorted(interfaces, key=lambda entry: _natural_key(entry.name))


# ---------------------------------------------------------------------------- #
#                                 TTY Resolution                               #
# ---------------------------------------------------------------------------- #


def resolve_tty_path(tty_or_id: str, *, dev_root: Path = _DEFAULT_DEV_ROOT) -> str:
    r"""Resolve a path, device name, or USB serial ID to a devfs TTY path.

    Turns a user-supplied TTY identifier into the underlying devfs device node
    path (such as ``/dev/ttyUSB0``) by following symlinks and verifying that the
    target exists and is a numbered TTY (``tty[A-Za-z]*\d+``).

    ``tty_or_id`` is stripped of surrounding whitespace and interpreted by form:

    * **Absolute path** (e.g. ``/dev/ttyUSB0`` or a ``/dev/serial/by-id/...``
      symlink): checked for existence and resolved to its target devfs node.
    * **Bare TTY name** (e.g. ``ttyUSB0`` or ``ttyACM0``): looked up directly
      under ``dev_root``.
    * **Serial ID substring**: anything else is matched as a substring of the
      symlink names in ``<dev_root>/serial/by-id``, which encode vendor,
      product, serial number, and interface (for example,
      ``usb-FTDI_FT232R_A1B2-if00-port0``).

    Examples:
        .. code-block:: python

            resolve_tty_path("/dev/ttyUSB0")  # "/dev/ttyUSB0"
            resolve_tty_path("ttyACM0")  # "/dev/ttyACM0"
            resolve_tty_path("A1B2")  # "/dev/ttyUSB0" via by-id link
            resolve_tty_path("A1B2-if01")  # 2nd port of a multi-port adapter

    Args:
        tty_or_id: Absolute TTY path, bare TTY device name, or USB serial ID
            substring. Surrounding whitespace is ignored.
        dev_root: Root of the devfs tree. Defaults to ``Path("/dev")``.

    Returns:
        Resolved devfs TTY path with all symlinks expanded (e.g.
        ``"/dev/ttyUSB0"``).

    Raises:
        ValueError: If ``tty_or_id`` is empty or resolves to something other
            than a numbered TTY (e.g. ``/dev/null`` or ``/dev/tty``).
        FileNotFoundError: If the candidate path or device name does not exist.
        USBDeviceNotFoundError: If no by-id symlink matches the serial ID.
        USBDeviceAmbiguousError: If by-id symlinks for several TTYs match.
    """
    value = tty_or_id.strip()
    if not value:
        raise ValueError("TTY path or serial ID must not be empty.")

    if value.startswith("/"):
        candidate = Path(value)
    elif _TTY_NAME_RE.fullmatch(value):
        candidate = dev_root / value
    else:
        candidate = _find_by_id(value, dev_root / "serial" / "by-id")

    if not candidate.exists():
        raise FileNotFoundError(f"TTY '{candidate}' does not exist.")
    resolved = candidate.resolve()
    if not _TTY_NAME_RE.fullmatch(resolved.name):
        raise ValueError(f"'{value}' resolves to '{resolved}', which is not a TTY.")
    return str(resolved)


def _find_by_id(serial_id: str, by_id_dir: Path) -> Path:
    """Return the TTY whose by-id link names contain ``serial_id``.

    Args:
        serial_id: Non-empty substring of a link name in ``by_id_dir``.
        by_id_dir: Directory of persistent serial links (``/dev/serial/by-id``).

    Returns:
        The resolved target of the matching links.

    Raises:
        USBDeviceNotFoundError: If no link name contains ``serial_id``.
        USBDeviceAmbiguousError: If links to several TTYs match.
    """
    if not by_id_dir.is_dir():
        raise USBDeviceNotFoundError(
            f"No serial device matches '{serial_id}': '{by_id_dir}' does not "
            "exist (no USB serial device is connected)."
        )

    targets: dict[Path, str] = {}
    for link in sorted(by_id_dir.iterdir(), key=lambda entry: entry.name):
        if serial_id in link.name:
            targets.setdefault(link.resolve(), link.name)

    if not targets:
        raise USBDeviceNotFoundError(f"No serial device matches '{serial_id}'.")
    if len(targets) > 1:
        listed = ", ".join(f"{target} ({name})" for target, name in targets.items())
        raise USBDeviceAmbiguousError(
            f"'{serial_id}' matches several TTYs: {listed}. Use a longer part of "
            "the by-id name, e.g. with the interface suffix '-if00'."
        )
    return next(iter(targets))


# ---------------------------------------------------------------------------- #
#                                   Helpers                                    #
# ---------------------------------------------------------------------------- #


def _natural_key(name: str) -> tuple[str | int, ...]:
    """Return a sort key that orders embedded numbers numerically.

    Args:
        name: Name to sort (e.g. ``"3-10"`` or ``"3-1.4:1.0"``).

    Returns:
        Alternating text and integer parts (``"3-10"`` sorts after ``"3-2"``).
    """
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name))


def _read_attr(device_dir: Path, name: str) -> str | None:
    """Read and strip one sysfs attribute file.

    Args:
        device_dir: Sysfs directory of a USB device.
        name: Attribute file name (e.g. ``"idVendor"``).

    Returns:
        The stripped value, or ``None`` if the file is missing or unreadable.
    """
    try:
        return (device_dir / name).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _build_criteria(**criteria: str | None) -> dict[str, str]:
    """Validate and normalize the search criteria of :meth:`USBPort.find_all`.

    Args:
        **criteria: Criteria by name; ``None`` values are dropped.

    Returns:
        Stripped criteria; vendor and product IDs lowercased without ``0x``.

    Raises:
        ValueError: If a criterion is empty or whitespace only.
    """
    normalized: dict[str, str] = {}
    for key, value in criteria.items():
        if value is None:
            continue
        text = value.strip()
        if key in _HEX_CRITERIA:
            text = text.lower().removeprefix("0x")
        if not text:
            raise ValueError(f"Search criterion {key}={value!r} must not be empty.")
        normalized[key] = text
    return normalized


def _matches(device_dir: Path, criteria: dict[str, str]) -> bool:
    """Check whether a device's sysfs attributes match all criteria.

    Args:
        device_dir: Sysfs directory of a USB device.
        criteria: Normalized criteria from :func:`_build_criteria`.

    Returns:
        True if every criterion equals the device's attribute. A device that
        disappears during the check does not match.
    """
    for key, expected in criteria.items():
        actual = _read_attr(device_dir, _CRITERIA_ATTRS[key])
        if actual is not None and key in _HEX_CRITERIA:
            actual = actual.lower()
        if actual != expected:
            return False
    return True


def _tty_names(interface_dir: Path) -> list[str]:
    """Return the TTY names below one USB interface directory.

    Covers the ``cdc_acm`` layout (``<interface>/tty/ttyACM0``) and the
    ``usb-serial`` layout (``<interface>/ttyUSB0``).

    Args:
        interface_dir: Sysfs directory of a USB interface.

    Returns:
        TTY names, naturally sorted.
    """
    names = {e.name for e in interface_dir.iterdir() if _TTY_NAME_RE.fullmatch(e.name)}
    class_dir = interface_dir / "tty"
    if class_dir.is_dir():
        names.update(
            e.name for e in class_dir.iterdir() if _TTY_NAME_RE.fullmatch(e.name)
        )
    return sorted(names, key=_natural_key)


def _usbtmc_names(interface_dir: Path) -> list[str]:
    """Return the USBTMC device names below one USB interface directory.

    Covers the standard ``usbmisc`` class layout
    (``<interface>/usbmisc/usbtmc0``) as well as direct entries.

    Args:
        interface_dir: Sysfs directory of a USB interface.

    Returns:
        USBTMC device names, naturally sorted.
    """
    names = {
        e.name for e in interface_dir.iterdir() if _USBTMC_NAME_RE.fullmatch(e.name)
    }
    class_dir = interface_dir / "usbmisc"
    if class_dir.is_dir():
        names.update(
            e.name for e in class_dir.iterdir() if _USBTMC_NAME_RE.fullmatch(e.name)
        )
    return sorted(names, key=_natural_key)


__all__ = [
    "USBDeviceAmbiguousError",
    "USBDeviceInfo",
    "USBDeviceNotFoundError",
    "USBPort",
    "resolve_tty_path",
]
