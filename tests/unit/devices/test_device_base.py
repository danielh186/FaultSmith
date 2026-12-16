# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.devices.abstract.device_base`."""

import logging
from typing import Any, override

import pytest

from faultsmith.core import NotConnectedError, error_origin, tag_error
from faultsmith.devices.abstract.device_base import (
    Device,
    DeviceError,
    requires_connection,
)
from faultsmith.devices.abstract.device_mixins import (
    Recoverable,
    Resettable,
    recoverable,
)
from faultsmith.log import get_logger
from faultsmith.log.testing import LogCapture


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
    """Verify ``id``, ``label``, and the logger source chain."""
    default_dev = DummyDevice()
    assert default_dev.id == ""
    assert default_dev.label == "DummyDevice"
    assert default_dev.power is None
    assert default_dev._logger.source == "DummyDevice"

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
        """Owner component creating a device, to check logger source vs. ``label``."""

        def __init__(self) -> None:
            self._logger = get_logger(self, parent=None)
            self.dev = DummyDevice(id="x")

    rig = _Rig()
    assert rig.dev.label == "DummyDevice(x)"
    assert rig.dev._logger.source == "_Rig > DummyDevice(x)"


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

    class IncompleteRecoverable(DummyDevice, Recoverable):
        """Missing _recover implementation."""

    incomplete_device_cls: Any = IncompleteDevice
    incomplete_resettable_cls: Any = IncompleteResettable
    incomplete_recoverable_cls: Any = IncompleteRecoverable

    with pytest.raises(TypeError):
        incomplete_device_cls()

    with pytest.raises(TypeError):
        incomplete_resettable_cls()

    with pytest.raises(TypeError):
        incomplete_recoverable_cls()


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


# ---------------------------------------------------------------------------- #
#                             Recovery & @recoverable                          #
# ---------------------------------------------------------------------------- #


class _RecoverableDevice(DummyDevice, Recoverable):
    """Test device with configurable failures and a recording ``_recover`` hook."""

    def __init__(self, id: str = "R1") -> None:
        super().__init__(id=id)
        self.failures: list[Exception] = []
        self.recover_failures: list[Exception] = []
        self.recover_calls: list[Exception] = []
        self.recover_attempts: list[int] = []
        self.begin_calls: list[tuple[Exception, int]] = []
        self.events: list[str] = []
        self._voltage: int = 0
        self.restore_voltage_in_recover: int | None = None

    @override
    def _begin_recovery(self, error: Exception) -> None:
        self.begin_calls.append((error, len(self.recover_calls)))

    @override
    def _recover(self, error: Exception, attempt: int) -> None:
        self.recover_calls.append(error)
        self.recover_attempts.append(attempt)
        self.events.append("recover")
        if self.recover_failures:
            raise self.recover_failures.pop(0)
        if self.restore_voltage_in_recover is not None:
            self.voltage = self.restore_voltage_in_recover

    @recoverable
    @requires_connection
    def perform(self) -> str:
        """Perform an I/O operation that pops scripted failures.

        Returns:
            ``"ok"`` once no scripted failure remains.
        """
        self.events.append("perform")
        if self.failures:
            raise self.failures.pop(0)
        return "ok"

    @recoverable
    @requires_connection
    def outer_op(self) -> str:
        """Call ``perform`` inside an outer ``@recoverable`` operation.

        Returns:
            Result of :meth:`perform`.
        """
        self.events.append("outer")
        return self.perform()

    @property
    def voltage(self) -> int:
        """Target voltage in volts."""
        return self._voltage

    @voltage.setter
    @recoverable
    @requires_connection
    def voltage(self, value: int) -> None:
        if not 0 <= value <= 500:
            raise ValueError(f"{value} V outside 0..500 V")
        self.events.append(f"set_voltage:{value}")
        if self.failures:
            raise self.failures.pop(0)
        self._voltage = value


class TestRecoverable:
    """Tests for :class:`Recoverable` and :func:`recoverable`."""

    def test_recoverable_without_mixin_raises_type_error(self) -> None:
        """Verify ``@recoverable`` requires inheriting :class:`Recoverable`."""

        class _MissingMixinDevice(DummyDevice):
            @recoverable
            @requires_connection
            def fail(self) -> None:
                raise TimeoutError("no reply")

        dev = _MissingMixinDevice(id="NM1")
        dev.connect()
        with pytest.raises(TypeError, match="inherit from Recoverable"):
            dev.fail()

    def test_non_recoverable_errors_propagate_without_recovery(self) -> None:
        """Verify ``ValueError``, bugs, and ``NotConnectedError`` skip recovery."""
        dev = _RecoverableDevice()
        with pytest.raises(NotConnectedError):
            dev.perform()
        assert dev.recover_calls == []

        dev.connect()
        with pytest.raises(ValueError, match="outside 0..500"):
            dev.voltage = 1000
        assert dev.recover_calls == []

        dev.failures = [TypeError("bad call")]
        with pytest.raises(TypeError, match="bad call"):
            dev.perform()
        assert dev.recover_calls == []

    def test_transient_error_recovers_and_logs(self) -> None:
        """Verify transient ``TimeoutError`` triggers recovery and logs WARNING/INFO."""
        dev = _RecoverableDevice()
        dev.connect()
        dev.failures = [TimeoutError("no reply")]

        with LogCapture(logger_name=dev._logger.logger.name) as logs:
            assert dev.perform() == "ok"

        assert len(dev.recover_calls) == 1
        assert dev.events == ["perform", "recover", "perform"]
        assert dev._recovery_depth == 0

        warnings = logs.find(source="_RecoverableDevice(R1)", level=logging.WARNING)
        infos = logs.find(source="_RecoverableDevice(R1)", level=logging.INFO)
        assert len(warnings) == 1
        assert "perform() failed (TimeoutError: no reply)" in warnings[0].getMessage()
        assert len(infos) == 1
        assert "succeeded after 1 recovery attempt" in infos[0].getMessage()

    def test_recovery_exhausted_preserves_type_and_adds_note(
        self, fs_logs: LogCapture
    ) -> None:
        """Verify exhausted recovery re-raises original type with a gave-up note."""
        dev = _RecoverableDevice()
        dev.max_recovery_attempts = 2
        dev.connect()
        final_err = TimeoutError("still dead")
        dev.failures = [TimeoutError("first"), TimeoutError("second"), final_err]

        with pytest.raises(TimeoutError) as exc_info:
            dev.perform()

        assert exc_info.value is final_err
        assert len(dev.recover_calls) == 2
        assert dev._recovery_depth == 0
        notes = getattr(exc_info.value, "__notes__", [])
        assert any("gave up after 2 recovery attempts in perform()" in n for n in notes)
        warnings = fs_logs.find(source="_RecoverableDevice(R1)", level=logging.WARNING)
        assert len(warnings) == 4  # 2 start warnings + 2 failed-attempt warnings

    def test_failing_recover_counts_as_attempt_and_bugs_propagate(self) -> None:
        """Verify recoverable error in ``_recover`` counts; bug propagates."""
        dev = _RecoverableDevice()
        dev.max_recovery_attempts = 2
        dev.connect()
        dev.failures = [TimeoutError("initial")]
        dev.recover_failures = [OSError("reset timeout")]

        assert dev.perform() == "ok"
        assert len(dev.recover_calls) == 2

        dev.failures = [TimeoutError("initial")]
        dev.recover_failures = [AttributeError("broken recover")]
        with pytest.raises(AttributeError, match="broken recover"):
            dev.perform()
        assert dev._recovery_depth == 0

    def test_non_recoverable_error_during_recovery_keeps_original_fault(
        self,
    ) -> None:
        """Verify a non-recoverable ``_recover`` error chains the original fault."""
        dev = _RecoverableDevice()
        dev.connect()
        original = TimeoutError("no reply")
        dev.failures = [original]
        dev.recover_failures = [LookupError("device gone after power cycle")]

        with pytest.raises(LookupError, match="device gone") as exc_info:
            dev.perform()

        assert exc_info.value.__context__ is original
        assert any(
            "recovery attempt 1/3 in perform() after TimeoutError: no reply" in note
            for note in exc_info.value.__notes__
        )

    def test_nested_recoverable_recovers_only_at_outer_level(self) -> None:
        """Verify nested ``@recoverable`` calls retry the entire outer operation."""
        dev = _RecoverableDevice()
        dev.connect()
        dev.failures = [TimeoutError("inner failure")]

        assert dev.outer_op() == "ok"
        assert len(dev.recover_calls) == 1
        assert dev.events == ["outer", "perform", "recover", "outer", "perform"]

    def test_recoverable_called_from_recover_does_not_recurse(self) -> None:
        """Verify a ``@recoverable`` setter inside ``_recover`` won't recurse."""
        dev = _RecoverableDevice()
        dev.connect()
        dev.restore_voltage_in_recover = 300
        dev.failures = [TimeoutError("initial")]

        assert dev.perform() == "ok"
        assert dev.voltage == 300
        assert len(dev.recover_calls) == 1
        assert dev.events == ["perform", "recover", "set_voltage:300", "perform"]

    def test_other_device_error_is_not_recovered(self) -> None:
        """Verify a :class:`DeviceError` from another device skips recovery."""
        other = DummyDevice(id="OTHER")
        dev = _RecoverableDevice()
        dev.connect()
        dev.failures = [DeviceError(other, "other hardware fault")]

        with pytest.raises(DeviceError, match="other hardware fault"):
            dev.perform()
        assert dev.recover_calls == []

    def test_oserror_originating_from_other_device_is_not_recovered(self) -> None:
        """Verify an ``OSError`` tagged with another :class:`Device` skips recovery."""
        other = DummyDevice(id="OTHER")
        dev = _RecoverableDevice()
        dev.connect()
        err = TimeoutError("other device timed out")
        tag_error(err, other)
        dev.failures = [err]

        with pytest.raises(TimeoutError, match="other device timed out"):
            dev.perform()
        assert dev.recover_calls == []

    def test_oserror_originating_from_driver_is_recovered(self) -> None:
        """Verify an ``OSError`` tagged with a non-:class:`Device` driver recovers."""
        driver = _ChildDriver("ch0")
        dev = _RecoverableDevice()
        dev.connect()
        err = TimeoutError("driver I/O timeout")
        tag_error(err, driver)
        dev.failures = [err]

        assert dev.perform() == "ok"
        assert len(dev.recover_calls) == 1

    def test_recoverable_property_setter_retries_with_same_value(self) -> None:
        """Verify a ``@recoverable`` property setter retries on transient failure."""
        dev = _RecoverableDevice()
        dev.connect()
        dev.failures = [DeviceError(dev, "readback mismatch")]

        dev.voltage = 250
        assert dev.voltage == 250
        assert len(dev.recover_calls) == 1
        assert dev.events == ["set_voltage:250", "recover", "set_voltage:250"]

    def test_recover_receives_attempt_number(self) -> None:
        """Verify ``_recover`` receives the attempt number, counted from 1."""
        dev = _RecoverableDevice()
        dev.max_recovery_attempts = 3
        dev.connect()
        dev.failures = [TimeoutError("first"), TimeoutError("second")]

        assert dev.perform() == "ok"
        assert dev.recover_attempts == [1, 2]

    def test_begin_recovery_runs_once_per_sequence_before_first_attempt(
        self,
    ) -> None:
        """Verify ``_begin_recovery`` runs once, before the first ``_recover``."""
        dev = _RecoverableDevice()
        dev.max_recovery_attempts = 3
        dev.connect()
        first = TimeoutError("first")
        dev.failures = [first, TimeoutError("second")]

        assert dev.perform() == "ok"

        assert len(dev.recover_calls) == 2
        assert dev.begin_calls == [(first, 0)]

    def test_begin_recovery_skipped_without_failure_or_attempts(self) -> None:
        """Verify ``_begin_recovery`` is not called when no recovery will run."""
        dev = _RecoverableDevice()
        dev.connect()
        assert dev.perform() == "ok"
        assert dev.begin_calls == []

        dev.max_recovery_attempts = 0
        dev.failures = [TimeoutError("no reply")]
        with pytest.raises(TimeoutError):
            dev.perform()
        assert dev.begin_calls == []

    def test_suspend_recovery_runs_operations_directly(self) -> None:
        """Verify ``_suspend_recovery`` surfaces errors without starting recovery."""
        dev = _RecoverableDevice()
        dev.connect()
        dev.failures = [TimeoutError("no reply")]

        with pytest.raises(TimeoutError, match="no reply"), dev._suspend_recovery():
            dev.perform()

        assert dev.recover_calls == []
        assert dev._recovery_depth == 0
