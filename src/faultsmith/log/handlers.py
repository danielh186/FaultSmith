# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Handlers shipped with FaultSmith: console output and a run summary.

A handler decides *where* records go. Its level, filters, and formatter decide
*which* records it writes and *how* they look. This module provides the console
handlers and a run summary. Every other destination (files, JSON Lines,
per-device logs) uses a plain stdlib handler with the formatters and filters of
this package; see the logging guide for recipes.

* :class:`ConsoleHandler` is a :class:`logging.StreamHandler` that writes to
  ``sys.stderr`` (or ``sys.stdout`` inside Jupyter) through a
  :class:`ConsoleFormatter` whose colour and glyph options are detected from
  that stream. Use it for any additional console output, e.g. a second console
  handler with its own level and filters.
* :data:`default_handler` is the :class:`ConsoleHandler` that
  ``import faultsmith`` attaches to the ``"faultsmith"`` logger. Its level is
  ``INFO``, or the one named by the environment variable
  ``FAULTSMITH_LOG_LEVEL``. Change its level, formatter, or filters to adjust
  the console output, or remove it from the ``"faultsmith"`` logger to replace
  it with your own handler.
* :class:`RunSummaryHandler` prints nothing per record. It counts warnings,
  errors, and criticals per source label and, at the end of a run, logs them as
  one :class:`~faultsmith.log.fmt.Table`, so the devices that had problems stand
  out after a long campaign.
"""

from __future__ import annotations

import logging
import os
import threading
import warnings
from types import TracebackType
from typing import Self, TextIO, override

from . import fmt
from .formatters import ConsoleFormatter
from .logger import SourceLogger, record_source
from .options import ConsoleOpts, _stream_fileno, default_console_stream


class ConsoleHandler(logging.StreamHandler[TextIO]):
    """Stream handler that writes FaultSmith's console output.

    A plain :class:`logging.StreamHandler` with a :class:`ConsoleFormatter`
    already set. It writes to
    :func:`~faultsmith.log.options.default_console_stream` (``sys.stderr``, or
    ``sys.stdout`` inside Jupyter) unless given another stream, and detects
    colour and glyph support from that stream unless given explicit options.
    Level, filters, and formatter can be changed like on any stdlib handler.

    Calling ``setStream()`` re-detects colour, glyphs, and terminal width from
    the new stream when the handler still uses its auto-detected default
    formatter. A user-installed :class:`ConsoleFormatter` is kept and its
    terminal-width detection is updated to the new stream.

    Examples:
        .. code-block:: python

           # A second console output with only the DEBUG lines of one device.
           debug_handler = ConsoleHandler()
           debug_handler.addFilter(
               InstanceFilter(include=[shouter])
               & LevelFilter(max_level=logging.DEBUG)
           )
           logging.getLogger("faultsmith").addHandler(debug_handler)
    """

    #: Auto-detected formatter created when ``opts`` was ``None``, or ``None``.
    _auto_formatter: ConsoleFormatter | None

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        opts: ConsoleOpts | None = None,
        level: int = logging.NOTSET,
    ) -> None:
        """Initialize the console handler.

        Args:
            stream: Stream to write to, or ``None`` for
                :func:`~faultsmith.log.options.default_console_stream`. Defaults
                to ``None``.
            opts: Console formatting options, or ``None`` to detect them from
                the stream with :meth:`ConsoleOpts.from_stream`. Defaults to
                ``None``.
            level: Handler level. Defaults to ``logging.NOTSET`` (write every
                record that reaches the handler).
        """
        super().__init__(default_console_stream() if stream is None else stream)
        self.setLevel(level)
        formatter = ConsoleFormatter(
            ConsoleOpts.from_stream(self.stream) if opts is None else opts
        )
        self._auto_formatter = formatter if opts is None else None
        formatter._stream_fd = _stream_fileno(self.stream)
        super().setFormatter(formatter)

    @override
    def setFormatter(self, fmt: logging.Formatter | None) -> None:
        """Set the handler formatter and bind its stream fd if applicable.

        Args:
            fmt: Formatter to attach, or ``None`` to clear it.
        """
        self._auto_formatter = None
        if isinstance(fmt, ConsoleFormatter):
            fmt._stream_fd = _stream_fileno(self.stream)
        super().setFormatter(fmt)

    @override
    def setStream(self, stream: TextIO) -> TextIO | None:
        """Switch the output stream and refresh console detection.

        Args:
            stream: New output stream.

        Returns:
            The previous stream, or ``None`` if ``stream`` is already active.
        """
        old = super().setStream(stream)
        if old is not None:
            if (
                self._auto_formatter is not None
                and self.formatter is self._auto_formatter
            ):
                formatter = ConsoleFormatter(ConsoleOpts.from_stream(self.stream))
                formatter._stream_fd = _stream_fileno(self.stream)
                self._auto_formatter = formatter
                super().setFormatter(formatter)
            elif isinstance(self.formatter, ConsoleFormatter):
                self.formatter._stream_fd = _stream_fileno(self.stream)
        return old


#: Environment variable that sets the level of :data:`default_handler`.
LOG_LEVEL_ENV_VAR: str = "FAULTSMITH_LOG_LEVEL"


def _default_level() -> int:
    """Read the level of :data:`default_handler` from the environment.

    Returns:
        The level named by :data:`LOG_LEVEL_ENV_VAR` (case-insensitive), or
        ``logging.INFO`` if the variable is unset, empty, or not a level name.
        The last case also issues a warning. ``NOTSET`` is not accepted.
    """
    value = os.environ.get(LOG_LEVEL_ENV_VAR, "").strip()
    if not value:
        return logging.INFO
    level = logging.getLevelNamesMapping().get(value.upper(), logging.NOTSET)
    if level == logging.NOTSET:
        warnings.warn(
            f"Ignoring {LOG_LEVEL_ENV_VAR}={value!r}: expected DEBUG, INFO, "
            "WARNING, ERROR or CRITICAL. Using INFO.",
            stacklevel=2,
        )
        return logging.INFO
    return level


#: Console handler attached to the ``"faultsmith"`` logger on import, at ``INFO``
#: unless :data:`LOG_LEVEL_ENV_VAR` names another level.
#: Remove it with: ``logging.getLogger("faultsmith").removeHandler(default_handler)``.
default_handler: ConsoleHandler = ConsoleHandler(level=_default_level())


class RunSummaryHandler(logging.Handler):
    """Thread-safe counting handler producing an end-of-run warning/error table.

    Can be attached directly to any stdlib logger or used as a context manager
    that attaches on entry, detaches on exit, and optionally logs the summary
    table when leaving the block.
    """

    #: Logger attached when used as a context manager.
    _target_logger: logging.Logger

    #: Whether exiting the context manager automatically logs the summary table.
    _emit_on_exit: bool

    #: Summary table title used when auto-emitting on context exit.
    _title: str

    #: Log level used when auto-emitting the summary table.
    _emit_level: int

    #: Lock protecting per-source severity tallies across concurrent threads.
    _count_lock: threading.Lock

    #: Nested mapping of ``source -> {levelno: count}``.
    _counts: dict[str, dict[int, int]]

    def __init__(
        self,
        *,
        min_level: int = logging.WARNING,
        logger_name: str = "faultsmith",
        emit_on_exit: bool = True,
        emit_level: int = logging.INFO,
        title: str = "Run Summary",
    ) -> None:
        """Initialize the run-summary counting handler.

        Args:
            min_level: Minimum numeric level counted by this handler. Defaults to
                ``logging.WARNING``.
            logger_name: Logger attached when used as a context manager (empty
                string targets the root logger). Defaults to ``"faultsmith"``.
            emit_on_exit: Whether exiting the context manager emits the summary
                table automatically. Defaults to ``True``.
            emit_level: Level used when emitting the summary table. Defaults to
                ``logging.INFO``.
            title: Title used for the generated :class:`~faultsmith.log.fmt.Table`.
                Defaults to ``"Run Summary"``.
        """
        super().__init__(level=min_level)
        self._target_logger = logging.getLogger(logger_name)
        self._emit_on_exit = emit_on_exit
        self._emit_level = emit_level
        self._title = title
        self._count_lock = threading.Lock()
        self._counts = {}

    @override
    def emit(self, record: logging.LogRecord) -> None:
        source = record_source(record)
        with self._count_lock:
            bucket = self._counts.setdefault(source, {})
            bucket[record.levelno] = bucket.get(record.levelno, 0) + 1

    def counts(self) -> dict[str, dict[str, int]]:
        """Return a snapshot of warning, error, and critical counts per source.

        Returns:
            Dictionary mapping each source name to a mapping with ``"WARNING"``,
            ``"ERROR"``, ``"CRITICAL"``, and ``"total"`` integer counts.
        """
        with self._count_lock:
            snapshot: dict[str, dict[str, int]] = {}
            for source in sorted(self._counts):
                levels = self._counts[source]
                warnings = levels.get(logging.WARNING, 0)
                errors = levels.get(logging.ERROR, 0)
                criticals = levels.get(logging.CRITICAL, 0)
                snapshot[source] = {
                    "WARNING": warnings,
                    "ERROR": errors,
                    "CRITICAL": criticals,
                    "total": sum(levels.values()),
                }
            return snapshot

    def to_table(self, *, title: str | None = None) -> fmt.Table:
        """Build a :class:`~faultsmith.log.fmt.Table` summarizing recorded counts.

        Args:
            title: Optional heading override. Defaults to the handler's configured
                title when ``None``.

        Returns:
            Tabular summary sorted by error/critical severity descending, then
            warning count descending, then source name.
        """
        heading = self._title if title is None else title
        snapshot = self.counts()
        ordered = sorted(
            snapshot.items(),
            key=lambda item: (
                -(item[1]["CRITICAL"] + item[1]["ERROR"]),
                -item[1]["WARNING"],
                item[0],
            ),
        )
        rows = [
            {
                "Source": source,
                "Warnings": data["WARNING"],
                "Errors": data["ERROR"],
                "Critical": data["CRITICAL"],
            }
            for source, data in ordered
        ]
        return fmt.Table(rows, title=heading)

    def emit_summary(
        self,
        logger: logging.Logger | SourceLogger | None = None,
        *,
        level: int | None = None,
        title: str | None = None,
    ) -> fmt.Table:
        """Log the summary table and return it.

        Args:
            logger: Target logger or :class:`SourceLogger`. Defaults to the
                handler's configured target logger when ``None``.
            level: Log level for the emitted table. Defaults to ``emit_level``
                configured on initialization when ``None``.
            title: Optional heading override for the table. Defaults to ``None``.

        Returns:
            The emitted :class:`~faultsmith.log.fmt.Table` instance.
        """
        table = self.to_table(title=title)
        target = self._target_logger if logger is None else logger
        emit_lvl = self._emit_level if level is None else level
        target.log(emit_lvl, table)
        return table

    def reset(self) -> None:
        """Clear all recorded counts."""
        with self._count_lock:
            self._counts.clear()

    def __enter__(self) -> Self:
        """Attach this handler to its target logger on entering a ``with`` block.

        Returns:
            This :class:`RunSummaryHandler` instance.
        """
        self._target_logger.addHandler(self)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Detach this handler and optionally log the summary table on exit.

        Args:
            exc_type: Exception class if the block raised, else ``None``.
            exc_val: Exception instance if the block raised, else ``None``.
            exc_tb: Traceback if the block raised, else ``None``.
        """
        self._target_logger.removeHandler(self)
        if self._emit_on_exit:
            self.emit_summary()
