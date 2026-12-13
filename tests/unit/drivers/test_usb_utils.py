# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.misc.usb_utils`."""

import dataclasses
import os
from pathlib import Path
from typing import Any

import pytest

from faultsmith.drivers.misc.usb_utils import (
    USBDeviceAmbiguousError,
    USBDeviceInfo,
    USBDeviceNotFoundError,
    USBPort,
    resolve_tty_path,
)

#: ``<major>:<minor>`` of ``/dev/null``, a character device present on every Linux.
_NULL_DEV_ID: str = (
    f"{os.major(os.stat('/dev/null').st_rdev)}:{os.minor(os.stat('/dev/null').st_rdev)}"
)


class _FakeSysfs:
    """Fake ``/sys`` tree mirroring the kernel's USB layout.

    Device directories nest like ``devices/pci0000:00/usb3/3-1/3-1.4``, and
    ``bus/usb/devices`` holds symlinks to every device and interface, as on a
    real system.
    """

    #: Root of the fake sysfs tree (passed as ``sys_root``).
    root: Path

    #: Real directory of each created device or root hub, by name.
    _dirs: dict[str, Path]

    def __init__(self, root: Path) -> None:
        """Create the empty fake tree.

        Args:
            root: Directory acting as ``/sys``.
        """
        self.root = root
        self._dirs = {}
        (root / "bus" / "usb" / "devices").mkdir(parents=True)
        (root / "dev" / "char").mkdir(parents=True)

    def _link(self, name: str, target: Path) -> None:
        """Add a ``bus/usb/devices/<name>`` symlink.

        Args:
            name: Link name.
            target: Real directory the link points to.
        """
        (self.root / "bus" / "usb" / "devices" / name).symlink_to(target)

    def add_root_hub(self, bus: int) -> Path:
        """Create root hub ``usb<bus>`` (idempotent).

        Args:
            bus: Bus number.

        Returns:
            The root hub directory.
        """
        name = f"usb{bus}"
        if name not in self._dirs:
            hub_dir = self.root / "devices" / "pci0000:00" / name
            hub_dir.mkdir(parents=True)
            (hub_dir / "idVendor").write_text("1d6b\n", encoding="utf-8")
            self._link(name, hub_dir)
            self._dirs[name] = hub_dir
        return self._dirs[name]

    def add_device(
        self,
        name: str,
        attrs: dict[str, str | None] | None = None,
        interfaces: dict[str, list[str]] | None = None,
    ) -> Path:
        """Create a USB device below its parent hub.

        Args:
            name: Port name (e.g. ``"3-1.4"``). Its parent must already exist.
            attrs: Attribute files to write over the defaults (``busnum``,
                ``devnum``, ``idVendor``, ``idProduct``); ``None`` omits a
                file. Defaults to None.
            interfaces: Interface suffix (e.g. ``"1.0"``) mapped to TTY names.
                ``ttyACM*`` use the cdc_acm layout, others the usb-serial
                layout. Defaults to None.

        Returns:
            The device directory.
        """
        bus = name.split("-", 1)[0]
        parent_name = name.rpartition(".")[0] or f"usb{bus}"
        parent = (
            self.add_root_hub(int(bus)) if "." not in name else self._dirs[parent_name]
        )

        device_dir = parent / name
        device_dir.mkdir()
        values: dict[str, str | None] = {
            "busnum": bus,
            "devnum": str(len(self._dirs) + 1),
            "idVendor": "1234",
            "idProduct": "5678",
        }
        values.update(attrs or {})
        for attr, value in values.items():
            if value is not None:
                (device_dir / attr).write_text(f"{value}\n", encoding="utf-8")

        for suffix, ttys in (interfaces or {}).items():
            iface_dir = device_dir / f"{name}:{suffix}"
            iface_dir.mkdir()
            self._link(iface_dir.name, iface_dir)
            for tty in ttys:
                if tty.startswith("ttyACM"):
                    (iface_dir / "tty" / tty).mkdir(parents=True)
                else:
                    (iface_dir / tty / "tty" / tty).mkdir(parents=True)

        self._link(name, device_dir)
        self._dirs[name] = device_dir
        return device_dir

    def link_null(self, target: Path) -> None:
        """Point ``dev/char/<major>:<minor>`` of ``/dev/null`` to ``target``.

        Args:
            target: Sysfs directory that should own ``/dev/null``.
        """
        (self.root / "dev" / "char" / _NULL_DEV_ID).symlink_to(target)


@pytest.fixture
def sysfs(tmp_path: Path) -> _FakeSysfs:
    """Return an empty fake sysfs tree.

    Args:
        tmp_path: Pytest temporary directory fixture.

    Returns:
        The fake tree rooted at ``tmp_path / "sys"``.
    """
    return _FakeSysfs(tmp_path / "sys")


# ---------------------------------------------------------------------------- #
#                           Names & Topology (pure)                            #
# ---------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "hub", "port"),
    [
        ("3-1", "3", "1"),
        ("12-34", "12", "34"),
        ("3-1.4", "3-1", "4"),
        ("12-3.4.5", "12-3.4", "5"),
    ],
)
def test_hub_and_port_properties(name: str, hub: str, port: str) -> None:
    """Verify ``hub``/``port`` for root, nested, and deeply nested ports.

    Args:
        name: Port name.
        hub: Expected upstream hub location.
        port: Expected port number.
    """
    usb_port = USBPort(name)
    assert (usb_port.hub, usb_port.port) == (hub, port)
    assert USBPort.from_hub_port(usb_port.hub, usb_port.port) == usb_port


@pytest.mark.parametrize(
    "name",
    ["", "3", "usb3", "3-", "-1", "3-1.", "3-1:1.0", "3-a", "../3-1", "3-1\n", " 3-1"],
)
def test_invalid_port_name_rejected(name: str) -> None:
    """Verify malformed names, root hubs, and interfaces are rejected.

    Args:
        name: Invalid port name.
    """
    with pytest.raises(ValueError, match="Invalid USB port name"):
        USBPort(name)


def test_non_string_port_name_rejected() -> None:
    """Verify a non-string name is rejected instead of crashing later."""
    not_a_name: Any = 31
    with pytest.raises(ValueError, match="Invalid USB port name"):
        USBPort(not_a_name)


@pytest.mark.parametrize(
    ("hub", "port", "expected"),
    [("3", "1", "3-1"), ("3-1", "4", "3-1.4"), ("12-3.4", "5", "12-3.4.5")],
)
def test_from_hub_port(hub: str, port: str, expected: str) -> None:
    """Verify root hubs join with ``-`` and external hubs with ``.``.

    Args:
        hub: Upstream hub location.
        port: Port number.
        expected: Expected port name.
    """
    assert USBPort.from_hub_port(hub, port).name == expected


@pytest.mark.parametrize(
    ("hub", "port", "match"),
    [
        ("", "1", "hub location"),
        ("usb3", "1", "hub location"),
        ("3-1.", "2", "hub location"),
        ("3-1:1.0", "1", "hub location"),
        ("3", "", "port number"),
        ("3", "2a", "port number"),
        ("3", "../x", "port number"),
    ],
)
def test_from_hub_port_invalid(hub: str, port: str, match: str) -> None:
    """Verify malformed hub locations and port numbers are rejected.

    Args:
        hub: Candidate hub location.
        port: Candidate port number.
        match: Expected error message fragment.
    """
    with pytest.raises(ValueError, match=match):
        USBPort.from_hub_port(hub, port)


def test_value_semantics(tmp_path: Path) -> None:
    """Verify equality, hashing, repr, and immutability ignore ``sys_root``.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    a = USBPort("3-1", sys_root=tmp_path / "a")
    b = USBPort("3-1", sys_root=tmp_path / "b")
    assert a == b
    assert hash(a) == hash(b)
    assert len({a, b, USBPort("3-2")}) == 2
    assert repr(a) == "USBPort(name='3-1')"
    assert USBPort("3-1").sys_root == Path("/sys")
    assert USBPort.from_hub_port("3", "1", sys_root=tmp_path).sys_root == tmp_path
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.name = "3-2"  # ty: ignore[invalid-assignment] - asserts frozen dataclass


# ---------------------------------------------------------------------------- #
#                            Connection & info()                               #
# ---------------------------------------------------------------------------- #


def test_sysfs_dir_and_is_connected(sysfs: _FakeSysfs) -> None:
    """Verify ``sysfs_dir`` location and ``is_connected`` for present/absent ports.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1")
    port = USBPort("3-1", sys_root=sysfs.root)
    assert port.sysfs_dir == sysfs.root / "bus" / "usb" / "devices" / "3-1"
    assert port.is_connected
    assert not USBPort("3-9", sys_root=sysfs.root).is_connected


def test_info_reads_all_fields(sysfs: _FakeSysfs) -> None:
    """Verify every descriptor field, int bus/dev, and natural interface order.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device(
        "3-1",
        attrs={
            "busnum": "3",
            "devnum": "42",
            "idVendor": "10c4",
            "idProduct": "ea60",
            "serial": "0001",
            "manufacturer": "Silicon Labs",
            "product": "CP2102 USB to UART",
            "speed": "12",
            "version": " 2.00",
        },
        interfaces={"1.10": [], "1.2": [], "1.0": []},
    )
    sysfs.add_device("3-1.4", interfaces={"1.0": []})

    info = USBPort("3-1", sys_root=sysfs.root).info()
    assert info == USBDeviceInfo(
        bus_num=3,
        dev_num=42,
        vendor_id="10c4",
        product_id="ea60",
        serial="0001",
        manufacturer="Silicon Labs",
        product="CP2102 USB to UART",
        speed="12",
        version="2.00",
        interfaces=("3-1:1.0", "3-1:1.2", "3-1:1.10"),
    )


def test_info_missing_and_unreadable_attributes(sysfs: _FakeSysfs) -> None:
    """Verify absent and unreadable optional attributes become ``None``.

    Args:
        sysfs: Fake sysfs tree.
    """
    device_dir = sysfs.add_device("3-1", attrs={"idProduct": None})
    (device_dir / "serial").mkdir()  # reading a directory raises an OSError

    info = USBPort("3-1", sys_root=sysfs.root).info()
    assert info.vendor_id == "1234"
    assert info.product_id is None
    assert info.serial is None
    assert info.manufacturer is None
    assert info.interfaces == ()


def test_info_without_busnum_reports_disappeared(sysfs: _FakeSysfs) -> None:
    """Verify a device losing ``busnum`` mid-read raises ``USBDeviceNotFoundError``.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1", attrs={"busnum": None})
    with pytest.raises(USBDeviceNotFoundError, match="disappeared"):
        USBPort("3-1", sys_root=sysfs.root).info()


def test_disconnected_port_raises(sysfs: _FakeSysfs) -> None:
    """Verify live reads on an empty port raise ``USBDeviceNotFoundError``.

    Args:
        sysfs: Fake sysfs tree.
    """
    port = USBPort("3-9", sys_root=sysfs.root)
    for read in (port.info, port.ttys, port.tty):
        with pytest.raises(USBDeviceNotFoundError, match="No USB device connected"):
            read()


# ---------------------------------------------------------------------------- #
#                               ttys() & tty()                                 #
# ---------------------------------------------------------------------------- #


def test_ttys_cdc_acm_layout(sysfs: _FakeSysfs) -> None:
    """Verify a cdc_acm TTY (``<iface>/tty/ttyACM0``) is found.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1", interfaces={"1.0": [], "1.1": ["ttyACM0"]})
    port = USBPort("3-1", sys_root=sysfs.root)
    assert port.ttys() == ["/dev/ttyACM0"]
    assert port.tty() == "/dev/ttyACM0"


def test_ttys_usb_serial_layout(sysfs: _FakeSysfs) -> None:
    """Verify a usb-serial TTY (``<iface>/ttyUSB0``) is found once.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1", interfaces={"1.0": ["ttyUSB0"]})
    assert USBPort("3-1", sys_root=sysfs.root).tty() == "/dev/ttyUSB0"


def test_ttys_and_tty_respect_dev_root(sysfs: _FakeSysfs, tmp_path: Path) -> None:
    """Verify ``ttys()`` and ``tty()`` build paths under an injected ``dev_root``.

    Args:
        sysfs: Fake sysfs tree.
        tmp_path: Pytest temporary directory used as a fake devfs root.
    """
    sysfs.add_device("3-1", interfaces={"1.0": ["ttyACM0"]})
    custom_dev = tmp_path / "dev"
    port = USBPort("3-1", sys_root=sysfs.root)
    assert port.ttys(dev_root=custom_dev) == [str(custom_dev / "ttyACM0")]
    assert port.tty(dev_root=custom_dev) == str(custom_dev / "ttyACM0")


def test_ttys_multi_port_adapter_in_interface_order(sysfs: _FakeSysfs) -> None:
    """Verify several TTYs come in natural interface order and ``tty()`` refuses.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device(
        "3-1",
        interfaces={"1.10": ["ttyUSB9"], "1.2": ["ttyUSB10"], "1.0": ["ttyUSB2"]},
    )
    port = USBPort("3-1", sys_root=sysfs.root)
    assert port.ttys() == ["/dev/ttyUSB2", "/dev/ttyUSB10", "/dev/ttyUSB9"]
    with pytest.raises(USBDeviceAmbiguousError, match=r"several TTYs.*ttys\(\)"):
        port.tty()


def test_ttys_deduplicates_names(sysfs: _FakeSysfs) -> None:
    """Verify a TTY listed in both layouts or interfaces is reported once.

    Args:
        sysfs: Fake sysfs tree.
    """
    device_dir = sysfs.add_device("3-1", interfaces={"1.0": ["ttyACM0"], "1.1": []})
    (device_dir / "3-1:1.0" / "ttyACM0").mkdir()
    (device_dir / "3-1:1.1" / "tty" / "ttyACM0").mkdir(parents=True)
    assert USBPort("3-1", sys_root=sysfs.root).ttys() == ["/dev/ttyACM0"]


def test_ttys_ignores_non_tty_entries(sysfs: _FakeSysfs) -> None:
    """Verify ``tty`` class dirs, ``tty:`` links, and other entries are skipped.

    Args:
        sysfs: Fake sysfs tree.
    """
    device_dir = sysfs.add_device("3-1", interfaces={"1.0": []})
    iface = device_dir / "3-1:1.0"
    (iface / "tty").mkdir()
    (iface / "tty:ttyACM0").mkdir()
    (iface / "ep_81").mkdir()
    (device_dir / "ttyFAKE0").mkdir()  # not inside an interface
    port = USBPort("3-1", sys_root=sysfs.root)
    assert port.ttys() == []
    with pytest.raises(USBDeviceNotFoundError, match="has no TTY"):
        port.tty()


def test_hub_does_not_report_tty_of_device_behind_it(sysfs: _FakeSysfs) -> None:
    """Verify a hub port never returns TTYs of downstream devices (regression).

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1", interfaces={"1.0": []})
    sysfs.add_device("3-1.3", interfaces={"1.0": [], "1.1": ["ttyACM0"]})
    assert USBPort("3-1", sys_root=sysfs.root).ttys() == []
    assert USBPort("3-1.3", sys_root=sysfs.root).ttys() == ["/dev/ttyACM0"]


def test_info_raises_not_found_if_device_vanishes_before_iterdir(
    sysfs: _FakeSysfs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ``info()`` converts unplug ``FileNotFoundError`` to not-found error.

    Args:
        sysfs: Fake sysfs tree.
        monkeypatch: Pytest monkeypatch fixture.
    """
    sysfs.add_device("3-1")
    port = USBPort("3-1", sys_root=sysfs.root)
    real_iterdir = Path.iterdir

    def _vanishing_iterdir(path: Path) -> object:
        if path == port.sysfs_dir:
            raise FileNotFoundError(path)
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", _vanishing_iterdir)
    with pytest.raises(USBDeviceNotFoundError, match="disappeared"):
        port.info()


def test_ttys_and_tty_raise_not_found_if_interface_vanishes(
    sysfs: _FakeSysfs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ``ttys()`` and ``tty()`` convert unplug ``FileNotFoundError``.

    Args:
        sysfs: Fake sysfs tree.
        monkeypatch: Pytest monkeypatch fixture.
    """
    sysfs.add_device("3-1", interfaces={"1.0": ["ttyACM0"]})
    port = USBPort("3-1", sys_root=sysfs.root)
    iface_dir = port.sysfs_dir / "3-1:1.0"
    real_iterdir = Path.iterdir

    def _vanishing_iterdir(path: Path) -> object:
        if path == iface_dir:
            raise FileNotFoundError(path)
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", _vanishing_iterdir)
    with pytest.raises(USBDeviceNotFoundError, match="disappeared"):
        port.ttys()
    with pytest.raises(USBDeviceNotFoundError, match="disappeared"):
        port.tty()


def test_tty_waits_for_device_and_tty_until_timeout(
    sysfs: _FakeSysfs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ``tty(timeout=...)`` polls until the USB device and TTY appear.

    Args:
        sysfs: Fake sysfs tree.
        monkeypatch: Pytest monkeypatch fixture.
    """
    port = USBPort("3-1", sys_root=sysfs.root)
    sleeps: list[float] = []

    def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            # USB device appears in sysfs first, without a bound TTY interface yet.
            sysfs.add_device("3-1")
        elif len(sleeps) == 2:
            # CDC/ACM interface finishes binding and exposes the TTY.
            (port.sysfs_dir / "3-1:1.0" / "tty" / "ttyACM1").mkdir(parents=True)

    monkeypatch.setattr("faultsmith.drivers.misc.usb_utils.time.sleep", _fake_sleep)
    assert port.tty(timeout=5.0, poll_interval=0.1) == "/dev/ttyACM1"
    assert sleeps == [0.1, 0.1]


def test_tty_timeout_expires_with_not_found(
    sysfs: _FakeSysfs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ``tty(timeout=...)`` raises ``USBDeviceNotFoundError`` on expiry.

    Args:
        sysfs: Fake sysfs tree.
        monkeypatch: Pytest monkeypatch fixture.
    """
    port = USBPort("3-1.4", sys_root=sysfs.root)
    ticks = iter([0.0, 0.5, 1.0])
    monkeypatch.setattr(
        "faultsmith.drivers.misc.usb_utils.time.monotonic", lambda: next(ticks)
    )
    monkeypatch.setattr("faultsmith.drivers.misc.usb_utils.time.sleep", lambda _s: None)

    with pytest.raises(USBDeviceNotFoundError):
        port.tty(timeout=1.0, poll_interval=0.2)


@pytest.mark.parametrize(
    ("timeout", "poll_interval", "exc_type", "match"),
    [
        (-1.0, 0.2, ValueError, "timeout"),
        (float("nan"), 0.2, ValueError, "timeout"),
        (float("inf"), 0.2, ValueError, "timeout"),
        (True, 0.2, TypeError, "timeout"),
        (1.0, 0.0, ValueError, "poll_interval"),
        (1.0, -0.1, ValueError, "poll_interval"),
        (1.0, float("nan"), ValueError, "poll_interval"),
        (1.0, True, TypeError, "poll_interval"),
    ],
)
def test_tty_rejects_invalid_wait_parameters(
    sysfs: _FakeSysfs,
    timeout: float,
    poll_interval: float,
    exc_type: type[Exception],
    match: str,
) -> None:
    """Verify ``tty()`` validates ``timeout`` and ``poll_interval``.

    Args:
        sysfs: Fake sysfs tree.
        timeout: Timeout value under test.
        poll_interval: Poll interval value under test.
        exc_type: Expected exception type.
        match: Expected substring in the exception message.
    """
    port = USBPort("3-1.4", sys_root=sysfs.root)
    with pytest.raises(exc_type, match=match):
        port.tty(timeout=timeout, poll_interval=poll_interval)


# ---------------------------------------------------------------------------- #
#                              find_all() & find()                             #
# ---------------------------------------------------------------------------- #


@pytest.fixture
def populated(sysfs: _FakeSysfs) -> _FakeSysfs:
    """Return a fake tree with hubs, nested devices, and interfaces.

    Args:
        sysfs: Empty fake sysfs tree.

    Returns:
        The populated tree.
    """
    sysfs.add_device("3-10", attrs={"idVendor": "8087", "idProduct": "0026"})
    sysfs.add_device("3-2", attrs={"idVendor": "32d7", "idProduct": "0001"})
    sysfs.add_device("3-1", attrs={"idVendor": "05e3", "idProduct": "0610"})
    sysfs.add_device(
        "3-1.3",
        attrs={
            "idVendor": "2b3e",
            "idProduct": "ace5",
            "serial": "HUSKY1",
            "manufacturer": "NewAE Technology Inc.",
            "product": "ChipWhisperer Husky",
        },
        interfaces={"1.0": [], "1.1": ["ttyACM0"]},
    )
    sysfs.add_device(
        "7-3", attrs={"idVendor": "0403", "idProduct": "6001", "serial": "A"}
    )
    sysfs.add_device(
        "7-3.1", attrs={"idVendor": "0403", "idProduct": "6010", "serial": "B"}
    )
    return sysfs


def _names(ports: list[USBPort]) -> list[str]:
    """Return the names of ``ports``.

    Args:
        ports: Ports to name.

    Returns:
        Port names in the given order.
    """
    return [port.name for port in ports]


def test_find_all_lists_devices_in_natural_order(populated: _FakeSysfs) -> None:
    """Verify all devices are listed, root hubs and interfaces skipped, sorted.

    Args:
        populated: Fake sysfs tree with devices.
    """
    ports = USBPort.find_all(sys_root=populated.root)
    assert _names(ports) == ["3-1", "3-1.3", "3-2", "3-10", "7-3", "7-3.1"]
    assert all(port.sys_root == populated.root for port in ports)


@pytest.mark.parametrize(
    ("criteria", "expected"),
    [
        ({"vendor_id": "0403"}, ["7-3", "7-3.1"]),
        ({"vendor_id": " 0X0403 "}, ["7-3", "7-3.1"]),
        ({"vendor_id": "0403", "product_id": "0x6010"}, ["7-3.1"]),
        ({"vendor_id": "0403", "serial": "A"}, ["7-3"]),
        ({"serial": "a"}, []),
        ({"serial": "HUSKY1"}, ["3-1.3"]),
        ({"manufacturer": "NewAE Technology Inc."}, ["3-1.3"]),
        ({"product": " ChipWhisperer Husky "}, ["3-1.3"]),
        ({"product": "ChipWhisperer"}, []),
        ({"vendor_id": "2b3e", "serial": "B"}, []),
    ],
)
def test_find_all_criteria(
    populated: _FakeSysfs, criteria: dict[str, str], expected: list[str]
) -> None:
    """Verify AND-combined, exact, whitespace-stripped, hex-normalized matching.

    Args:
        populated: Fake sysfs tree with devices.
        criteria: Keyword criteria for :meth:`USBPort.find_all`.
        expected: Expected matching port names.
    """
    assert _names(USBPort.find_all(**criteria, sys_root=populated.root)) == expected


def test_find_all_matches_uppercase_sysfs_ids(sysfs: _FakeSysfs) -> None:
    """Verify hex IDs match even if sysfs reports them in uppercase.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1", attrs={"idVendor": "04B4"})
    assert _names(USBPort.find_all(vendor_id="04b4", sys_root=sysfs.root)) == ["3-1"]


@pytest.mark.parametrize(
    "criteria", [{"serial": ""}, {"serial": "  "}, {"vendor_id": "0x"}]
)
def test_find_all_rejects_empty_criteria(
    populated: _FakeSysfs, criteria: dict[str, str]
) -> None:
    """Verify empty criteria raise instead of silently matching nothing.

    Args:
        populated: Fake sysfs tree with devices.
        criteria: Criterion with an empty value.
    """
    with pytest.raises(ValueError, match="must not be empty"):
        USBPort.find_all(**criteria, sys_root=populated.root)


def test_find_all_missing_sysfs(tmp_path: Path) -> None:
    """Verify a missing USB sysfs directory raises ``FileNotFoundError``.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    with pytest.raises(FileNotFoundError, match="USB sysfs directory"):
        USBPort.find_all(sys_root=tmp_path)


def test_find_exactly_one(populated: _FakeSysfs) -> None:
    """Verify ``find`` returns the single match.

    Args:
        populated: Fake sysfs tree with devices.
    """
    port = USBPort.find(serial="HUSKY1", sys_root=populated.root)
    assert port == USBPort("3-1.3")
    assert port.sys_root == populated.root


def test_find_errors(populated: _FakeSysfs) -> None:
    """Verify ``find`` errors for no criteria, no match, and several matches.

    Args:
        populated: Fake sysfs tree with devices.
    """
    with pytest.raises(ValueError, match="at least one criterion"):
        USBPort.find(sys_root=populated.root)
    with pytest.raises(ValueError, match="must not be empty"):
        USBPort.find(serial=" ", sys_root=populated.root)
    with pytest.raises(USBDeviceNotFoundError, match="serial='nope'"):
        USBPort.find(serial="nope", sys_root=populated.root)
    with pytest.raises(USBDeviceAmbiguousError, match="2 USB devices.*7-3, 7-3.1"):
        USBPort.find(vendor_id="0403", sys_root=populated.root)
    with pytest.raises(FileNotFoundError):
        USBPort.find(serial="A", sys_root=populated.root / "missing")


# ---------------------------------------------------------------------------- #
#                                from_devnode()                                #
# ---------------------------------------------------------------------------- #


def test_from_devnode_cdc_acm_tty(sysfs: _FakeSysfs) -> None:
    """Verify a cdc_acm TTY maps to its device, not the hub above it.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.add_device("3-1")
    device_dir = sysfs.add_device("3-1.3", interfaces={"1.1": ["ttyACM0"]})
    sysfs.link_null(device_dir / "3-1.3:1.1" / "tty" / "ttyACM0")

    port = USBPort.from_devnode("/dev/null", sys_root=sysfs.root)
    assert port == USBPort("3-1.3")
    assert port.sys_root == sysfs.root


def test_from_devnode_usb_serial_tty_and_path_input(sysfs: _FakeSysfs) -> None:
    """Verify the usb-serial layout and ``Path`` input.

    Args:
        sysfs: Fake sysfs tree.
    """
    device_dir = sysfs.add_device("5-2", interfaces={"1.0": ["ttyUSB0"]})
    sysfs.link_null(device_dir / "5-2:1.0" / "ttyUSB0" / "tty" / "ttyUSB0")
    assert USBPort.from_devnode(Path("/dev/null"), sys_root=sysfs.root) == USBPort(
        "5-2"
    )


def test_from_devnode_raw_usb_node(sysfs: _FakeSysfs) -> None:
    """Verify a ``/dev/bus/usb`` node pointing at the device itself.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.link_null(sysfs.add_device("3-2"))
    assert USBPort.from_devnode("/dev/null", sys_root=sysfs.root) == USBPort("3-2")


def test_from_devnode_follows_symlinks(sysfs: _FakeSysfs, tmp_path: Path) -> None:
    """Verify a symlink to the device node (like a by-id link) is followed.

    Args:
        sysfs: Fake sysfs tree.
        tmp_path: Pytest temporary directory fixture.
    """
    sysfs.link_null(sysfs.add_device("3-2"))
    link = tmp_path / "usb-Vendor_Product_SN-if00"
    link.symlink_to("/dev/null")
    assert USBPort.from_devnode(link, sys_root=sysfs.root) == USBPort("3-2")


def test_from_devnode_root_hub_rejected(sysfs: _FakeSysfs) -> None:
    """Verify a root hub node (``usbN``) does not map to a port.

    Args:
        sysfs: Fake sysfs tree.
    """
    sysfs.link_null(sysfs.add_root_hub(3))
    with pytest.raises(ValueError, match="does not belong to a USB device"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


def test_from_devnode_non_usb_device_rejected(sysfs: _FakeSysfs) -> None:
    """Verify a non-USB TTY stops at ``sys_root`` and is rejected.

    Args:
        sysfs: Fake sysfs tree.
    """
    virtual_tty = sysfs.root / "devices" / "virtual" / "tty" / "ttyS0"
    virtual_tty.mkdir(parents=True)
    sysfs.link_null(virtual_tty)
    with pytest.raises(ValueError, match="does not belong to a USB device"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


def test_from_devnode_requires_idvendor(sysfs: _FakeSysfs) -> None:
    """Verify a port-like name without ``idVendor`` (e.g. Thunderbolt) is skipped.

    Args:
        sysfs: Fake sysfs tree.
    """
    thunderbolt = sysfs.root / "devices" / "pci0000:00" / "domain0" / "0-1" / "nvm"
    thunderbolt.mkdir(parents=True)
    sysfs.link_null(thunderbolt)
    with pytest.raises(ValueError, match="does not belong to a USB device"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


def test_from_devnode_does_not_walk_above_sys_root(tmp_path: Path) -> None:
    """Verify the ancestor walk stops at ``sys_root`` even if a parent looks USB.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    lookalike = tmp_path / "9-9"
    lookalike.mkdir()
    (lookalike / "idVendor").write_text("1234\n", encoding="utf-8")
    sysfs = _FakeSysfs(lookalike / "sys")
    virtual = sysfs.root / "devices" / "virtual"
    virtual.mkdir(parents=True)
    sysfs.link_null(virtual)
    with pytest.raises(ValueError, match="does not belong to a USB device"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


def test_from_devnode_link_outside_sys_root(sysfs: _FakeSysfs, tmp_path: Path) -> None:
    """Verify a ``dev/char`` link leading outside ``sys_root`` is rejected.

    Args:
        sysfs: Fake sysfs tree.
        tmp_path: Pytest temporary directory fixture.
    """
    outside = tmp_path / "elsewhere" / "node"
    outside.mkdir(parents=True)
    sysfs.link_null(outside)
    with pytest.raises(ValueError, match="does not belong to a USB device"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


def test_from_devnode_input_errors(sysfs: _FakeSysfs, tmp_path: Path) -> None:
    """Verify missing paths, regular files, and unknown devices raise.

    Args:
        sysfs: Fake sysfs tree.
        tmp_path: Pytest temporary directory fixture.
    """
    with pytest.raises(FileNotFoundError):
        USBPort.from_devnode(tmp_path / "ttyUSB99", sys_root=sysfs.root)

    regular = tmp_path / "ttyUSB0"
    regular.touch()
    with pytest.raises(ValueError, match="not a character device"):
        USBPort.from_devnode(regular, sys_root=sysfs.root)

    with pytest.raises(ValueError, match="No sysfs entry"):
        USBPort.from_devnode("/dev/null", sys_root=sysfs.root)


# ---------------------------------------------------------------------------- #
#                              resolve_tty_path()                              #
# ---------------------------------------------------------------------------- #


@pytest.fixture
def dev_root(tmp_path: Path) -> Path:
    """Return a fake ``/dev`` with TTYs and ``serial/by-id`` links.

    Links: one Husky (two aliases of ``ttyACM0``), one two-port FTDI adapter
    (``ttyUSB0``/``ttyUSB1``), and one dangling link.

    Args:
        tmp_path: Pytest temporary directory fixture.

    Returns:
        The fake device root.
    """
    root = tmp_path / "dev"
    by_id = root / "serial" / "by-id"
    by_id.mkdir(parents=True)
    for name in ("ttyACM0", "ttyUSB0", "ttyUSB1", "null", "tty"):
        (root / name).touch()
    links = {
        "usb-NewAE_ChipWhisperer_Husky_5020322-if01": "ttyACM0",
        "usb-NewAE_ChipWhisperer_Husky_5020322-alias": "ttyACM0",
        "usb-FTDI_Dual_RS232-HS_FT1234-if00-port0": "ttyUSB0",
        "usb-FTDI_Dual_RS232-HS_FT1234-if01-port0": "ttyUSB1",
        "usb-Gone_Device_DEAD-if00": "ttyUSB7",
    }
    for link, target in links.items():
        (by_id / link).symlink_to(Path("../..") / target)
    return root


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ttyACM0", "ttyACM0"),
        ("  ttyUSB1\n", "ttyUSB1"),
        ("5020322", "ttyACM0"),
        ("Husky", "ttyACM0"),
        ("FT1234-if00", "ttyUSB0"),
        ("FT1234-if01", "ttyUSB1"),
    ],
)
def test_resolve_tty_path_names_and_ids(
    dev_root: Path, value: str, expected: str
) -> None:
    """Verify short names and serial IDs (with alias deduplication) resolve.

    Args:
        dev_root: Fake device root.
        value: Short name or serial ID.
        expected: Expected TTY name below ``dev_root``.
    """
    assert resolve_tty_path(value, dev_root=dev_root) == str(dev_root / expected)


def test_resolve_tty_path_absolute_paths(dev_root: Path) -> None:
    """Verify absolute paths and by-id links resolve to the canonical TTY.

    Args:
        dev_root: Fake device root.
    """
    tty = dev_root / "ttyUSB0"
    assert resolve_tty_path(str(tty)) == str(tty)
    link = dev_root / "serial" / "by-id" / "usb-FTDI_Dual_RS232-HS_FT1234-if00-port0"
    assert resolve_tty_path(f" {link} ") == str(tty)


def test_resolve_tty_path_ambiguous_serial_id(dev_root: Path) -> None:
    """Verify a serial ID shared by several TTYs suggests the interface suffix.

    Args:
        dev_root: Fake device root.
    """
    with pytest.raises(USBDeviceAmbiguousError, match=r"ttyUSB0.*ttyUSB1.*-if00"):
        resolve_tty_path("FT1234", dev_root=dev_root)


def test_resolve_tty_path_not_found(dev_root: Path, tmp_path: Path) -> None:
    """Verify unknown IDs, missing paths, and dangling links raise.

    Args:
        dev_root: Fake device root.
        tmp_path: Pytest temporary directory fixture.
    """
    with pytest.raises(USBDeviceNotFoundError, match="No serial device matches 'X'"):
        resolve_tty_path("X", dev_root=dev_root)
    with pytest.raises(USBDeviceNotFoundError, match="does not exist"):
        resolve_tty_path("X", dev_root=tmp_path / "no-dev")
    with pytest.raises(FileNotFoundError, match="ttyUSB99"):
        resolve_tty_path("ttyUSB99", dev_root=dev_root)
    with pytest.raises(FileNotFoundError, match="ttyUSB99"):
        resolve_tty_path(str(dev_root / "ttyUSB99"))
    with pytest.raises(FileNotFoundError):
        resolve_tty_path("DEAD", dev_root=dev_root)


@pytest.mark.parametrize("name", ["null", "tty"])
def test_resolve_tty_path_rejects_non_tty(dev_root: Path, name: str) -> None:
    """Verify existing paths that are not TTY devices are rejected.

    Args:
        dev_root: Fake device root.
        name: Non-TTY device name below ``dev_root``.
    """
    with pytest.raises(ValueError, match="not a TTY"):
        resolve_tty_path(str(dev_root / name))


@pytest.mark.parametrize("value", ["", "   ", "\n"])
def test_resolve_tty_path_rejects_empty(value: str) -> None:
    """Verify empty input raises ``ValueError``.

    Args:
        value: Empty or whitespace-only input.
    """
    with pytest.raises(ValueError, match="must not be empty"):
        resolve_tty_path(value)
