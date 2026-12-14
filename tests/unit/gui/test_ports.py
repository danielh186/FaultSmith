# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Tests for :mod:`faultsmith.gui.grblhal_stage.ports`."""

from __future__ import annotations

from pathlib import Path

from faultsmith.gui.grblhal_stage.ports import list_serial_ports


def test_by_id_links_hide_their_device_nodes(tmp_path: Path) -> None:
    """Verify a linked device is listed once, unlinked devices additionally.

    Args:
        tmp_path: Temporary directory standing in for ``/dev``.
    """
    linked = tmp_path / "ttyACM0"
    other = tmp_path / "ttyUSB0"
    linked.touch()
    other.touch()
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-stage").symlink_to(linked)

    ports = list_serial_ports(
        str(by_id), (str(tmp_path / "ttyACM*"), str(tmp_path / "ttyUSB*"))
    )

    assert ports == [str(by_id / "usb-stage"), str(other)]


def test_missing_by_id_directory(tmp_path: Path) -> None:
    """Verify discovery works without any ``by-id`` links.

    Args:
        tmp_path: Temporary directory standing in for ``/dev``.
    """
    assert list_serial_ports(str(tmp_path / "absent"), ()) == []
