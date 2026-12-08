# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.misc.usb_utils`."""

from pathlib import Path

import pytest

from faultsmith.drivers.misc import usb_utils


@pytest.mark.parametrize(
    ("device_name", "expected"),
    [
        ("1-1", ("1", "1")),
        ("3-1.4", ("3-1", "4")),
        ("1-1.2.4", ("1-1.2", "4")),
        ("2-4.1.3.2", ("2-4.1.3", "2")),
    ],
)
def test_parse_hub_and_port_valid(device_name: str, expected: tuple[str, str]) -> None:
    """Verify ``_parse_hub_and_port`` parses root and nested hub topologies.

    Args:
        device_name: Sysfs USB device directory basename.
        expected: Expected ``(hub_path, port_num)`` tuple.
    """
    assert usb_utils._parse_hub_and_port(device_name) == expected


@pytest.mark.parametrize("bad_name", ["usb1", "invalid", ""])
def test_parse_hub_and_port_invalid(bad_name: str) -> None:
    """Verify ``_parse_hub_and_port`` rejects malformed sysfs names.

    Args:
        bad_name: Malformed device name expected to raise :class:`ValueError`.
    """
    with pytest.raises(ValueError, match="Unexpected device name format"):
        usb_utils._parse_hub_and_port(bad_name)


def test_get_devfs_path_by_busdev() -> None:
    """Verify zero-padded ``/dev/bus/usb/BBB/DDD`` formatting."""
    assert usb_utils.get_devfs_path_by_busdev(3, 12) == "/dev/bus/usb/003/012"
    assert usb_utils.get_devfs_path_by_busdev(1, 1) == "/dev/bus/usb/001/001"


def test_get_device_info_and_busdev_from_fake_sysfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify metadata and bus/dev parsing against a fake sysfs tree in ``tmp_path``.

    Args:
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    dev_dir = tmp_path / "3-1.4"
    dev_dir.mkdir()
    (dev_dir / "idVendor").write_text("10c4\n")
    (dev_dir / "idProduct").write_text("ea60\n")
    (dev_dir / "serial").write_text("0001\n")
    (dev_dir / "manufacturer").write_text("Silicon Labs\n")
    (dev_dir / "busnum").write_text("3\n")
    (dev_dir / "devnum").write_text("42\n")
    (dev_dir / "3-1.4:1.0").mkdir()

    monkeypatch.setattr(
        usb_utils,
        "get_sysfs_path_by_usb_port",
        lambda hub, port: str(dev_dir),
    )

    info = usb_utils.get_device_info_by_usb_port("3-1", "4")
    assert info.idVendor == "10c4"
    assert info.idProduct == "ea60"
    assert info.serial == "0001"
    assert info.manufacturer == "Silicon Labs"
    assert info.interfaces == ["3-1.4:1.0"]

    assert usb_utils.find_busdev_by_usb_port("3-1", "4") == (3, 42)
