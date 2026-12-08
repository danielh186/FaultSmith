# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.devices.abstract.tty_device`."""

from typing import override

import pytest

from faultsmith.devices.abstract.device_base import DeviceError
from faultsmith.devices.abstract.tty_device import TTYDevice
from faultsmith.drivers.misc import usb_utils


class DummyTTYDevice(TTYDevice):
    """Minimal concrete :class:`TTYDevice` subclass for unit testing."""

    @override
    def connect(self) -> None:
        """No-op connect implementation."""

    @override
    def disconnect(self) -> None:
        """No-op disconnect implementation."""

    @property
    @override
    def is_connected(self) -> bool:
        """Always report disconnected."""
        return False


def test_resolve_direct_dev_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify direct ``/dev/tty*`` paths are resolved via ``os.path.realpath``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr("os.path.realpath", lambda p: "/dev/ttyUSB0")
    monkeypatch.setattr("os.path.exists", lambda p: p == "/dev/ttyUSB0")

    dev = DummyTTYDevice("/dev/ttyUSB0")
    assert dev._tty == "/dev/ttyUSB0"
    assert dev._id == "/dev/ttyUSB0"


def test_resolve_short_tty_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify short ``tty*`` names are prefixed with ``/dev/``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr("os.path.exists", lambda p: p == "/dev/ttyACM0")

    dev = DummyTTYDevice("ttyACM0", id="custom-id")
    assert dev._tty == "/dev/ttyACM0"
    assert dev._id == "custom-id"


def test_resolve_by_usb_serial_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify non-path identifiers delegate to ``usb_utils.find_tty_by_id``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(usb_utils, "find_tty_by_id", lambda serial: "/dev/ttyUSB2")
    monkeypatch.setattr("os.path.exists", lambda p: p == "/dev/ttyUSB2")

    dev = DummyTTYDevice("MY_SERIAL_123")
    assert dev._tty == "/dev/ttyUSB2"


def test_missing_tty_raises_device_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify a missing TTY raises ``DeviceError`` wrapping ``FileNotFoundError``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr("os.path.exists", lambda _p: False)

    with pytest.raises(DeviceError) as exc_info:
        DummyTTYDevice("/dev/ttyUSB99")
    root: Exception = exc_info.value
    while isinstance(root, DeviceError):
        root = root.original_exception
    assert isinstance(root, FileNotFoundError)
