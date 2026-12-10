# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Stdlib-facing formatters for :mod:`faultsmith.log.fmt` messages.

A :mod:`~faultsmith.log.fmt` message knows how to render itself for each output
format. A formatter decides which of those renderings its handler writes. Every
formatter's ``format`` method takes the same three steps for a stdlib
:class:`logging.LogRecord`:

1. Collect the record's metadata (time, level, logger, source, thread,
   traceback and stack text) in a :class:`~faultsmith.log.fmt.RecordMeta`.
2. Take the message object from ``record.msg``, an instance of a
   :class:`~faultsmith.log.fmt.Message` subclass such as
   :class:`~faultsmith.log.fmt.Tx`. Plain strings are wrapped in
   :class:`~faultsmith.log.fmt.Text`.
3. Call the message's render method for the formatter's output format:

   * :class:`ConsoleFormatter` calls ``render_console`` with its
     :class:`~faultsmith.log.options.ConsoleOpts`.
   * :class:`TextFileFormatter` calls ``render_text`` with its
     :class:`~faultsmith.log.options.TextFileOpts`.
   * :class:`JsonlFormatter` calls ``to_json`` and serializes the result.

The formatter class, not the handler, decides the output format: a
``StreamHandler`` on stderr with a :class:`TextFileFormatter` prints file-style
lines to the console. Formatters also keep state that a message cannot hold, such
as the adaptive source column width of :class:`ConsoleFormatter`, so give each
handler its own formatter instance.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import replace
from typing import override

from . import fmt
from .fmt import Message, RecordMeta
from .options import ConsoleOpts, TextFileOpts


def _resolve_message(record: logging.LogRecord) -> Message:
    """Return the :class:`Message` from ``record`` or wrap it as ``fmt.Text``.

    Args:
        record: Stdlib log record to inspect.

    Returns:
        ``record.msg`` when it is already a :class:`Message`, otherwise a
        :class:`~faultsmith.log.fmt.Text` wrapping ``record.getMessage()``.
    """
    if isinstance(record.msg, Message):
        return record.msg
    return fmt.Text(record.getMessage())


def _record_meta(formatter: logging.Formatter, record: logging.LogRecord) -> RecordMeta:
    """Snapshot ``record``, formatting traceback and stack with ``formatter``.

    When ``record.exc_info`` is present it is formatted fresh by ``formatter``;
    otherwise pre-formatted ``record.exc_text`` is used, matching
    :class:`logging.Formatter`. A filter that suppresses tracebacks must clear
    both ``record.exc_info`` and ``record.exc_text``.

    Args:
        formatter: Formatter whose ``formatException`` and ``formatStack`` apply.
        record: Stdlib log record.

    Returns:
        Metadata snapshot for the record.
    """
    exc_text = (
        formatter.formatException(record.exc_info)
        if record.exc_info
        else record.exc_text
    )
    stack_text = formatter.formatStack(record.stack_info) if record.stack_info else None
    return RecordMeta.from_record(record, exc_text=exc_text, stack_text=stack_text)


class ConsoleFormatter(logging.Formatter):
    """Interactive terminal formatter with adaptive capped source column alignment."""

    #: Base console formatting options.
    opts: ConsoleOpts

    #: Monotonically growing observed source column width (bounded by cap).
    _source_width: int

    #: Lock guarding adaptive source-width updates across threads.
    _lock: threading.Lock

    #: File descriptor of the handler's current stream, or ``None`` for stdout.
    _stream_fd: int | None

    def __init__(self, opts: ConsoleOpts | None = None) -> None:
        """Initialize the console formatter.

        Args:
            opts: Console formatting options. Defaults to :class:`ConsoleOpts`
                with default values when ``None``.
        """
        super().__init__()
        self.opts = opts or ConsoleOpts()
        self._source_width = 0
        self._lock = threading.Lock()
        self._stream_fd = None

    @override
    def format(self, record: logging.LogRecord) -> str:
        meta = _record_meta(self, record)
        effective_opts = self._resolve_opts(meta.source)
        return _resolve_message(record).render_console(meta, effective_opts)

    def _resolve_opts(self, source: str) -> ConsoleOpts:
        """Resolve dynamic width and adaptive source padding for a record.

        Args:
            source: Record source label.

        Returns:
            Concrete :class:`ConsoleOpts` snapshot for rendering this record.
        """
        term_width = self.opts.effective_width(fd=self._stream_fd)
        if self.opts.source_width is not None:
            return replace(self.opts, width=term_width)

        cap = self.opts.effective_source_cap(term_width)
        observed = min(len(source), cap) if cap > 0 else len(source)
        with self._lock:
            if observed > self._source_width:
                self._source_width = observed
            current_width = self._source_width
        return replace(self.opts, width=term_width, source_width=current_width)


class TextFileFormatter(logging.Formatter):
    """Plain, untruncated, greppable formatter for log files (never emits ANSI)."""

    #: Plain-text file formatting options.
    opts: TextFileOpts

    def __init__(self, opts: TextFileOpts | None = None) -> None:
        """Initialize the plain-text file formatter.

        Args:
            opts: Text-file formatting options. Defaults to :class:`TextFileOpts`
                with default values when ``None``.
        """
        super().__init__()
        self.opts = opts or TextFileOpts()

    @override
    def format(self, record: logging.LogRecord) -> str:
        meta = _record_meta(self, record)
        return _resolve_message(record).render_text(meta, self.opts)


class JsonlFormatter(logging.Formatter):
    """Machine-readable JSON Lines formatter emitting one JSON object per record."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        meta = _record_meta(self, record)
        return json.dumps(_resolve_message(record).to_json(meta), default=str)
