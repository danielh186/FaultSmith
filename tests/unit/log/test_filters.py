# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.filters`."""

from __future__ import annotations

import gc
import io
import logging
from collections.abc import Callable
from typing import Any

import pytest

from faultsmith.log import (
    InstanceFilter,
    LevelFilter,
    MessageFilter,
    RecordFilter,
    SourceFilter,
    SourceLink,
    SourceLogger,
    fmt,
    get_logger,
    record_link_chain,
    record_owner_link,
    record_source,
)


def _record(
    msg: object,
    *,
    level: int = logging.INFO,
    source: str | None = "Rig(a)",
) -> logging.LogRecord:
    """Construct a ``LogRecord`` with an optional ``logger_source`` attribute.

    Args:
        msg: Message string or :class:`~faultsmith.log.fmt.Message`.
        level: Numeric severity level. Defaults to ``logging.INFO``.
        source: Source label, or ``None`` for a plain-logger record without
            ``logger_source``. Defaults to ``"Rig(a)"``.

    Returns:
        Constructed ``logging.LogRecord``.
    """
    rec = logging.LogRecord(
        name="faultsmith.test",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )
    if source is not None:
        rec.logger_source = source
    return rec


def test_message_filter_include_exclude_and_plain_strings() -> None:
    """Verify ``MessageFilter`` allow/deny semantics and plain-string fallback."""
    exclude_wire = MessageFilter(exclude={fmt.Tx, fmt.Rx})
    assert exclude_wire.filter(_record(fmt.Tx(b"a"))) is False
    assert exclude_wire.filter(_record(fmt.Rx(b"b"))) is False
    assert exclude_wire.filter(_record(fmt.State("a", "b"))) is True
    assert exclude_wire.filter(_record("plain string")) is True

    only_safety = MessageFilter(include=[fmt.Safety])
    assert only_safety.filter(_record(fmt.Safety("HV"))) is True
    assert only_safety.filter(_record("plain")) is False

    only_text = MessageFilter(include=[fmt.Text])
    assert only_text.filter(_record("plain")) is True
    assert only_text.filter(_record(fmt.Text("wrapped"))) is True
    assert only_text.filter(_record(fmt.Tx(b"a"))) is False

    both = MessageFilter(include=[fmt.Tx, fmt.State], exclude=[fmt.Tx])
    assert both.filter(_record(fmt.Tx(b"a"))) is False
    assert both.filter(_record(fmt.State("a", "b"))) is True


def test_message_filter_matches_subclasses() -> None:
    """Verify ``MessageFilter`` uses ``isinstance`` semantics for subclasses."""

    class _ArmCommand(fmt.Tx):
        """Custom subclass of ``fmt.Tx``."""

    flt = MessageFilter(exclude={fmt.Tx})
    assert flt.filter(_record(_ArmCommand(b"arm"))) is False


def test_record_source_fallback() -> None:
    """Verify ``record_source`` falls back to the logger name."""
    assert record_source(_record("plain", source=None)) == "faultsmith.test"
    assert record_source(_record(fmt.Tx(b"a"), source="Rig(b)")) == "Rig(b)"


def test_record_link_chain_and_source_precedence() -> None:
    """Verify ``record_source`` prefers the chain, then ``logger_source``, then name."""
    outer = SourceLink("Rig(a)")
    inner = SourceLink("Tty(b)", parent=outer)
    chain = (outer, inner)
    both = _record("msg", source="Hand(set)")
    both.logger_owner_link = inner

    assert record_link_chain(both) == chain
    assert record_owner_link(both) is inner
    assert record_owner_link(_record("msg", source=None)) is None
    assert record_source(both) == "Rig(a) > Tty(b)"

    assert record_link_chain(_record("msg", source="Hand(set)")) == ()
    assert record_source(_record("msg", source="Hand(set)")) == "Hand(set)"
    assert record_link_chain(_record("msg", source=None)) == ()
    assert record_source(_record("msg", source=None)) == "faultsmith.test"


def test_source_filter_glob_patterns() -> None:
    """Verify ``SourceFilter`` matches whole labels with fnmatch glob patterns."""
    left = "Campaign(sweep-1) > ChipSHOUTER(left)"
    left_tty = f"{left} > TtyDriver(/dev/ttyUSB0)"
    right_tty = "Campaign(sweep-1) > ChipSHOUTER(right) > TtyDriver(/dev/ttyUSB1)"

    def passes(flt: SourceFilter, source: str) -> bool:
        return flt.filter(_record("msg", source=source))

    only_left = SourceFilter(include=["*ChipSHOUTER(left)"])
    assert passes(only_left, left) is True
    assert passes(only_left, left_tty) is False

    left_and_children = SourceFilter(include=["*ChipSHOUTER(left)*"])
    assert passes(left_and_children, left) is True
    assert passes(left_and_children, left_tty) is True
    assert passes(left_and_children, right_tty) is False

    any_tty = SourceFilter(include=["*TtyDriver(*"])
    assert passes(any_tty, left_tty) is True
    assert passes(any_tty, right_tty) is True
    assert passes(any_tty, left) is False

    no_tty = SourceFilter(exclude=["*TtyDriver(*"])
    assert passes(no_tty, left) is True
    assert passes(no_tty, left_tty) is False

    left_without_tty = SourceFilter(
        include=["*ChipSHOUTER(left)*"], exclude=["*TtyDriver(*"]
    )
    assert passes(left_without_tty, left) is True
    assert passes(left_without_tty, left_tty) is False


def test_source_filter_matches_logger_name_for_plain_loggers() -> None:
    """Verify records without ``logger_source`` are matched by logger name."""
    record = _record("plain", source=None)
    assert SourceFilter(include=["faultsmith.*"]).filter(record) is True
    assert SourceFilter(include=["serial*"]).filter(record) is False


class _Component:
    """Weakly referenceable stand-in for a device or driver."""


def _chain(*components: _Component) -> SourceLink:
    """Build a link chain from outermost owner to the logging component.

    Args:
        *components: Components, outermost owner first.

    Returns:
        The link of the last component, whose parents lead to the first.
    """
    link: SourceLink | None = None
    for index, component in enumerate(components):
        link = SourceLink(f"C({index})", component, link)
    assert link is not None
    return link


def _linked_record(
    link: SourceLink | None, *, level: int = logging.INFO
) -> logging.LogRecord:
    """Construct a record as a ``SourceLogger`` would log it.

    Args:
        link: Owner link of the logging component, or ``None`` for a record from
            a plain logger.
        level: Numeric severity level. Defaults to ``logging.INFO``.

    Returns:
        Constructed ``logging.LogRecord``.
    """
    record = _record("msg", level=level, source=None)
    if link is not None:
        record.logger_owner_link = link
    return record


def _level_record(level: int) -> logging.LogRecord:
    """Construct a plain-string record at ``level``.

    Args:
        level: Numeric severity level.

    Returns:
        Constructed ``logging.LogRecord``.
    """
    return _record("msg", level=level)


def test_level_filter_range_and_exact_set() -> None:
    """Verify ``LevelFilter`` bounds are inclusive and ``levels`` is exact."""
    at_least_info = LevelFilter(min_level=logging.INFO)
    assert at_least_info.filter(_level_record(logging.DEBUG)) is False
    assert at_least_info.filter(_level_record(logging.INFO)) is True
    assert at_least_info.filter(_level_record(logging.ERROR)) is True

    up_to_info = LevelFilter(max_level=logging.INFO)
    assert up_to_info.filter(_level_record(logging.DEBUG)) is True
    assert up_to_info.filter(_level_record(logging.INFO)) is True
    assert up_to_info.filter(_level_record(logging.WARNING)) is False

    info_to_warning = LevelFilter(min_level=logging.INFO, max_level=logging.WARNING)
    assert info_to_warning.filter(_level_record(logging.DEBUG)) is False
    assert info_to_warning.filter(_level_record(logging.WARNING)) is True
    assert info_to_warning.filter(_level_record(logging.ERROR)) is False

    custom = 25
    assert info_to_warning.filter(_level_record(custom)) is True

    debug_or_error = LevelFilter(levels=[logging.DEBUG, logging.ERROR])
    assert debug_or_error.levels == frozenset({logging.DEBUG, logging.ERROR})
    assert debug_or_error.filter(_level_record(logging.DEBUG)) is True
    assert debug_or_error.filter(_level_record(logging.INFO)) is False
    assert debug_or_error.filter(_level_record(logging.ERROR)) is True

    assert LevelFilter().filter(_level_record(logging.DEBUG)) is True


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"min_level": "INFO"}, TypeError),
        ({"max_level": True}, TypeError),
        ({"levels": [logging.INFO, "ERROR"]}, TypeError),
        ({"levels": [logging.INFO], "min_level": logging.DEBUG}, ValueError),
        ({"levels": [logging.INFO], "max_level": logging.ERROR}, ValueError),
        ({"levels": []}, ValueError),
        ({"min_level": logging.ERROR, "max_level": logging.INFO}, ValueError),
    ],
)
def test_level_filter_rejects_invalid_arguments(
    kwargs: dict[str, Any], error: type[Exception]
) -> None:
    """Verify ``LevelFilter`` rejects non-int levels and conflicting arguments.

    Args:
        kwargs: Keyword arguments passed to ``LevelFilter``.
        error: Expected exception type.
    """
    with pytest.raises(error):
        LevelFilter(**kwargs)


def test_instance_filter_matches_objects_and_their_children() -> None:
    """Verify ``InstanceFilter`` matches by identity, with and without children."""
    device_a, driver_a = _Component(), _Component()
    device_b, driver_b = _Component(), _Component()
    a_record = _linked_record(_chain(device_a))
    a_driver_record = _linked_record(_chain(device_a, driver_a))
    b_driver_record = _linked_record(_chain(device_b, driver_b))

    with_children = InstanceFilter(include=[device_a])
    assert with_children.children is True
    assert with_children.filter(a_record) is True
    assert with_children.filter(a_driver_record) is True
    assert with_children.filter(b_driver_record) is False

    own_only = InstanceFilter(include=[device_a], children=False)
    assert own_only.filter(a_record) is True
    assert own_only.filter(a_driver_record) is False

    driver_only = InstanceFilter(include=[driver_a], children=False)
    assert driver_only.filter(a_driver_record) is True
    assert driver_only.filter(a_record) is False

    both_devices = InstanceFilter(include=[device_a, device_b])
    assert both_devices.filter(b_driver_record) is True


def test_instance_filter_exclude_and_plain_logger_records() -> None:
    """Verify ``exclude`` after ``include`` and records without a link chain."""
    device, driver = _Component(), _Component()
    device_record = _linked_record(_chain(device))
    driver_record = _linked_record(_chain(device, driver))
    plain_record = _linked_record(None)

    no_device = InstanceFilter(exclude=[device])
    assert no_device.filter(device_record) is False
    assert no_device.filter(driver_record) is False
    assert no_device.filter(plain_record) is True

    device_without_driver = InstanceFilter(include=[device], exclude=[driver])
    assert device_without_driver.filter(device_record) is True
    assert device_without_driver.filter(driver_record) is False

    assert InstanceFilter(include=[device]).filter(plain_record) is False
    assert InstanceFilter().filter(plain_record) is True


def test_instance_filter_holds_objects_weakly() -> None:
    """Verify collected objects stop matching and are not kept alive."""
    device, other = _Component(), _Component()
    other_record = _linked_record(_chain(other))
    flt = InstanceFilter(include=[device], exclude=[device])
    assert flt.include == (device,)
    assert flt.exclude == (device,)

    del device
    gc.collect()

    assert flt.include == ()
    assert flt.exclude == ()
    # An ``include`` whose objects are all gone keeps nothing, not everything.
    assert flt.filter(other_record) is False
    assert InstanceFilter().include is None


def test_instance_filter_rejects_objects_without_weak_references() -> None:
    """Verify objects that cannot be weakly referenced raise ``TypeError``."""
    with pytest.raises(TypeError, match="weakly referenced"):
        InstanceFilter(include=[object()])
    with pytest.raises(TypeError, match="weakly referenced"):
        InstanceFilter(exclude=[42])


def test_record_filter_operators() -> None:
    """Verify ``|``, ``&`` and ``~`` with filters, stdlib filters and functions."""
    info = _level_record(logging.INFO)
    debug = _level_record(logging.DEBUG)
    at_least_info = LevelFilter(min_level=logging.INFO)
    only_debug = LevelFilter(levels=[logging.DEBUG])

    def never(_: logging.LogRecord) -> bool:
        return False

    def always(_: logging.LogRecord) -> bool:
        return True

    assert (at_least_info | only_debug).filter(debug) is True
    assert (at_least_info & only_debug).filter(debug) is False
    assert (~at_least_info).filter(debug) is True
    assert (~at_least_info).filter(info) is False
    assert (never | at_least_info).filter(info) is True
    assert (at_least_info | never).filter(debug) is False
    assert (always & at_least_info).filter(debug) is False
    assert (at_least_info & always).filter(info) is True

    stdlib_filter = logging.Filter("other")
    assert (stdlib_filter | at_least_info).filter(debug) is False
    assert (at_least_info & logging.Filter("faultsmith")).filter(info) is True

    combined = at_least_info | (only_debug | at_least_info)
    assert isinstance(combined, RecordFilter)
    # Nested combinations of the same operator are flattened.
    assert repr(combined) == (
        "LevelFilter(min_level=logging.INFO) | LevelFilter(levels={logging.DEBUG}) "
        "| LevelFilter(min_level=logging.INFO)"
    )
    assert ~~at_least_info is at_least_info


def test_record_filter_operators_short_circuit() -> None:
    """Verify operands are evaluated left to right and stop early."""
    calls: list[str] = []

    def spy(name: str, result: bool) -> Callable[[logging.LogRecord], bool]:
        def check(_: logging.LogRecord) -> bool:
            calls.append(name)
            return result

        return check

    keep_all = LevelFilter()
    (keep_all | spy("or", True)).filter(_level_record(logging.INFO))
    (~keep_all & spy("and", True)).filter(_level_record(logging.INFO))
    (spy("first", True) | keep_all).filter(_level_record(logging.INFO))
    assert calls == ["first"]


def test_record_filter_operators_reject_non_filters() -> None:
    """Verify operands that are neither filters nor callables raise ``TypeError``."""
    with pytest.raises(TypeError):
        _ = LevelFilter() | 3  # ty: ignore[unsupported-operator] - tested on purpose
    with pytest.raises(TypeError):
        _ = "x" & LevelFilter()  # ty: ignore[unsupported-operator] - tested on purpose
    with pytest.raises(TypeError):
        RecordFilter()  # ty: ignore[abstract-class-instantiation] - tested on purpose


def test_record_filter_repr() -> None:
    """Verify ``repr`` shows filters and combinations as they are written."""
    device = _Component()
    assert repr(LevelFilter(min_level=logging.INFO, max_level=25)) == (
        "LevelFilter(min_level=logging.INFO, max_level=25)"
    )
    assert repr(LevelFilter(levels={logging.ERROR, logging.DEBUG})) == (
        "LevelFilter(levels={logging.DEBUG, logging.ERROR})"
    )
    assert repr(MessageFilter(exclude=[fmt.Tx, fmt.Rx])) == (
        "MessageFilter(exclude={fmt.Tx, fmt.Rx})"
    )
    assert repr(SourceFilter(include=["*A*"])) == "SourceFilter(include=['*A*'])"
    assert repr(InstanceFilter(include=[device], children=False)) == (
        f"InstanceFilter(include=[{device!r}], children=False)"
    )

    level = LevelFilter(min_level=logging.INFO)
    message = MessageFilter(include=[fmt.Tx])
    assert repr(level | message & ~level) == (
        "LevelFilter(min_level=logging.INFO) | MessageFilter(include={fmt.Tx}) "
        "& ~LevelFilter(min_level=logging.INFO)"
    )
    assert repr(~((level | message) & level)) == (
        "~((LevelFilter(min_level=logging.INFO) | MessageFilter(include={fmt.Tx})) "
        "& LevelFilter(min_level=logging.INFO))"
    )


class _Driver:
    """Driver component logging through ``get_logger``."""

    #: Per-instance logger adapter.
    _logger: SourceLogger

    def __init__(self, port: str) -> None:
        """Initialize the driver.

        Args:
            port: Serial device path.
        """
        self._logger = get_logger(
            self, instance_id=port, logger_name=f"{_TEST_LOGGER}.driver"
        )

    def send(self) -> None:
        """Log one ``DEBUG`` record."""
        self._logger.debug("tx")


class _Shouter:
    """Device component that owns a :class:`_Driver`."""

    #: Per-instance logger adapter.
    _logger: SourceLogger

    #: Owned driver.
    driver: _Driver

    def __init__(self, port: str, *, name: str) -> None:
        """Initialize the device.

        Args:
            port: Serial device path.
            name: Name shown in the source label instead of the port.
        """
        self._logger = get_logger(
            self,
            instance_id=port,
            label=f"_Shouter({name})",
            logger_name=f"{_TEST_LOGGER}.device",
        )
        self.driver = _Driver(port)

    def pulse(self) -> None:
        """Log one ``INFO`` record and let the driver log one ``DEBUG`` record."""
        self._logger.info("pulse")
        self.driver.send()


#: Logger that the end-to-end test attaches its handlers to.
_TEST_LOGGER = "faultsmith.test_filters"


def test_combined_filter_on_several_handlers() -> None:
    """Verify one combined filter selects records on any handler it is added to."""
    shouter_a = _Shouter("/dev/ttyUSB0", name="A")
    shouter_b = _Shouter("/dev/ttyUSB1", name="B")
    debug_for_a = LevelFilter(min_level=logging.INFO) | InstanceFilter(
        include=[shouter_a]
    )

    parent = logging.getLogger(_TEST_LOGGER)
    streams = [io.StringIO(), io.StringIO()]
    handlers = [logging.StreamHandler(stream) for stream in streams]
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        handler.addFilter(debug_for_a)
        parent.addHandler(handler)
    parent.setLevel(logging.DEBUG)
    parent.propagate = False
    try:
        shouter_a.pulse()
        shouter_b.pulse()
    finally:
        for handler in handlers:
            parent.removeHandler(handler)
        parent.setLevel(logging.NOTSET)
        parent.propagate = True

    expected = "INFO pulse\nDEBUG tx\nINFO pulse\n"
    assert [stream.getvalue() for stream in streams] == [expected, expected]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"include": "Tx"},
        {"exclude": b"Tx"},
        {"include": fmt.Tx},
        {"exclude": fmt.Rx},
        {"include": ["Tx"]},
        {"include": [int]},
        {"exclude": [fmt.Tx(b"\x00")]},
    ],
)
def test_message_filter_rejects_invalid_arguments(kwargs: dict[str, Any]) -> None:
    """Verify ``MessageFilter`` rejects invalid include/exclude arguments.

    Args:
        kwargs: Keyword arguments passed to ``MessageFilter``.
    """
    with pytest.raises(TypeError):
        MessageFilter(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"include": "*left*"},
        {"exclude": b"*left*"},
        {"include": bytearray(b"*left*")},
        {"include": 123},
        {"include": [123]},
        {"exclude": ["*left*", None]},
    ],
)
def test_source_filter_rejects_invalid_arguments(kwargs: dict[str, Any]) -> None:
    """Verify ``SourceFilter`` rejects bare strings/bytes and non-str patterns.

    Args:
        kwargs: Keyword arguments passed to ``SourceFilter``.
    """
    with pytest.raises(TypeError):
        SourceFilter(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"include": "left"},
        {"exclude": b"left"},
        {"include": _Component()},
    ],
)
def test_instance_filter_rejects_bare_string_or_non_iterable(
    kwargs: dict[str, Any],
) -> None:
    """Verify ``InstanceFilter`` rejects bare strings, bytes, and single objects.

    Args:
        kwargs: Keyword arguments passed to ``InstanceFilter``.
    """
    with pytest.raises(TypeError, match="must be a collection"):
        InstanceFilter(**kwargs)


def test_filter_bare_class_hint_and_generator_type_error_passthrough() -> None:
    """Verify bare-class hints name the class and generator errors pass through."""
    bare_class_kwargs: dict[str, Any] = {"include": fmt.Tx}
    with pytest.raises(TypeError, match=r"not the class Tx; pass include=\[Tx\]"):
        MessageFilter(**bare_class_kwargs)

    def _bad_patterns() -> Any:
        """Yield a pattern after triggering an internal TypeError."""
        raise TypeError("boom inside generator")
        yield "*"

    with pytest.raises(TypeError, match="boom inside generator"):
        SourceFilter(include=_bad_patterns())
