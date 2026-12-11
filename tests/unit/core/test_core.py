# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.core` errors and guards."""

import pytest

from faultsmith.core import (
    DeviceError,
    NotConnectedError,
    SDKError,
    error_origin,
    requires_connection,
    tag_error,
    tag_errors,
)
from faultsmith.log import get_logger


class _FakeDriver:
    """Minimal driver-like component using ``SourceLogger`` without ``Device``."""

    def __init__(self, port: str) -> None:
        """Initialize the driver with a structured logger.

        Args:
            port: Port identifier for the logger source label.
        """
        self._logger = get_logger(self, instance_id=port)
        self._connected = False
        self._value = 0

    @property
    def is_connected(self) -> bool:
        """Whether the driver is connected."""
        return self._connected

    @requires_connection
    def read(self) -> bytes:
        """Return sample bytes when connected.

        Returns:
            Fixed payload bytes.
        """
        return b"ok"

    @requires_connection
    def fail_timeout(self) -> None:
        """Raise a :class:`TimeoutError` to test error attribution."""
        raise TimeoutError("no reply")

    @property
    @requires_connection
    def value(self) -> int:
        """Guarded property for testing getter and setter attribution."""
        return self._value

    @value.setter
    @requires_connection
    def value(self, new_value: int) -> None:
        if new_value < 0:
            raise ValueError("negative value")
        self._value = new_value


class _PlainComponent:
    """Minimal component without ``_logger`` to verify class-name fallback."""

    is_connected: bool = False

    @requires_connection
    def ping(self) -> str:
        """Return ``"pong"`` when connected.

        Returns:
            The string ``"pong"``.
        """
        return "pong"

    @requires_connection
    def boom(self) -> None:
        """Raise a :class:`RuntimeError` when connected."""
        raise RuntimeError("plain failure")


def test_not_connected_error_on_driver_and_plain_component() -> None:
    """Verify ``NotConnectedError`` formatting, hierarchy, and origin lookup."""
    drv = _FakeDriver("/dev/ttyUSB0")
    with pytest.raises(NotConnectedError) as exc_info:
        drv.read()

    err = exc_info.value
    assert isinstance(err, RuntimeError)
    assert not isinstance(err, OSError)
    assert err.component is drv
    assert err.message == "not connected; call connect() first"
    assert error_origin(err) is drv
    assert str(err) == (
        "[_FakeDriver(/dev/ttyUSB0)] not connected; call connect() first"
    )
    assert not getattr(err, "__notes__", [])

    plain = _PlainComponent()
    with pytest.raises(NotConnectedError) as plain_exc:
        plain.ping()
    assert plain_exc.value.component is plain
    assert error_origin(plain_exc.value) is plain
    assert str(plain_exc.value) == (
        "[_PlainComponent] not connected; call connect() first"
    )

    custom = NotConnectedError(drv, "port closed unexpectedly")
    assert custom.message == "port closed unexpectedly"
    assert str(custom) == "[_FakeDriver(/dev/ttyUSB0)] port closed unexpectedly"


def test_requires_connection_allows_calls_and_tags_errors() -> None:
    """Verify connected calls succeed and escaping errors keep type + origin."""
    drv = _FakeDriver("ch0")
    drv._connected = True

    assert drv.read() == b"ok"
    drv.value = 42
    assert drv.value == 42

    with pytest.raises(TimeoutError, match="no reply") as exc_info:
        drv.fail_timeout()
    err = exc_info.value
    assert error_origin(err) is drv
    assert getattr(err, "__notes__", []) == ["Source: _FakeDriver(ch0) (_FakeDriver)"]

    with pytest.raises(ValueError, match="negative value") as val_exc:
        drv.value = -1
    assert error_origin(val_exc.value) is drv
    assert getattr(val_exc.value, "__notes__", []) == [
        "Source: _FakeDriver(ch0) (_FakeDriver)"
    ]

    plain = _PlainComponent()
    plain.is_connected = True
    assert plain.ping() == "pong"
    with pytest.raises(RuntimeError, match="plain failure") as plain_exc:
        plain.boom()
    assert error_origin(plain_exc.value) is plain
    assert getattr(plain_exc.value, "__notes__", []) == [
        "Source: _PlainComponent (_PlainComponent)"
    ]


def test_nested_requires_connection_preserves_innermost_origin() -> None:
    """Verify nested guarded calls keep the innermost originating component."""

    class _Outer:
        """Outer component owning an inner driver."""

        def __init__(self) -> None:
            self._logger = get_logger(self, instance_id="rig-1")
            self.driver = _FakeDriver("tty0")
            self.is_connected = True

        @requires_connection
        def run(self) -> None:
            """Delegate to the inner driver."""
            self.driver.fail_timeout()

    outer = _Outer()
    outer.driver._connected = True

    with pytest.raises(TimeoutError) as exc_info:
        outer.run()

    err = exc_info.value
    assert error_origin(err) is outer.driver
    assert getattr(err, "__notes__", []) == [
        "Source: _Outer(rig-1) > _FakeDriver(tty0) (_FakeDriver)"
    ]


def test_error_origin_and_tag_error_idempotency() -> None:
    """Verify untagged errors return ``None`` and ``tag_error`` does not duplicate."""
    raw = KeyError("missing")
    assert error_origin(raw) is None

    first = _PlainComponent()
    second = _PlainComponent()
    tag_error(raw, first)
    tag_error(raw, second)
    assert error_origin(raw) is first
    assert len(getattr(raw, "__notes__", [])) == 1


def test_tag_errors_decorator_on_disconnected_lifecycle_method() -> None:
    """Verify ``@tag_errors`` tags exceptions without requiring a connection."""

    class _Connectable:
        """Minimal component with a failing ``connect()`` method."""

        def __init__(self) -> None:
            self._logger = get_logger(self, instance_id="port0")

        @tag_errors
        def connect(self) -> None:
            """Simulate a connection failure."""
            raise OSError("port busy")

    comp = _Connectable()
    with pytest.raises(OSError, match="port busy") as exc_info:
        comp.connect()
    assert error_origin(exc_info.value) is comp
    assert getattr(exc_info.value, "__notes__", []) == [
        "Source: _Connectable(port0) (_Connectable)"
    ]


def test_sdk_error_subclasses_device_error() -> None:
    """Verify ``SDKError`` subclasses ``DeviceError`` and preserves cause chaining."""
    from faultsmith.devices.abstract import Device

    class _DummyDevice(Device):
        def connect(self) -> None:
            pass

        def disconnect(self) -> None:
            pass

        @property
        def is_connected(self) -> bool:
            return False

    assert issubclass(SDKError, DeviceError)
    dev = _DummyDevice(id="dev0")
    cause = RuntimeError("vendor timeout")
    err = SDKError(dev, "SDK call failed")
    err.__cause__ = cause
    assert isinstance(err, DeviceError)
    assert err.device is dev
    assert err.message == "SDK call failed"
    assert str(err) == "[_DummyDevice(dev0)] SDK call failed"
    assert err.__cause__ is cause
