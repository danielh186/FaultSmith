# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fixtures and configuration loader for Hardware-in-the-Loop (HIL) tests."""

import os
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from faultsmith.devices.abstract.device_base import DeviceError
from faultsmith.devices.chipshouter import ChipShouter
from faultsmith.devices.langer_bps_202 import LangerBPS202
from faultsmith.devices.langer_bps_204 import LangerBPS204
from faultsmith.drivers.misc import usb_utils

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HIL_CONFIG_PATH = _REPO_ROOT / ".hil.toml"


@dataclass(frozen=True)
class USBHILConfig:
    """Configuration for the physical USB test device in ``usb_utils`` HIL tests."""

    #: USB serial identifier string.
    serial_id: str
    #: Expected USB vendor ID (4-char hex, optional).
    vid: str = ""
    #: Expected USB product ID (4-char hex, optional).
    pid: str = ""
    #: Expected upstream USB hub path (optional).
    expected_hub: str = ""
    #: Expected physical port number on the hub (optional).
    expected_port: str = ""
    #: Expected ``/dev/tty*`` path (optional).
    tty: str = ""


def _load_hil_toml() -> dict[str, Any]:
    """Load optional local ``.hil.toml`` file from the repository root.

    Returns:
        Parsed TOML dictionary, or an empty dictionary if no file exists.
    """
    if not _HIL_CONFIG_PATH.is_file():
        return {}
    with _HIL_CONFIG_PATH.open("rb") as handle:
        return tomllib.load(handle)


@pytest.fixture(scope="session")
def hil_config() -> dict[str, Any]:
    """Return the parsed local ``.hil.toml`` configuration (if present).

    Returns:
        Dictionary loaded from ``.hil.toml`` or an empty dict.
    """
    return _load_hil_toml()


@pytest.fixture(scope="module")
def chipshouter(hil_config: dict[str, Any]) -> Iterator[ChipShouter]:
    """Provide a connected ChipSHOUTER device, skipping if unavailable.

    Always disarms and disconnects the device during teardown.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Yields:
        ChipShouter: Connected ChipShouter instance.
    """
    cs_cfg = hil_config.get("chipshouter", {})
    tty_or_id = os.environ.get(
        "FAULTSMITH_HIL_CHIPSHOUTER_TTY",
        cs_cfg.get("tty_or_id", "NewAE_ChipSHOUTER_Serial"),
    )
    # Fast pre-check so missing hardware skips without recovery retries
    if tty_or_id.startswith("/dev/"):
        if not os.path.exists(tty_or_id):
            pytest.skip(f"ChipShouter TTY not present: {tty_or_id}")
    elif tty_or_id.startswith("tty"):
        if not os.path.exists(f"/dev/{tty_or_id}"):
            pytest.skip(f"ChipShouter TTY not present: /dev/{tty_or_id}")
    else:
        try:
            usb_utils.find_tty_by_id(tty_or_id)
        except FileNotFoundError as exc:
            pytest.skip(f"ChipShouter not connected ({tty_or_id}): {exc}")

    try:
        device = ChipShouter(tty_or_id=tty_or_id)
        device.connect()
    except (DeviceError, FileNotFoundError, OSError, RuntimeError) as exc:
        pytest.skip(f"ChipShouter not connected ({tty_or_id}): {exc}")

    try:
        yield device
    finally:
        try:
            device.disarm()
        finally:
            device.disconnect()


@pytest.fixture(scope="module")
def langer_bps202() -> Iterator[LangerBPS202]:
    """Provide a connected Langer BPS 202 device, skipping if unavailable.

    Always disarms and disconnects the device during teardown.

    Yields:
        LangerBPS202: Connected LangerBPS202 instance.
    """
    try:
        device = LangerBPS202()
        device.connect()
    except (DeviceError, FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        pytest.skip(f"Langer BPS 202 not connected: {exc}")

    try:
        yield device
    finally:
        try:
            device.disarm()
        finally:
            if device.is_connected:
                device.disconnect()


@pytest.fixture(scope="module")
def langer_bps204(hil_config: dict[str, Any]) -> Iterator[LangerBPS204]:
    """Provide a connected Langer BPS 204 device, skipping if unavailable.

    Always disarms and disconnects the device during teardown.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Yields:
        LangerBPS204: Connected LangerBPS204 instance.
    """
    bps_cfg = hil_config.get("langer_bps204", {})
    raw_serial = os.environ.get("FAULTSMITH_HIL_BPS204_SERIAL")
    serial: int | None = (
        int(raw_serial) if raw_serial is not None else bps_cfg.get("serial")
    )
    try:
        device = LangerBPS204()
        device.connect(serial=serial)
    except (DeviceError, FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        pytest.skip(f"Langer BPS 204 not connected: {exc}")

    try:
        yield device
    finally:
        try:
            device.disarm()
        finally:
            if device.is_connected:
                device.disconnect()


@pytest.fixture(scope="session")
def usb_hil_config(hil_config: dict[str, Any]) -> USBHILConfig:
    """Resolve USB HIL test parameters from environment variables or ``.hil.toml``.

    Skips the test when ``FAULTSMITH_HIL_USB_SERIAL`` / ``[usb].serial_id`` is
    not configured.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`USBHILConfig`.
    """
    usb_cfg = hil_config.get("usb", {})
    serial_id = os.environ.get(
        "FAULTSMITH_HIL_USB_SERIAL", usb_cfg.get("serial_id", "")
    )
    if not serial_id:
        pytest.skip(
            "USB HIL device not configured. Set FAULTSMITH_HIL_USB_SERIAL or "
            "[usb].serial_id in .hil.toml."
        )

    return USBHILConfig(
        serial_id=serial_id,
        vid=os.environ.get("FAULTSMITH_HIL_USB_VID", usb_cfg.get("vid", "")),
        pid=os.environ.get("FAULTSMITH_HIL_USB_PID", usb_cfg.get("pid", "")),
        expected_hub=os.environ.get(
            "FAULTSMITH_HIL_USB_HUB", usb_cfg.get("expected_hub", "")
        ),
        expected_port=os.environ.get(
            "FAULTSMITH_HIL_USB_PORT", usb_cfg.get("expected_port", "")
        ),
        tty=os.environ.get("FAULTSMITH_HIL_USB_TTY", usb_cfg.get("tty", "")),
    )
