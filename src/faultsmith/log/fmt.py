# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Structured log messages: objects that render themselves for every output format.

Instead of building strings by hand, log an object from this module:

.. code-block:: python

   self._logger.debug(fmt.Tx(b"arm 480"))
   self._logger.info(fmt.State("idle", "armed"))
   self._logger.info(fmt.Table(rows, title="Sweep results"))

The object stays in ``record.msg`` all the way to the handlers. Each output then
renders it in its own way: the console with colour, an aligned source column and
optional truncation; a text file untruncated and greppable; a JSON Lines file
with the raw data (for example ``bytes_hex`` for wire traffic, or the row dicts of
a table). Plain string messages are treated as :class:`Text`.

**Message classes.** :class:`Text`, :class:`Tx`, :class:`Rx`, :class:`State`,
:class:`Safety`, :class:`Divider` and :class:`Table`, all subclasses of
:class:`Message`. The class identifies the message: filters check it with
``isinstance``, and JSON Lines output stores its name under ``"type"``.
``str(message)`` returns the plain body, so messages stay readable in stock
handlers such as ``pytest``'s ``caplog``.

**How rendering works.** Every message implements :meth:`Message.render_body`,
which returns the bare text (``"state: idle → armed"``). The base class wraps that
body in a frame for each output format. The frame data comes from a
:class:`RecordMeta`, an immutable snapshot of the stdlib
:class:`logging.LogRecord` (time, level, logger name, source label, owner link,
thread, traceback and stack text) that the formatter builds once per record, so
messages never touch the ``LogRecord`` directly:

* :meth:`Message.render_console` puts the body in the console frame:
  ``time level source [thread] body``. The thread is omitted for the main
  thread, the source column is capped and padded, and the body is truncated to
  ``ConsoleOpts.max_len`` if set.
* :meth:`Message.render_text` puts it in the file frame:
  ``time level [thread] [source] body``, never truncated and without colour.
* :meth:`Message.to_json` returns ``ts``, ``level``, ``logger``, ``thread``,
  ``source``, ``type``, ``data`` (from :meth:`Message.payload_fields`) and, if
  present, ``exc``, ``stack`` and ``extra`` (custom user-specified fields).

Multi-line bodies, tracebacks and stacks indent their continuation lines by four
spaces in every text format. A class overrides a frame method only when it needs a
different layout: :class:`Safety` highlights the whole console line, and
:class:`Divider` draws an unframed full-width rule on the console.

**Writing a new message type.** Subclass :class:`Message` (usually as a frozen
dataclass), implement :meth:`~Message.render_body`, and override
:meth:`~Message.payload_fields` to choose the JSON ``data``. To change a frame,
override :meth:`~Message.render_console` or :meth:`~Message.render_text`; both
receive the :class:`RecordMeta` and the formatter's options. The formatters in
:mod:`faultsmith.log.formatters` call these methods. Nothing has to be
registered.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, override

from .logger import SOURCE_SEPARATOR, SourceLink, record_owner_link, record_source
from .options import (
    ANSI_RESET,
    CONTINUATION_INDENT,
    LEVEL_COLOURS,
    SAFETY_HIGHLIGHT,
    ConsoleOpts,
    TextFileOpts,
)

#: Width of the level column: the longest standard level name.
_LEVEL_WIDTH: int = len("CRITICAL")

#: Record attributes set by the stdlib or by FaultSmith. Every other attribute of
#: a record is user data, such as the fields passed with ``extra=``.
_BUILTIN_RECORD_ATTRS: frozenset[str] = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",  # set by logging.Formatter.format()
    "asctime",  # set by logging.Formatter.format()
    "logger_owner_link",  # set by SourceLogger
    "logger_source",  # source label set by hand, already written as "source"
}


@dataclass(frozen=True, slots=True)
class RecordMeta:
    """Typed snapshot of logger-captured metadata extracted from ``LogRecord``."""

    #: Wall-clock creation time as UNIX epoch seconds.
    created: float

    #: Milliseconds elapsed since the ``logging`` module loaded.
    elapsed_ms: float

    #: Numeric severity level (e.g., ``logging.INFO``).
    levelno: int

    #: Severity label (e.g., ``"DEBUG"``, ``"INFO"``).
    levelname: str

    #: Underlying stdlib logger name (e.g., ``"faultsmith.drivers.tty"``).
    logger_name: str

    #: Source label of the component that logged, as one string.
    #: See :func:`~faultsmith.log.logger.record_source`.
    #: Records that were not logged through a :class:`~faultsmith.log.SourceLogger`
    #: use the logger name instead
    source: str

    #: Emitting thread name (e.g., ``"MainThread"``).
    thread_name: str

    #: Formatted traceback text when ``exc_info`` or pre-formatted
    #: ``record.exc_text`` is present, else ``None``.
    exc_text: str | None = None

    #: Formatted call stack when logged with ``stack_info=True``, else ``None``.
    stack_text: str | None = None

    #: User fields of the record, passed with ``extra=`` or set by a filter.
    extra: Mapping[str, Any] = field(default_factory=dict)

    #: Link of the component that logged, from :class:`SourceLogger`, or ``None``.
    #: ``owner_link.parent`` leads to the parent owners, ``owner_link.link_chain``
    #: lists them outermost first, and ``owner_link.obj`` is the component instance
    #: (``None`` if it was deleted).
    owner_link: SourceLink | None = None

    @classmethod
    def from_record(
        cls,
        record: logging.LogRecord,
        *,
        exc_text: str | None = None,
        stack_text: str | None = None,
    ) -> RecordMeta:
        """Build a :class:`RecordMeta` snapshot from a stdlib ``LogRecord``.

        Args:
            record: Source stdlib log record.
            exc_text: Formatted exception traceback text, or ``None`` when the
                record carries neither ``exc_info`` nor a pre-formatted
                ``record.exc_text``. The formatters in
                :mod:`faultsmith.log.formatters` format ``record.exc_info``
                fresh when present and otherwise fall back to
                ``record.exc_text`` (matching :class:`logging.Formatter`), so
                suppressing a traceback in a filter requires clearing both
                attributes. Defaults to ``None``.
            stack_text: Formatted call stack, or ``None`` when the record was not
                logged with ``stack_info=True``. Defaults to ``None``.

        Returns:
            Immutable metadata snapshot for the record.
        """
        return cls(
            created=record.created,
            elapsed_ms=record.relativeCreated,
            levelno=record.levelno,
            levelname=record.levelname,
            logger_name=record.name,
            source=record_source(record),
            thread_name=record.threadName or "MainThread",
            exc_text=exc_text,
            owner_link=record_owner_link(record),
            stack_text=stack_text,
            extra={
                key: value
                for key, value in vars(record).items()
                if key not in _BUILTIN_RECORD_ATTRS
            },
        )

    def clock_str(self) -> str:
        """Format creation time as local wall-clock ``HH:MM:SS.mmm``.

        Returns:
            Wall-clock timestamp with millisecond precision.
        """
        tm = time.localtime(self.created)
        ms = int((self.created % 1) * 1000)
        return f"{time.strftime('%H:%M:%S', tm)}.{ms:03d}"


def _truncate_text(text: str, max_len: int | None, *, ascii_only: bool) -> str:
    """Truncate ``text`` to ``max_len`` characters with an ellipsis marker.

    Args:
        text: Input string to truncate.
        max_len: Maximum allowed length, or ``None`` to skip truncation.
        ascii_only: Use ``"..."`` when ``True`` or ``"…"`` when ``False``.

    Returns:
        Original ``text`` when within limits, otherwise a truncated string.
    """
    if max_len is None or max_len <= 0 or len(text) <= max_len:
        return text
    marker = "..." if ascii_only else "…"
    if max_len <= len(marker):
        return text[:max_len]
    return f"{text[: max_len - len(marker)]}{marker}"


def _indent_continuation(
    text: str, *, exc_text: str | None = None, stack_text: str | None = None
) -> str:
    """Indent continuation lines (bodies, tracebacks and stacks) by four spaces.

    Args:
        text: Rendered message body.
        exc_text: Optional formatted traceback appended below ``text``. Defaults to
            ``None``.
        stack_text: Optional formatted call stack appended below the traceback.
            Defaults to ``None``.

    Returns:
        Single-line text unchanged, or multi-line text with four-space indented
        continuation lines.
    """
    full = text
    for appendix in (exc_text, stack_text):
        if appendix:
            full = f"{full}\n{appendix}"
    lines = full.splitlines() or [""]
    if len(lines) == 1:
        return lines[0]
    indented = (f"{CONTINUATION_INDENT}{line}" for line in lines[1:])
    return "\n".join([lines[0], *indented])


def _fit_source(source: str, cap: int, *, ascii_only: bool) -> str:
    """Shorten a ``parent > child`` source chain to at most ``cap`` characters.

    Leading components are dropped first, and the gap is marked with an
    ellipsis, so the innermost component stays intact. When even the last
    component does not fit behind the marker, it is cut from its start, with
    the marker still shown.

    Args:
        source: Raw component ownership label.
        cap: Maximum label length in characters.
        ascii_only: Use ``"..."`` as the marker when ``True`` or ``"…"`` otherwise.

    Returns:
        Original ``source`` when within ``cap``, otherwise a shortened label that
        always carries the marker.
    """
    if len(source) <= cap:
        return source
    marker = "..." if ascii_only else "…"
    if cap <= len(marker):
        return source[-cap:] if cap > 0 else ""
    parts = source.split(SOURCE_SEPARATOR)
    # Keep as many trailing components as fit behind the marker.
    for start in range(1, len(parts)):
        tail = SOURCE_SEPARATOR.join(parts[start:])
        candidate = f"{marker}{SOURCE_SEPARATOR}{tail}"
        if len(candidate) <= cap:
            return candidate
    # Even the last component is too long: keep its end behind the marker.
    keep = cap - len(marker)
    return f"{marker}{parts[-1][-keep:]}"


def _format_console_source(source: str, opts: ConsoleOpts, term_width: int) -> str:
    """Cap and pad a source label for interactive console alignment.

    Args:
        source: Raw component ownership label.
        opts: Active console options.
        term_width: Current terminal width in columns.

    Returns:
        Shortened and padded source column string.
    """
    cap = opts.effective_source_cap(term_width)
    label = _fit_source(source, cap, ascii_only=opts.ascii_only) if cap > 0 else source
    pad_width = opts.source_width if opts.source_width is not None else len(label)
    if cap > 0:
        pad_width = min(pad_width, cap)
    return f"{label:<{pad_width}}"


def _console_frame(meta: RecordMeta, body: str, opts: ConsoleOpts) -> str:
    """Wrap a rendered body in the standard interactive console frame.

    Omits ``[MainThread]`` to save columns, caps/adapts the source column width,
    and applies optional console-only payload truncation.

    Args:
        meta: Captured record metadata.
        body: Frameless rendered message body.
        opts: Active console formatting options.

    Returns:
        Complete console log line (or indented multi-line block).
    """
    term_width = opts.effective_width()
    ts = f"+{meta.elapsed_ms:8.1f}ms" if opts.elapsed_time else meta.clock_str()
    lvl_plain = f"{meta.levelname:<{_LEVEL_WIDTH}}"
    if opts.colour:
        col = LEVEL_COLOURS.get(meta.levelno, "")
        lvl = f"{col}{lvl_plain}{ANSI_RESET}" if col else lvl_plain
    else:
        lvl = lvl_plain

    src = _format_console_source(meta.source, opts, term_width)
    thread_part = f"[{meta.thread_name}] " if meta.thread_name != "MainThread" else ""
    truncated = _truncate_text(body, opts.max_len, ascii_only=opts.ascii_only)
    content = _indent_continuation(
        truncated, exc_text=meta.exc_text, stack_text=meta.stack_text
    )
    return f"{ts} {lvl} {src} {thread_part}{content}"


def _text_file_frame(meta: RecordMeta, body: str) -> str:
    """Wrap a rendered body in the untruncated, greppable plain-text file frame.

    Args:
        meta: Captured record metadata.
        body: Frameless rendered message body.

    Returns:
        Plain-text log entry without ANSI escapes or payload truncation.
    """
    level = f"{meta.levelname:<{_LEVEL_WIDTH}}"
    prefix = f"{meta.clock_str()} {level} [{meta.thread_name}] [{meta.source}] "
    content = _indent_continuation(
        body, exc_text=meta.exc_text, stack_text=meta.stack_text
    )
    return f"{prefix}{content}"


class Message(ABC):
    """Abstract base class for structured ``fmt`` log messages.

    Subclasses define :meth:`render_body` and optionally :meth:`payload_fields`.
    Default templates handle console framing, plain-text file framing, JSONL
    serialization, and frameless ``str()`` rendering. The class itself identifies
    the message type: filters check it with ``isinstance``, and JSONL output
    stores its class name under ``"type"``.
    """

    @abstractmethod
    def render_body(self, *, ascii_only: bool = False) -> str:
        """Render the plain, frameless message body.

        Args:
            ascii_only: Restrict output to 7-bit ASCII glyphs. Defaults to ``False``.

        Returns:
            Frameless human-readable message text.
        """

    def payload_fields(self) -> dict[str, Any]:
        """Return typed structured fields stored under ``"data"`` in JSONL output.

        Returns:
            Dictionary of JSON-serializable payload fields for this message.
        """
        return {"message": self.render_body()}

    def __str__(self) -> str:
        """Render the plain, frameless body for stock handlers and test assertions.

        Returns:
            The output of :meth:`render_body`.
        """
        return self.render_body()

    def render_console(self, meta: RecordMeta, opts: ConsoleOpts) -> str:
        """Render this message for an interactive console sink.

        Args:
            meta: Captured metadata for the log record.
            opts: Active console sink options.

        Returns:
            Formatted console log string.
        """
        return _console_frame(meta, self.render_body(ascii_only=opts.ascii_only), opts)

    def render_text(self, meta: RecordMeta, opts: TextFileOpts) -> str:
        """Render this message for a plain-text log file sink.

        Args:
            meta: Captured metadata for the log record.
            opts: Active text-file sink options.

        Returns:
            Formatted plain-text log string.
        """
        return _text_file_frame(meta, self.render_body(ascii_only=opts.ascii_only))

    def to_json(self, meta: RecordMeta) -> dict[str, Any]:
        """Serialize this message and its metadata to a JSON-compatible mapping.

        Args:
            meta: Captured metadata for the log record.

        Returns:
            Dictionary matching FaultSmith's JSONL record schema.
        """
        payload: dict[str, Any] = {
            "ts": meta.created,
            "level": meta.levelname,
            "logger": meta.logger_name,
            "thread": meta.thread_name,
            "source": meta.source,
            "type": type(self).__name__,
            "data": self.payload_fields(),
        }
        if meta.exc_text:
            payload["exc"] = meta.exc_text
        if meta.stack_text:
            payload["stack"] = meta.stack_text
        if meta.extra:
            payload["extra"] = dict(meta.extra)
        return payload


@dataclass(frozen=True, slots=True)
class Text(Message):
    """Default free-text message for plain strings and third-party logs."""

    #: Plain message text.
    text: str

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        return self.text


@dataclass(frozen=True, slots=True)
class Tx(Message):
    """Outbound wire-traffic message (zero-copy buffer reference)."""

    #: Raw outbound bytes buffer.
    data: bytes | bytearray | memoryview

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        arrow = "->" if ascii_only else "→"
        raw = self.data if isinstance(self.data, bytes) else bytes(self.data)
        return f"{arrow} TX  {raw!r}"

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"direction": "tx", "bytes_hex": self.data.hex()}


@dataclass(frozen=True, slots=True)
class Rx(Message):
    """Inbound wire-traffic message (zero-copy buffer reference)."""

    #: Raw inbound bytes buffer.
    data: bytes | bytearray | memoryview

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        arrow = "<-" if ascii_only else "←"
        raw = self.data if isinstance(self.data, bytes) else bytes(self.data)
        return f"{arrow} RX  {raw!r}"

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"direction": "rx", "bytes_hex": self.data.hex()}


@dataclass(frozen=True, slots=True)
class State(Message):
    """Component state transition (e.g., ``idle`` to ``armed``)."""

    #: Previous component state label.
    before: str

    #: New component state label.
    after: str

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        arrow = "->" if ascii_only else "→"
        return f"state: {self.before} {arrow} {self.after}"

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"from": self.before, "to": self.after}


@dataclass(frozen=True, slots=True)
class Safety(Message):
    """Safety-critical event highlighted across the entire console line."""

    #: Description of the safety-critical event (e.g., HV armed, e-stop).
    message: str

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        return f"SAFETY: {self.message}"

    @override
    def render_console(self, meta: RecordMeta, opts: ConsoleOpts) -> str:
        plain = _console_frame(
            meta,
            self.render_body(ascii_only=opts.ascii_only),
            replace(opts, colour=False),
        )
        if not opts.colour:
            return plain
        return "\n".join(
            f"{SAFETY_HIGHLIGHT}{line}{ANSI_RESET}" for line in plain.splitlines()
        )

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"event": self.message}


@dataclass(frozen=True, slots=True)
class Divider(Message):
    """Section header rendered as a full-width rule on console and framed in files."""

    #: Section title shown in the divider rule.
    title: str

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        ch = "-" if ascii_only else "─"
        return f"{ch * 2} {self.title} {ch * 2}"

    @override
    def render_console(self, meta: RecordMeta, opts: ConsoleOpts) -> str:
        ch = "-" if opts.ascii_only else "─"
        label = f"{ch * 2} {self.title} "
        width = opts.effective_width()
        line = f"{label}{ch * max(2, width - len(label))}"
        if opts.colour:
            col = LEVEL_COLOURS.get(meta.levelno, "")
            if col:
                line = f"{col}{line}{ANSI_RESET}"
        return _indent_continuation(
            line, exc_text=meta.exc_text, stack_text=meta.stack_text
        )

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"title": self.title}


class Table(Message):
    """Atomic multi-line tabular block rendered as one indivisible log record."""

    __slots__ = ("rows", "title")

    #: Immutable snapshot of table row mappings.
    rows: tuple[dict[str, Any], ...]

    #: Heading displayed above the table columns.
    title: str

    def __init__(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        title: str = "Table",
    ) -> None:
        """Initialize a tabular message snapshot.

        Args:
            rows: Sequence of column-name-to-value mappings. Each row is copied
                into an immutable tuple so later caller mutations do not alter the
                logged snapshot.
            title: Heading printed above the column headers. Defaults to ``"Table"``.
        """
        self.rows = tuple({str(k): v for k, v in row.items()} for row in rows)
        self.title = title

    @override
    def render_body(self, *, ascii_only: bool = False) -> str:
        if not self.rows:
            return f"{self.title} (empty)"

        headers: list[str] = []
        seen: set[str] = set()
        for row in self.rows:
            for key in row:
                if key not in seen:
                    seen.add(key)
                    headers.append(key)

        widths = {
            h: max(len(h), *(len(str(row.get(h, ""))) for row in self.rows))
            for h in headers
        }
        sep = "-" if ascii_only else "─"
        hdr = "  ".join(f"{h:<{widths[h]}}" for h in headers)
        rule = "  ".join(sep * widths[h] for h in headers)
        body = [
            "  ".join(f"{str(row.get(h, '')):<{widths[h]}}" for h in headers)
            for row in self.rows
        ]
        return "\n".join([self.title, hdr, rule, *body])

    @override
    def payload_fields(self) -> dict[str, Any]:
        return {"title": self.title, "rows": [dict(row) for row in self.rows]}
