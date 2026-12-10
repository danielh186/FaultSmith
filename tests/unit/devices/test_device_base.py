# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.devices.abstract.device_base`."""

from typing import Any, override

import pytest

from faultsmith.core import NotConnectedError, error_origin
from faultsmith.devices.abstract.device_base import (
    Device,
    DeviceError,
    requires_connection,
)
from faultsmith.devices.abstract.device_mixins import Resettable
from faultsmith.log import get_logger


class _ChildDriver:
    """Minimal child component used to verify logger ownership chains."""

    def __init__(self, channel: str) -> None:
        """Initialize the child driver with a logger.

        Args:
            channel: Channel label used as the logger instance ID.
        """
        self._logger = get_logger(self, instance_id=channel)


class DummyDevice(Device):
    """Minimal concrete :class:`Device` implementation for unit testing."""

    def __init__(self, id: str = "", *, label: str | None = None) -> None:
        """Initialize the dummy device.

        Args:
            id: Optional device identifier. Defaults to ``""``.
            label: Optional custom source label. Defaults to ``None``.
        """
        super().__init__(id=id, label=label)
        self._connected = False
        self._value = 10
        self.connect_calls = 0
        self.disconnect_calls = 0

    @override
    def connect(self) -> None:
        """Mark the dummy device as connected."""
        self.connect_calls += 1
        self._connected = True

    @override
    def disconnect(self) -> None:
        """Mark the dummy device as disconnected."""
        self.disconnect_calls += 1
        self._connected = False

    @property
    @override
    def is_connected(self) -> bool:
        """Whether the dummy device is connected."""
        return self._connected

    @requires_connection
    def read_value(self) -> int:
        """Return the stored integer value when connected.

        Returns:
            Current stored value.
        """
        return self._value

    @requires_connection
    def set_value(self, value: int) -> None:
        """Update the stored value or fail on invalid input or simulated fault.

        Args:
            value: Non-negative integer value (``999`` simulates a hardware error).
        """
        if value < 0:
            raise ValueError(f"negative value: {value}")
        if value == 999:
            raise DeviceError(self, "readback mismatch")
        self._value = value

    def buggy_operation(self) -> None:
        """Raise an :class:`AttributeError` to verify bugs propagate unchanged."""
        raise AttributeError("simulated bug")


def test_identity_properties_and_logger_chain() -> None:
    """Verify ``id``, ``label``, ``source`` and the log source chain."""
    default_dev = DummyDevice()
    assert default_dev.id == ""
    assert default_dev.label == "DummyDevice"
    assert default_dev.source == "DummyDevice"

    id_only = DummyDevice(id="/dev/ttyUSB0")
    assert id_only.id == "/dev/ttyUSB0"
    assert id_only.label == "DummyDevice(/dev/ttyUSB0)"

    labelled = DummyDevice(id="SN-123", label="LabProbe(left)")
    assert labelled.id == "SN-123"
    assert labelled.label == "LabProbe(left)"
    assert labelled._logger.source == "LabProbe(left)"

    class CompositeDevice(DummyDevice):
        """Device owning a child driver to verify parent-child log chaining."""

        def __init__(self) -> None:
            super().__init__(id="0")
            self.driver = _ChildDriver("ch0")

    comp = CompositeDevice()
    assert comp.driver._logger.source == "CompositeDevice(0) > _ChildDriver(ch0)"

    class _Rig:
        """Owner component creating a device, to check ``source`` vs. ``label``."""

        def __init__(self) -> None:
            self._logger = get_logger(self, parent=None)
            self.dev = DummyDevice(id="x")

    rig = _Rig()
    assert rig.dev.label == "DummyDevice(x)"
    assert rig.dev.source == "_Rig > DummyDevice(x)"


def test_context_manager_lifecycle() -> None:
    """Verify ``with device:`` connects on enter and disconnects on exit."""
    dev = DummyDevice()
    assert not dev.is_connected

    with dev as active:
        assert active is dev
        assert dev.is_connected
        assert dev.connect_calls == 1
        assert dev.read_value() == 10

    assert not dev.is_connected
    assert dev.disconnect_calls == 1

    # Already connected before entering: __enter__ does not call connect() again
    dev.connect()
    assert dev.connect_calls == 2
    with dev:
        assert dev.connect_calls == 2
    assert not dev.is_connected
    assert dev.disconnect_calls == 2

    # Exception inside block still disconnects and propagates
    with pytest.raises(RuntimeError, match="inner error"):
        with dev:
            assert dev.is_connected
            raise RuntimeError("inner error")
    assert not dev.is_connected


def test_requires_connection_raises_not_connected_error() -> None:
    """Verify ``@requires_connection`` raises :class:`NotConnectedError`."""
    dev = DummyDevice(id="P1")
    assert not dev.is_connected

    with pytest.raises(NotConnectedError) as exc_info:
        dev.read_value()

    err = exc_info.value
    assert isinstance(err, RuntimeError)
    assert not isinstance(err, OSError)
    assert err.component is dev
    assert error_origin(err) is dev
    assert str(err) == "[DummyDevice(P1)] not connected; call connect() first"

    dev.connect()
    assert dev.read_value() == 10


def test_device_error_explicit_and_attributed() -> None:
    """Verify :class:`DeviceError` carries device, raw message, and source prefix."""
    dev = DummyDevice(id="ID-7")
    dev.connect()

    with pytest.raises(DeviceError) as exc_info:
        dev.set_value(999)

    err = exc_info.value
    assert err.device is dev
    assert err.message == "readback mismatch"
    assert error_origin(err) is dev
    assert str(err) == "[DummyDevice(ID-7)] readback mismatch"
    # DeviceError already carries its source; requires_connection adds no duplicate note
    assert not getattr(err, "__notes__", [])


def test_device_error_before_super_init_falls_back_to_class_name() -> None:
    """Verify :class:`DeviceError` works even if raised before ``super().__init__``."""

    class HalfBuiltDevice(DummyDevice):
        """Device raising :class:`DeviceError` before ``Device.__init__`` runs."""

        def __init__(self) -> None:
            raise DeviceError(self, "hardware init failed")

    with pytest.raises(DeviceError) as exc_info:
        HalfBuiltDevice()

    err = exc_info.value
    assert isinstance(err.device, HalfBuiltDevice)
    assert err.message == "hardware init failed"
    assert str(err) == "[HalfBuiltDevice] hardware init failed"


def test_bugs_and_invalid_arguments_propagate_unchanged() -> None:
    """Verify bugs and invalid arguments keep their original exception types."""
    dev = DummyDevice(id="D1")
    dev.connect()

    with pytest.raises(AttributeError, match="simulated bug"):
        dev.buggy_operation()

    with pytest.raises(ValueError, match="negative value: -5") as exc_info:
        dev.set_value(-5)
    assert error_origin(exc_info.value) is dev
    assert getattr(exc_info.value, "__notes__", []) == [
        "Source: DummyDevice(D1) (DummyDevice)"
    ]


def test_abstract_contracts_enforced() -> None:
    """Verify :class:`Device` and :class:`Resettable` reject incomplete subclasses."""

    class IncompleteDevice(Device):
        """Missing connect, disconnect, and is_connected."""

    class IncompleteResettable(DummyDevice, Resettable):
        """Missing reset implementation."""

    incomplete_device_cls: Any = IncompleteDevice
    incomplete_resettable_cls: Any = IncompleteResettable

    with pytest.raises(TypeError):
        incomplete_device_cls()

    with pytest.raises(TypeError):
        incomplete_resettable_cls()


def test_mutable_id_and_label_update_logger_in_place() -> None:
    """Verify runtime ``id`` and ``label`` updates sync the logger link in place."""

    class CompositeDevice(DummyDevice):
        """Device owning a child driver to verify in-place chain propagation."""

        def __init__(self, id: str = "") -> None:
            super().__init__(id=id)
            self.driver = _ChildDriver("ch0")

    dev = CompositeDevice(id="/dev/ttyUSB0")
    original_link = dev._logger.owner_link
    assert (
        dev.driver._logger.source == "CompositeDevice(/dev/ttyUSB0) > _ChildDriver(ch0)"
    )

    dev.id = "/dev/ttyUSB1"
    assert dev.id == "/dev/ttyUSB1"
    assert dev.label == "CompositeDevice(/dev/ttyUSB1)"
    assert (
        dev.driver._logger.source == "CompositeDevice(/dev/ttyUSB1) > _ChildDriver(ch0)"
    )

    # A custom label replaces the whole label and propagates to children.
    dev.label = "  BenchRig(left)  "
    assert dev.label == "BenchRig(left)"
    assert dev.driver._logger.source == "BenchRig(left) > _ChildDriver(ch0)"

    # Errors name the device like its log records do.
    err = DeviceError(dev, "readback mismatch")
    assert str(err) == "[BenchRig(left)] readback mismatch"

    # Changing the id keeps a custom label.
    dev.id = "SN-1"
    assert dev.id == "SN-1"
    assert dev.label == "BenchRig(left)"

    # ``None`` or a blank label restores ``ClassName(<id>)``.
    dev.label = "   "
    assert dev.label == "CompositeDevice(SN-1)"
    dev.label = "Tmp"
    dev.label = None
    assert dev.label == "CompositeDevice(SN-1)"

    # Ids are stripped, and a blank id clears it.
    dev.id = "  SN-2  "
    assert dev.id == "SN-2"
    dev.id = "   "
    assert dev.id == ""
    assert dev.label == "CompositeDevice"
    assert dev._logger.owner_link is original_link


def test_mutable_id_and_label_update_is_atomic(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify a failing logger update leaves ``id`` and ``label`` unchanged.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    dev = DummyDevice(id="ID-1")

    def _fail(**_kwargs: Any) -> None:
        raise RuntimeError("label update failed")

    monkeypatch.setattr(dev._logger, "set_label", _fail)
    with pytest.raises(RuntimeError, match="label update failed"):
        dev.label = "Other"
    with pytest.raises(RuntimeError, match="label update failed"):
        dev.id = "ID-2"
    assert dev.id == "ID-1"
    assert dev._custom_label is None
    assert dev.label == "DummyDevice(ID-1)"


def test_chain_separator_allowed_in_id_but_not_in_label() -> None:
    """Verify ``" > "`` is accepted in ``id`` but rejected in a custom label."""
    dev = DummyDevice(id="A > B")
    assert dev.label == "DummyDevice(A > B)"
    with pytest.raises(ValueError, match="label"):
        dev.label = "X > Y"
    assert dev.label == "DummyDevice(A > B)"
    assert dev._custom_label is None
