# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Predefined stdlib filters that select records by level, message type or instance.

A filter decides, for each record, whether a handler writes it. Attach it with
``handler.addFilter(...)``. A handler can carry several filters, and a record is
written only if all of them pass (logical AND). Filters on a handler apply to
every record that reaches the handler, including records propagated from child
loggers. A filter on a *logger* only sees records logged on that logger itself.

* :class:`LevelFilter` selects by level: a range (``min_level``, ``max_level``)
  or an exact set (``levels``). Unlike a handler level, it can set an upper
  bound, e.g. ``LevelFilter(max_level=logging.INFO)``.
* :class:`MessageFilter` selects by :mod:`~faultsmith.log.fmt` message class,
  matched like ``isinstance``. Plain string messages count as
  :class:`~faultsmith.log.fmt.Text`. For example,
  ``MessageFilter(exclude={fmt.Tx, fmt.Rx})`` hides wire traffic, and
  ``MessageFilter(include={fmt.Divider})`` keeps only section dividers.
* :class:`SourceFilter` selects by source label, with :mod:`fnmatch` glob
  patterns that must match the whole label. For example,
  ``SourceFilter(include=["*ChipSHOUTER(left)*"])`` keeps that device and every
  component it owns.
* :class:`InstanceFilter` selects by the component objects themselves. For
  example, ``InstanceFilter(include=[left])`` keeps the records of the object
  ``left`` and of every component it owns, whatever their labels.

All four are :class:`RecordFilter` objects and combine with ``|`` (or), ``&``
(and) and ``~`` (not). The other operand may also be a stdlib
:class:`logging.Filter` or a plain function that takes a record and returns
``True`` to keep it. :func:`~faultsmith.log.record_source` reads a record's
source label, and ``isinstance(record.msg, fmt.Safety)`` checks its message
type.

.. code-block:: python

   # INFO and above from every component, DEBUG from ``left`` and its driver.
   handler.addFilter(
       LevelFilter(min_level=logging.INFO) | InstanceFilter(include=[left])
   )
   # Everything except wire traffic.
   handler.addFilter(~MessageFilter(include={fmt.Tx, fmt.Rx}))
"""

from __future__ import annotations

import logging
import weakref
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from fnmatch import fnmatchcase
from typing import ClassVar, override

from . import fmt
from .fmt import Message
from .logger import record_link_chain, record_owner_link, record_source

#: Anything a stdlib handler accepts as a filter: a :class:`logging.Filter` or a
#: function that takes a record and returns a true value to keep it.
type FilterLike = logging.Filter | Callable[[logging.LogRecord], object]

#: Standard level names, used to render levels in ``repr`` as ``logging.INFO``.
_STANDARD_LEVELS: dict[int, str] = {
    logging.CRITICAL: "CRITICAL",
    logging.ERROR: "ERROR",
    logging.WARNING: "WARNING",
    logging.INFO: "INFO",
    logging.DEBUG: "DEBUG",
    logging.NOTSET: "NOTSET",
}

#: Operator precedence used by ``repr`` to decide where parentheses are needed.
_ATOM_PRECEDENCE: int = 4


def _keeps(flt: FilterLike, record: logging.LogRecord) -> bool:
    """Apply ``flt`` to ``record`` the way a stdlib handler does.

    Args:
        flt: A :class:`logging.Filter` or a function taking the record.
        record: Stdlib log record.

    Returns:
        ``True`` if ``flt`` keeps ``record``. A record returned by the filter
        (allowed since Python 3.12) counts as keeping it; the returned record
        itself is not passed on.
    """
    if isinstance(flt, logging.Filter):
        return bool(flt.filter(record))
    return bool(flt(record))


def _is_filter_like(value: object) -> bool:
    """Return whether ``value`` can be used as an operand of ``|`` and ``&``.

    Args:
        value: The candidate operand.

    Returns:
        ``True`` for :class:`logging.Filter` objects and callables.
    """
    return isinstance(value, logging.Filter) or callable(value)


def _operand_repr(flt: FilterLike, precedence: int) -> str:
    """Render ``flt`` as an operand, in parentheses if it binds more loosely.

    Args:
        flt: The operand to render.
        precedence: Precedence of the surrounding operator.

    Returns:
        ``repr(flt)``, wrapped in parentheses when needed.
    """
    own = getattr(flt, "_precedence", _ATOM_PRECEDENCE)
    text = repr(flt)
    return f"({text})" if own < precedence else text


def _level_repr(level: int) -> str:
    """Render a level as ``logging.INFO`` for standard levels, else as a number.

    Args:
        level: Numeric level.

    Returns:
        The rendered level.
    """
    name = _STANDARD_LEVELS.get(level)
    return f"logging.{name}" if name is not None else str(level)


def _checked_level(value: object, what: str) -> int:
    """Validate a numeric level argument.

    Args:
        value: The value to check.
        what: Name of the argument, used in error messages.

    Returns:
        ``value`` as an ``int``.

    Raises:
        TypeError: If ``value`` is not an ``int`` (``bool`` is rejected too).
    """
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(
            f"{what} must be an int such as logging.INFO, got {type(value).__name__}"
        )
    return value


class RecordFilter(logging.Filter, ABC):
    """Base class of FaultSmith filters, combinable with ``|``, ``&`` and ``~``.

    ``a | b`` keeps a record if ``a`` or ``b`` keeps it, ``a & b`` if both keep
    it, and ``~a`` if ``a`` drops it. One operand of ``|`` and ``&`` must be a
    :class:`RecordFilter`; the other may also be a stdlib :class:`logging.Filter`
    or a plain function. Operands are evaluated left to right and evaluation
    stops as soon as the result is known, so put cheap filters first.

    Combinations are ordinary filters: attach them to any handler with
    ``handler.addFilter(...)``, and print one to see what it does.
    """

    #: Operator precedence of this filter in ``repr`` (atoms bind tightest).
    _precedence: ClassVar[int] = _ATOM_PRECEDENCE

    def __init__(self) -> None:
        """Initialize the filter."""
        super().__init__()

    @abstractmethod
    @override
    def filter(self, record: logging.LogRecord) -> bool:
        """Decide whether a handler writes ``record``.

        Args:
            record: Stdlib log record.

        Returns:
            ``True`` to keep the record, ``False`` to drop it.
        """

    def __or__(self, other: FilterLike) -> RecordFilter:
        """Combine with ``other``: keep records that either filter keeps.

        Args:
            other: A filter or function evaluated after this filter.

        Returns:
            The combined filter.
        """
        if not _is_filter_like(other):
            return NotImplemented
        return _AnyOf(self, other)

    def __ror__(self, other: FilterLike) -> RecordFilter:
        """Combine with ``other``: keep records that either filter keeps.

        Args:
            other: A filter or function evaluated before this filter.

        Returns:
            The combined filter.
        """
        if not _is_filter_like(other):
            return NotImplemented
        return _AnyOf(other, self)

    def __and__(self, other: FilterLike) -> RecordFilter:
        """Combine with ``other``: keep records that both filters keep.

        Args:
            other: A filter or function evaluated after this filter.

        Returns:
            The combined filter.
        """
        if not _is_filter_like(other):
            return NotImplemented
        return _AllOf(self, other)

    def __rand__(self, other: FilterLike) -> RecordFilter:
        """Combine with ``other``: keep records that both filters keep.

        Args:
            other: A filter or function evaluated before this filter.

        Returns:
            The combined filter.
        """
        if not _is_filter_like(other):
            return NotImplemented
        return _AllOf(other, self)

    def __invert__(self) -> RecordFilter:
        """Negate the filter: keep the records it drops.

        Returns:
            The negated filter.
        """
        return _Not(self)


class _AnyOf(RecordFilter):
    """Keep a record if at least one filter keeps it, built by ``|``."""

    _precedence: ClassVar[int] = 1

    #: The combined filters, in evaluation order.
    filters: tuple[FilterLike, ...]

    def __init__(self, *filters: FilterLike) -> None:
        """Initialize the combination, flattening nested ``|`` combinations.

        Args:
            *filters: The filters to combine, in evaluation order.
        """
        super().__init__()
        flat: list[FilterLike] = []
        for flt in filters:
            flat.extend(flt.filters if isinstance(flt, _AnyOf) else (flt,))
        self.filters = tuple(flat)

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        return any(_keeps(flt, record) for flt in self.filters)

    @override
    def __repr__(self) -> str:
        return " | ".join(_operand_repr(flt, self._precedence) for flt in self.filters)


class _AllOf(RecordFilter):
    """Keep a record if every filter keeps it, built by ``&``."""

    _precedence: ClassVar[int] = 2

    #: The combined filters, in evaluation order.
    filters: tuple[FilterLike, ...]

    def __init__(self, *filters: FilterLike) -> None:
        """Initialize the combination, flattening nested ``&`` combinations.

        Args:
            *filters: The filters to combine, in evaluation order.
        """
        super().__init__()
        flat: list[FilterLike] = []
        for flt in filters:
            flat.extend(flt.filters if isinstance(flt, _AllOf) else (flt,))
        self.filters = tuple(flat)

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        return all(_keeps(flt, record) for flt in self.filters)

    @override
    def __repr__(self) -> str:
        return " & ".join(_operand_repr(flt, self._precedence) for flt in self.filters)


class _Not(RecordFilter):
    """Keep a record if the wrapped filter drops it, built by ``~``."""

    _precedence: ClassVar[int] = 3

    #: The negated filter.
    inner: RecordFilter

    def __init__(self, inner: RecordFilter) -> None:
        """Initialize the negation.

        Args:
            inner: The filter to negate.
        """
        super().__init__()
        self.inner = inner

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        return not self.inner.filter(record)

    @override
    def __invert__(self) -> RecordFilter:
        return self.inner

    @override
    def __repr__(self) -> str:
        return f"~{_operand_repr(self.inner, self._precedence)}"


class LevelFilter(RecordFilter):
    """Filter records by their numeric level.

    Give a range with ``min_level`` and ``max_level`` (both inclusive), or an
    exact set with ``levels``. Unlike a handler level, which is only a lower
    bound, this can also drop records above a level:

    * ``LevelFilter(min_level=logging.INFO)``: ``INFO`` and above.
    * ``LevelFilter(max_level=logging.INFO)``: up to ``INFO``.
    * ``LevelFilter(min_level=logging.INFO, max_level=logging.WARNING)``: a range.
    * ``LevelFilter(levels={logging.DEBUG, logging.ERROR})``: exactly these.

    Levels are compared as numbers, so custom levels work too. Without arguments
    the filter keeps every record.
    """

    #: Lowest level to keep (inclusive), or ``None`` for no lower bound.
    min_level: int | None

    #: Highest level to keep (inclusive), or ``None`` for no upper bound.
    max_level: int | None

    #: Exact levels to keep, or ``None`` to use ``min_level`` and ``max_level``.
    levels: frozenset[int] | None

    def __init__(
        self,
        *,
        min_level: int | None = None,
        max_level: int | None = None,
        levels: Iterable[int] | None = None,
    ) -> None:
        """Initialize the level filter.

        Args:
            min_level: Lowest level to keep, inclusive, or ``None`` for no lower
                bound. Defaults to ``None``.
            max_level: Highest level to keep, inclusive, or ``None`` for no upper
                bound. Defaults to ``None``.
            levels: Exact levels to keep, or ``None`` to use ``min_level`` and
                ``max_level``. Cannot be combined with them. Defaults to ``None``.

        Raises:
            TypeError: If a level is not an ``int``.
            ValueError: If ``levels`` is combined with ``min_level`` or
                ``max_level``, if ``levels`` is empty, or if ``min_level`` is
                greater than ``max_level``.
        """
        super().__init__()
        self.min_level = (
            None if min_level is None else _checked_level(min_level, "min_level")
        )
        self.max_level = (
            None if max_level is None else _checked_level(max_level, "max_level")
        )
        self.levels = (
            None
            if levels is None
            else frozenset(_checked_level(level, "levels") for level in levels)
        )
        if self.levels is not None:
            if self.min_level is not None or self.max_level is not None:
                raise ValueError(
                    "levels cannot be combined with min_level or max_level; "
                    "combine two LevelFilters with | or & instead"
                )
            if not self.levels:
                raise ValueError("levels must not be empty")
        elif (
            self.min_level is not None
            and self.max_level is not None
            and self.min_level > self.max_level
        ):
            raise ValueError(
                f"min_level ({self.min_level}) is greater than "
                f"max_level ({self.max_level})"
            )

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        level = record.levelno
        if self.levels is not None:
            return level in self.levels
        if self.min_level is not None and level < self.min_level:
            return False
        return not (self.max_level is not None and level > self.max_level)

    @override
    def __repr__(self) -> str:
        args: list[str] = []
        if self.min_level is not None:
            args.append(f"min_level={_level_repr(self.min_level)}")
        if self.max_level is not None:
            args.append(f"max_level={_level_repr(self.max_level)}")
        if self.levels is not None:
            rendered = ", ".join(_level_repr(level) for level in sorted(self.levels))
            args.append(f"levels={{{rendered}}}")
        return f"LevelFilter({', '.join(args)})"


def _checked_iterable[T](values: Iterable[T], what: str) -> tuple[T, ...]:
    """Validate that ``values`` is a non-string iterable and materialize it.

    Args:
        values: Iterable of filter criteria.
        what: Name of the argument, used in error messages.

    Returns:
        Tuple of items from ``values``.

    Raises:
        TypeError: If ``values`` is a ``str``, ``bytes``, ``bytearray``, or not
            iterable.
    """
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Iterable):
        if isinstance(values, type):
            raise TypeError(
                f"{what} must be a collection, not the class {values.__name__}; "
                f"pass {what}=[{values.__name__}]"
            )
        raise TypeError(
            f"{what} must be a collection, not {type(values).__name__}; "
            f"pass {what}=[{values!r}]"
        )
    return tuple(values)


def _checked_message_types(
    classes: Iterable[type[Message]], what: str
) -> tuple[type[Message], ...]:
    """Validate an iterable of :class:`~faultsmith.log.fmt.Message` subclasses.

    Args:
        classes: Iterable of message classes.
        what: Name of the argument, used in error messages.

    Returns:
        Validated tuple of :class:`~faultsmith.log.fmt.Message` subclasses.

    Raises:
        TypeError: If ``classes`` is a string/bytes or non-iterable, or if any
            entry is not a :class:`~faultsmith.log.fmt.Message` subclass.
    """
    items = _checked_iterable(classes, what)
    for cls in items:
        if not (isinstance(cls, type) and issubclass(cls, Message)):
            raise TypeError(f"{what} entries must be Message subclasses, got {cls!r}")
    return items


def _checked_patterns(patterns: Iterable[str], what: str) -> tuple[str, ...]:
    """Validate an iterable of source-label glob patterns.

    Args:
        patterns: Iterable of glob pattern strings.
        what: Name of the argument, used in error messages.

    Returns:
        Validated tuple of pattern strings.

    Raises:
        TypeError: If ``patterns`` is a string/bytes or non-iterable, or if any
            entry is not a ``str``.
    """
    items = _checked_iterable(patterns, what)
    for pattern in items:
        if not isinstance(pattern, str):
            raise TypeError(f"{what} entries must be str, got {type(pattern).__name__}")
    return items


def _message_type(record: logging.LogRecord) -> type[Message]:
    """Return the :mod:`~faultsmith.log.fmt` message class of ``record``.

    Args:
        record: Stdlib log record.

    Returns:
        The class of ``record.msg`` for :class:`~faultsmith.log.fmt.Message`
        objects, otherwise :class:`~faultsmith.log.fmt.Text` (plain strings).
    """
    if isinstance(record.msg, Message):
        return type(record.msg)
    return fmt.Text


class MessageFilter(RecordFilter):
    """Filter records by their :mod:`faultsmith.log.fmt` message class.

    Classes are matched with ``isinstance`` semantics, so a subclass of
    :class:`~faultsmith.log.fmt.Tx` counts as ``fmt.Tx``. Plain string messages
    count as :class:`~faultsmith.log.fmt.Text`. For example,
    ``MessageFilter(exclude={fmt.Tx, fmt.Rx})`` hides wire traffic on one handler
    while other handlers still receive it.
    """

    #: Message classes to let through, or ``None`` to let every message through.
    include: tuple[type[Message], ...] | None

    #: Message classes to drop, or ``None`` to drop nothing.
    exclude: tuple[type[Message], ...] | None

    def __init__(
        self,
        *,
        include: Iterable[type[Message]] | None = None,
        exclude: Iterable[type[Message]] | None = None,
    ) -> None:
        """Initialize the message filter.

        Args:
            include: Message classes to let through, or ``None`` to let every
                message through. Defaults to ``None``.
            exclude: Message classes to drop, applied after ``include``. Defaults
                to ``None``.

        Raises:
            TypeError: If ``include`` or ``exclude`` is a string/bytes or
                non-iterable, or contains an entry that is not a
                :class:`~faultsmith.log.fmt.Message` subclass.
        """
        super().__init__()
        self.include = (
            _checked_message_types(include, "include") if include is not None else None
        )
        self.exclude = (
            _checked_message_types(exclude, "exclude") if exclude is not None else None
        )

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        msg_type = _message_type(record)
        if self.include is not None and not issubclass(msg_type, self.include):
            return False
        return not (self.exclude is not None and issubclass(msg_type, self.exclude))

    @override
    def __repr__(self) -> str:
        args = [
            f"{name}={{{', '.join(f'fmt.{cls.__name__}' for cls in classes)}}}"
            for name, classes in (("include", self.include), ("exclude", self.exclude))
            if classes is not None
        ]
        return f"MessageFilter({', '.join(args)})"


class SourceFilter(RecordFilter):
    """Filter records by their source label using glob patterns.

    The source label is the ownership chain set by
    :func:`~faultsmith.log.get_logger`, such as
    ``"Campaign(sweep-1) > ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)"``, or the
    logger name for records from plain loggers. Patterns use
    :func:`fnmatch.fnmatchcase` and must match the whole label:

    * ``"*ChipSHOUTER(left)"``: that instance only.
    * ``"*ChipSHOUTER(left)*"``: that instance and every component it owns.
    * ``"*TtyDriver(*"``: every ``TtyDriver`` instance.
    """

    #: Patterns of which at least one must match, or ``None`` to allow all.
    include: tuple[str, ...] | None

    #: Patterns of which none may match, or ``None`` to block nothing.
    exclude: tuple[str, ...] | None

    def __init__(
        self,
        *,
        include: Iterable[str] | None = None,
        exclude: Iterable[str] | None = None,
    ) -> None:
        """Initialize the source filter.

        Args:
            include: Glob patterns of which at least one must match the source
                label, or ``None`` to let every source through. Defaults to
                ``None``.
            exclude: Glob patterns of which none may match, applied after
                ``include``. Defaults to ``None``.

        Raises:
            TypeError: If ``include`` or ``exclude`` is a string/bytes or
                non-iterable, or contains a non-``str`` entry.
        """
        super().__init__()
        self.include = (
            _checked_patterns(include, "include") if include is not None else None
        )
        self.exclude = (
            _checked_patterns(exclude, "exclude") if exclude is not None else None
        )

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        source = record_source(record)
        if self.include is not None and not any(
            fnmatchcase(source, pattern) for pattern in self.include
        ):
            return False
        return not (
            self.exclude is not None
            and any(fnmatchcase(source, pattern) for pattern in self.exclude)
        )

    @override
    def __repr__(self) -> str:
        args = [
            f"{name}={list(patterns)!r}"
            for name, patterns in (("include", self.include), ("exclude", self.exclude))
            if patterns is not None
        ]
        return f"SourceFilter({', '.join(args)})"


def _weak_refs(
    objects: Iterable[object], what: str
) -> tuple[weakref.ReferenceType[object], ...]:
    """Create weak references to ``objects``.

    Args:
        objects: Component instances.
        what: Name of the argument, used in error messages.

    Returns:
        One weak reference per object, in the given order.

    Raises:
        TypeError: If ``objects`` is a string/bytes or non-iterable, or if an
            object cannot be weakly referenced.
    """
    refs: list[weakref.ReferenceType[object]] = []
    for obj in _checked_iterable(objects, what):
        try:
            refs.append(weakref.ref(obj))
        except TypeError as exc:
            raise TypeError(
                f"{what}: {type(obj).__name__} objects cannot be weakly referenced, "
                "so they never appear in a record's link chain"
            ) from exc
    return tuple(refs)


def _live(
    refs: tuple[weakref.ReferenceType[object], ...] | None,
) -> tuple[object, ...] | None:
    """Return the objects behind ``refs`` that still exist.

    Args:
        refs: Weak references, or ``None``.

    Returns:
        The live objects in order, or ``None`` if ``refs`` is ``None``.
    """
    if refs is None:
        return None
    return tuple(obj for obj in (ref() for ref in refs) if obj is not None)


class InstanceFilter(RecordFilter):
    """Filter records by the component objects that logged them.

    Objects are matched by identity (``is``) against the objects behind a
    record's link chain (see :func:`~faultsmith.log.record_link_chain`), so
    labels and aliases do not matter. With ``children=True`` (the default) an
    object also matches the records of every component it owns, such as a
    device's driver; with ``children=False`` only its own records.

    The filter holds the objects through weak references, so it never keeps a
    device alive. An object that has been garbage-collected no longer matches:
    if every ``include`` object is gone, the filter keeps nothing. Records from
    plain loggers belong to no object, so they fail ``include`` and pass
    ``exclude``.

    Examples:
        .. code-block:: python

           # DEBUG only from ``left`` and its driver, INFO and above from all.
           handler.addFilter(
               LevelFilter(min_level=logging.INFO) | InstanceFilter(include=[left])
           )
    """

    #: Whether an object also matches the records of the components it owns.
    children: bool

    #: Weak references to the objects to let through, or ``None`` to allow all.
    _include: tuple[weakref.ReferenceType[object], ...] | None

    #: Weak references to the objects to drop, or ``None`` to drop nothing.
    _exclude: tuple[weakref.ReferenceType[object], ...] | None

    def __init__(
        self,
        *,
        include: Iterable[object] | None = None,
        exclude: Iterable[object] | None = None,
        children: bool = True,
    ) -> None:
        """Initialize the instance filter.

        Args:
            include: Component objects to let through, or ``None`` to let every
                record through. Defaults to ``None``.
            exclude: Component objects to drop, applied after ``include``.
                Defaults to ``None``.
            children: Whether an object also matches the records of the
                components it owns, such as its driver. Defaults to ``True``.

        Raises:
            TypeError: If ``include`` or ``exclude`` is a string/bytes or
                non-iterable, or if an object cannot be weakly referenced.
        """
        super().__init__()
        self._include = None if include is None else _weak_refs(include, "include")
        self._exclude = None if exclude is None else _weak_refs(exclude, "exclude")
        self.children = children

    @property
    def include(self) -> tuple[object, ...] | None:
        """The live objects to let through, or ``None`` to allow all."""
        return _live(self._include)

    @property
    def exclude(self) -> tuple[object, ...] | None:
        """The live objects to drop, or ``None`` to drop nothing."""
        return _live(self._exclude)

    def _candidates(self, record: logging.LogRecord) -> list[object]:
        """Return the live objects a record can match.

        Args:
            record: Stdlib log record.

        Returns:
            The objects behind the record's link chain (``children=True``), or
            only the object that logged it (``children=False``).
        """
        if self.children:
            links = record_link_chain(record)
        else:
            owner_link = record_owner_link(record)
            links = () if owner_link is None else (owner_link,)
        return [obj for obj in (link.obj for link in links) if obj is not None]

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        candidates = self._candidates(record)

        def matches(refs: tuple[weakref.ReferenceType[object], ...]) -> bool:
            targets = [ref() for ref in refs]
            return any(
                target is not None and target is candidate
                for target in targets
                for candidate in candidates
            )

        if self._include is not None and not matches(self._include):
            return False
        return not (self._exclude is not None and matches(self._exclude))

    @override
    def __repr__(self) -> str:
        args = [
            f"{name}={list(objects)!r}"
            for name, objects in (("include", self.include), ("exclude", self.exclude))
            if objects is not None
        ]
        if not self.children:
            args.append("children=False")
        return f"InstanceFilter({', '.join(args)})"
