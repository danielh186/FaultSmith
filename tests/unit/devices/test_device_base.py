# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.devices.abstract.device_base`."""

from typing import Any, override

import pytest

from faultsmith.devices.abstract.device_base import (
    Device,
    DeviceError,
    requires_connection,
    skip_error_handling,
)


class DummyDevice(Device):
    """Minimal concrete :class:`Device` implementation for unit testing."""

    def __init__(self, name: str | None = None, id: str | int = "") -> None:
        """Initialize the dummy device.

        Args:
            name: Optional human-readable device name.
            id: Optional device identifier.
        """
        super().__init__(name=name, id=id)
        self._connected = False
        self.fail_times = 0
        self.recovery_calls = 0

    @override
    def connect(self) -> None:
        """Mark the dummy device as connected."""
        self._connected = True

    @override
    def disconnect(self) -> None:
        """Mark the dummy device as disconnected."""
        self._connected = False

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether the dummy device is connected."""
        return self._connected

    @requires_connection
    def read_value(self) -> int:
        """Return a fixed value when connected.

        Returns:
            Constant integer value ``42``.
        """
        return 42

    def failing_operation(self) -> None:
        """Raise a :class:`ValueError` to test automatic error wrapping."""
        raise ValueError("boom")

    @skip_error_handling
    def unguarded_operation(self) -> None:
        """Raise a raw :class:`KeyError` bypassing :class:`DeviceError` wrapping."""
        raise KeyError("raw")


class RecoveringDevice(DummyDevice):
    """Dummy device with a custom ``_handle_error`` recovery routine."""

    def flaky_operation(self) -> str:
        """Fail ``fail_times`` times before succeeding.

        Returns:
            ``"recovered"`` once transient failures clear.
        """
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("transient error")
        return "recovered"

    def _handle_error(
        self,
        error: Exception,
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Attempt recovery via :meth:`_execute_recovery`.

        Args:
            error: The exception raised by the original call.
            func_name: Name of the method that failed.
            func_args: Positional arguments of the failed call.
            func_kwargs: Keyword arguments of the failed call.

        Returns:
            Result of re-invoking the failed method after recovery.
        """

        def _recover(_attempt: int) -> None:
            self.recovery_calls += 1

        return self._execute_recovery(
            recovery_func=_recover,
            func_name=func_name,
            func_args=func_args,
            func_kwargs=func_kwargs,
            max_attempts=2,
        )


def test_default_name_and_id() -> None:
    """Verify default name falls back to the class name."""
    dev = DummyDevice()
    assert dev._name == "DummyDevice"
    assert dev._id == ""

    named = DummyDevice(name="LabProbe", id="SN-123")
    assert named._name == "LabProbe"
    assert named._id == "SN-123"


def test_requires_connection_enforced() -> None:
    """Verify ``@requires_connection`` blocks calls until ``connect()`` is called."""
    dev = DummyDevice()
    assert not dev.is_connected

    with pytest.raises(DeviceError) as exc_info:
        dev.read_value()
    assert exc_info.value.device is dev
    root: Exception = exc_info.value
    while isinstance(root, DeviceError):
        root = root.original_exception
    assert isinstance(root, RuntimeError)

    dev.connect()
    assert dev.is_connected
    assert dev.read_value() == 42

    dev.disconnect()
    assert not dev.is_connected


def test_automatic_error_wrapping() -> None:
    """Verify uncaught method exceptions are wrapped in :class:`DeviceError`."""
    dev = DummyDevice()
    with pytest.raises(DeviceError) as exc_info:
        dev.failing_operation()
    assert exc_info.value.device is dev
    assert isinstance(exc_info.value.original_exception, ValueError)


def test_skip_error_handling_preserves_original_exception() -> None:
    """Verify ``@skip_error_handling`` lets native exceptions propagate."""
    dev = DummyDevice()
    with pytest.raises(KeyError, match="raw"):
        dev.unguarded_operation()


def test_custom_error_recovery_succeeds() -> None:
    """Verify ``_handle_error`` with ``_execute_recovery`` retries transparently."""
    dev = RecoveringDevice()
    dev.fail_times = 1

    assert dev.flaky_operation() == "recovered"
    assert dev.recovery_calls == 1


def test_custom_error_recovery_exhaustion_raises_without_recursion() -> None:
    """Verify failed recovery after ``max_attempts`` raises ``DeviceError`` cleanly."""
    dev = RecoveringDevice()
    dev.fail_times = 10

    with pytest.raises(DeviceError):
        dev.flaky_operation()
    assert dev.recovery_calls == 2
