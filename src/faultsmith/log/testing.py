# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Capture log records in tests and assert on source, level, message type and text.

FaultSmith records keep their message objects (``record.msg`` is an
:mod:`~faultsmith.log.fmt` message) and their source label. Tests can therefore
check *what* was logged by *which instance*, instead of matching formatted
strings. :class:`LogCapture` provides the queries:

* :meth:`LogCapture.find` returns the matching records.
* :meth:`LogCapture.assert_logged` fails unless at least one record matches (or
  exactly ``count`` records).
* :meth:`LogCapture.assert_not_logged` fails if any record matches.

All criteria are optional and combined with AND: ``source`` (exact label),
``source_contains``, ``level``, ``message_type`` (a message class, matched like
``isinstance``) and ``message_contains``. A failed assertion lists every
captured record, so the test output shows what was logged instead.

``LogCapture`` works in two modes:

* **Wrapping pytest's** ``caplog``. The ``fs_logs`` fixture in
  ``tests/conftest.py`` does this and captures ``faultsmith`` at ``DEBUG``:

  .. code-block:: python

     def test_arm(fs_logs):
         shouter.arm(480)
         fs_logs.assert_logged(source="ChipSHOUTER(left)", message_type=fmt.State)

* **Standalone** as a context manager. It attaches a temporary handler to one
  logger (``"faultsmith"`` by default), lowers that logger's level for the
  duration if needed, and restores both on exit:

  .. code-block:: python

     with LogCapture(logger_name="faultsmith.devices.chipshouter") as logs:
         shouter.arm(480)
     logs.assert_logged(level="WARNING", message_type=fmt.Safety, count=1)

The module only uses the standard library, so it has no dependency on pytest.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self, override

from .filters import _message_type
from .fmt import Message
from .logger import record_source


def _parse_level(level: int | str) -> int:
    """Convert a level name (e.g., ``"DEBUG"``) or integer into a stdlib level.

    Args:
        level: Numeric logging level or case-insensitive stdlib level name.

    Returns:
        Numeric stdlib logging level.

    Raises:
        ValueError: If ``level`` is a string not recognized by ``logging``.
    """
    if isinstance(level, int) and not isinstance(level, bool):
        return level
    if not isinstance(level, str):
        raise ValueError(f"Invalid log level {level!r} (expected int or str)")
    name = level.strip().upper()
    mapping = logging.getLevelNamesMapping()
    if name not in mapping:
        valid = ", ".join(sorted(mapping))
        raise ValueError(f"Unknown log level {level!r} (expected one of: {valid})")
    return mapping[name]


class _HasRecords(Protocol):
    """Protocol matching objects that expose captured records (e.g., ``caplog``)."""

    @property
    def records(self) -> Sequence[logging.LogRecord]:
        """Captured stdlib log records."""
        ...


class _ListHandler(logging.Handler):
    """In-memory handler appending emitted records to a list."""

    #: Captured stdlib log records in emission order.
    records: list[logging.LogRecord]

    def __init__(self, level: int = logging.DEBUG) -> None:
        """Initialize the in-memory list handler.

        Args:
            level: Minimum level captured by this handler. Defaults to
                ``logging.DEBUG``.
        """
        super().__init__(level=level)
        self.records = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class LogCapture:
    """Query and assert captured log records by source, level, type, and text.

    Wraps either an existing record container (such as ``pytest``'s ``caplog``)
    or runs standalone as a context manager attaching a temporary handler to a
    logger.
    """

    #: External record provider (e.g., ``caplog``), or ``None`` when standalone.
    _provider: _HasRecords | None

    #: Internal handler used when operating as a standalone context manager.
    _handler: _ListHandler | None

    #: Target logger name for standalone context-manager mode.
    _logger_name: str

    #: Capture threshold for standalone context-manager mode.
    _level: int

    #: Saved logger level restored on exiting standalone context-manager mode.
    _previous_level: int | None

    def __init__(
        self,
        provider: _HasRecords | None = None,
        *,
        logger_name: str = "faultsmith",
        level: int | str = logging.DEBUG,
    ) -> None:
        """Initialize a :class:`LogCapture` helper.

        Args:
            provider: Optional external capture object exposing ``.records`` (for
                example, ``pytest``'s ``caplog``). When ``None``, use this object
                as a context manager to capture records directly. Defaults to
                ``None``.
            logger_name: Logger attached in standalone context-manager mode.
                Defaults to ``"faultsmith"``.
            level: Capture threshold in standalone context-manager mode. Defaults
                to ``logging.DEBUG``.
        """
        self._provider = provider
        self._logger_name = logger_name
        self._level = _parse_level(level)
        self._handler = None if provider is not None else _ListHandler(self._level)
        self._previous_level = None

    @property
    def records(self) -> list[logging.LogRecord]:
        """List of currently captured stdlib log records."""
        if self._provider is not None:
            return list(self._provider.records)
        return list(self._handler.records) if self._handler is not None else []

    def clear(self) -> None:
        """Clear captured records when operating in standalone mode."""
        if self._handler is not None:
            self._handler.records.clear()
        elif self._provider is not None:
            clear_fn = getattr(self._provider, "clear", None)
            if callable(clear_fn):
                clear_fn()

    def find(
        self,
        *,
        source: str | None = None,
        source_contains: str | None = None,
        level: int | str | None = None,
        message_type: type[Message] | None = None,
        message_contains: str | None = None,
    ) -> list[logging.LogRecord]:
        """Return captured records matching all provided criteria.

        Args:
            source: Exact match against :func:`record_source`. Defaults to ``None``.
            source_contains: Substring match against :func:`record_source`.
                Defaults to ``None``.
            level: Exact match against ``record.levelno``. Defaults to ``None``.
            message_type: :mod:`~faultsmith.log.fmt` message class, matched with
                ``isinstance`` semantics (plain strings count as ``fmt.Text``).
                Defaults to ``None``.
            message_contains: Substring match against ``record.getMessage()``.
                Defaults to ``None``.

        Returns:
            List of matching :class:`logging.LogRecord` instances in emission order.
        """
        target_level = _parse_level(level) if level is not None else None

        matches: list[logging.LogRecord] = []
        for record in self.records:
            src = record_source(record)
            if source is not None and src != source:
                continue
            if source_contains is not None and source_contains not in src:
                continue
            if target_level is not None and record.levelno != target_level:
                continue
            if message_type is not None and not issubclass(
                _message_type(record), message_type
            ):
                continue
            if (
                message_contains is not None
                and message_contains not in record.getMessage()
            ):
                continue
            matches.append(record)
        return matches

    def assert_logged(
        self,
        *,
        source: str | None = None,
        source_contains: str | None = None,
        level: int | str | None = None,
        message_type: type[Message] | None = None,
        message_contains: str | None = None,
        count: int | None = None,
    ) -> list[logging.LogRecord]:
        """Assert that matching log records were emitted and return them.

        Args:
            source: Exact source match. Defaults to ``None``.
            source_contains: Source substring match. Defaults to ``None``.
            level: Exact log level match. Defaults to ``None``.
            message_type: :mod:`~faultsmith.log.fmt` message class. Defaults to
                ``None``.
            message_contains: Substring match on ``record.getMessage()``. Defaults
                to ``None``.
            count: Required exact match count. When ``None``, asserts at least one
                record matched. Defaults to ``None``.

        Returns:
            Matching :class:`logging.LogRecord` list.

        Raises:
            AssertionError: If the matching record count fails the assertion.
        """
        matches = self.find(
            source=source,
            source_contains=source_contains,
            level=level,
            message_type=message_type,
            message_contains=message_contains,
        )
        ok = len(matches) == count if count is not None else len(matches) > 0
        if not ok:
            summary = self._format_captured()
            expected = f"exactly {count}" if count is not None else "at least 1"
            raise AssertionError(
                f"Expected {expected} matching log record(s), found {len(matches)} "
                f"(source={source!r}, source_contains={source_contains!r}, "
                f"level={level!r}, message_type={message_type!r}, "
                f"message_contains={message_contains!r}).\nCaptured:\n{summary}"
            )
        return matches

    def assert_not_logged(
        self,
        *,
        source: str | None = None,
        source_contains: str | None = None,
        level: int | str | None = None,
        message_type: type[Message] | None = None,
        message_contains: str | None = None,
    ) -> None:
        """Assert that no captured log record matches the given criteria.

        Args:
            source: Exact source match. Defaults to ``None``.
            source_contains: Source substring match. Defaults to ``None``.
            level: Exact log level match. Defaults to ``None``.
            message_type: :mod:`~faultsmith.log.fmt` message class. Defaults to
                ``None``.
            message_contains: Substring match on ``record.getMessage()``. Defaults
                to ``None``.

        Raises:
            AssertionError: If one or more captured records match.
        """
        self.assert_logged(
            source=source,
            source_contains=source_contains,
            level=level,
            message_type=message_type,
            message_contains=message_contains,
            count=0,
        )

    def _format_captured(self) -> str:
        """Format captured records for readable assertion failure diagnostics.

        Returns:
            Multi-line summary of captured records.
        """
        if not self.records:
            return "  (no records captured)"
        lines = [
            f"  - [{rec.levelname}] ({_message_type(rec).__name__}) {record_source(rec)}: "
            f"{rec.getMessage()!r}"
            for rec in self.records
        ]
        return "\n".join(lines)

    def __enter__(self) -> Self:
        """Attach the internal capture handler on entering a ``with`` block.

        Returns:
            This :class:`LogCapture` instance.
        """
        if self._handler is not None:
            logger = logging.getLogger(self._logger_name)
            self._previous_level = logger.level
            if logger.level == logging.NOTSET or logger.level > self._level:
                logger.setLevel(self._level)
            logger.addHandler(self._handler)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Detach the internal capture handler and restore the logger level.

        Args:
            exc_type: Exception class if the block raised, else ``None``.
            exc_val: Exception instance if the block raised, else ``None``.
            exc_tb: Traceback if the block raised, else ``None``.
        """
        if self._handler is not None:
            logger = logging.getLogger(self._logger_name)
            logger.removeHandler(self._handler)
            if self._previous_level is not None:
                logger.setLevel(self._previous_level)
                self._previous_level = None
