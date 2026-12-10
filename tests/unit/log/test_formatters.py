# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.options` and :mod:`faultsmith.log.formatters`."""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from faultsmith.log import (
    ConsoleFormatter,
    ConsoleOpts,
    JsonlFormatter,
    LogCapture,
    RecordMeta,
    TextFileFormatter,
    TextFileOpts,
    default_console_stream,
    fmt,
    get_logger,
    record_link_chain,
)
from faultsmith.log.options import is_jupyter


class _FakeStream:
    """Minimal stream stub for testing TTY and encoding auto-detection."""

    #: Declared stream text encoding.
    encoding: str | None

    #: Whether ``isatty()`` returns ``True``.
    _tty: bool

    def __init__(self, *, tty: bool = False, encoding: str | None = "utf-8") -> None:
        """Initialize the fake stream.

        Args:
            tty: Value returned by ``isatty()``. Defaults to ``False``.
            encoding: Encoding string exposed via ``encoding``. Defaults to
                ``"utf-8"``.
        """
        self._tty = tty
        self.encoding = encoding

    def isatty(self) -> bool:
        """Return whether this stub stream pretends to be a TTY.

        Returns:
            Configured TTY boolean flag.
        """
        return self._tty


def _make_record(
    msg: object,
    *,
    args: tuple[object, ...] = (),
    level: int = logging.INFO,
    logger_name: str = "faultsmith.devices.demo",
    source: str | None = None,
    thread_name: str = "MainThread",
) -> logging.LogRecord:
    """Build a stdlib ``LogRecord`` for direct formatter unit tests.

    Args:
        msg: Message string or :class:`~faultsmith.log.fmt.Message`.
        args: Optional ``%``-formatting arguments. Defaults to ``()``.
        level: Numeric severity level. Defaults to ``logging.INFO``.
        logger_name: Stdlib logger name. Defaults to ``"faultsmith.devices.demo"``.
        source: Optional ``logger_source`` attribute. Defaults to ``None``.
        thread_name: Emitting thread name. Defaults to ``"MainThread"``.

    Returns:
        Constructed ``logging.LogRecord``.
    """
    record = logging.LogRecord(
        name=logger_name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )
    record.threadName = thread_name
    if source is not None:
        record.logger_source = source
    return record


def test_console_opts_colour_and_encoding_auto_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ``ConsoleOpts.from_stream`` respects env vars, TTY, and encoding."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    assert ConsoleOpts.from_stream(_FakeStream(tty=True)).colour is True
    assert ConsoleOpts.from_stream(_FakeStream(tty=False)).colour is False

    monkeypatch.setenv("FORCE_COLOR", "1")
    assert ConsoleOpts.from_stream(_FakeStream(tty=False)).colour is True

    monkeypatch.setenv("NO_COLOR", "1")
    assert ConsoleOpts.from_stream(_FakeStream(tty=True)).colour is False
    # Explicit override beats NO_COLOR.
    assert ConsoleOpts.from_stream(_FakeStream(tty=False), colour=True).colour is True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert ConsoleOpts.from_stream(_FakeStream(tty=True)).colour is False

    assert ConsoleOpts.from_stream(_FakeStream(encoding="utf-8")).ascii_only is False
    assert ConsoleOpts.from_stream(_FakeStream(encoding="ascii")).ascii_only is True
    assert ConsoleOpts.from_stream(_FakeStream(encoding="cp1252")).ascii_only is True
    assert (
        ConsoleOpts.from_stream(_FakeStream(encoding="no-such-enc")).ascii_only is True
    )


def test_jupyter_detection_and_default_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Jupyter detection switches default console stream to ``stdout``."""
    monkeypatch.delitem(sys.modules, "ipykernel", raising=False)
    assert is_jupyter() is False
    assert default_console_stream() is sys.stderr

    monkeypatch.setitem(sys.modules, "ipykernel", SimpleNamespace())
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert is_jupyter() is True
    assert default_console_stream() is sys.stdout
    assert ConsoleOpts.from_stream(sys.stdout).colour is True


def test_console_opts_dynamic_terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ``ConsoleOpts`` queries ``shutil.get_terminal_size`` when unset."""
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(
        shutil,
        "get_terminal_size",
        lambda fallback=(80, 24): os.terminal_size((72, 24)),
    )
    opts = ConsoleOpts(width=None)
    assert opts.effective_width() == 72
    assert opts.effective_source_cap() == 24


def test_console_opts_effective_width_uses_fd_columns_and_guards_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ``effective_width`` honours ``COLUMNS``, ``fd``, and 0x0 pty fallback."""
    seen_fds: list[int] = []

    def fake_get_terminal_size(fd: int) -> os.terminal_size:
        """Return synthetic terminal sizes per file descriptor."""
        seen_fds.append(fd)
        if fd == 42:
            return os.terminal_size((180, 40))
        if fd == 0:
            return os.terminal_size((0, 0))
        raise OSError("not a tty")

    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", fake_get_terminal_size)

    opts = ConsoleOpts(width=None)
    assert opts.effective_width(fd=42) == 180
    # 0x0 pty and non-TTY fds fall back to DEFAULT_CONSOLE_WIDTH (96).
    assert opts.effective_width(fd=0) == 96
    assert opts.effective_width(fd=99) == 96
    assert seen_fds == [42, 0, 99]

    # COLUMNS overrides the fd query.
    monkeypatch.setenv("COLUMNS", "132")
    assert opts.effective_width(fd=42) == 132
    assert seen_fds == [42, 0, 99]


def test_console_formatter_main_thread_omission_and_adaptive_source() -> None:
    """Verify ``[MainThread]`` is omitted and source width adapts with a cap."""
    formatter = ConsoleFormatter(
        ConsoleOpts(colour=False, width=80, ascii_only=True, source_max_width=24)
    )

    line1 = formatter.format(_make_record("boot", source="Rig(a)"))
    assert "[MainThread]" not in line1
    assert "Rig(a) boot" in line1

    line2 = formatter.format(
        _make_record("rx ready", source="ChipSHOUTER(left)", thread_name="RxWorker-1")
    )
    assert "ChipSHOUTER(left) [RxWorker-1] rx ready" in line2

    # Subsequent short source aligns to the observed width of ChipSHOUTER(left).
    line3 = formatter.format(_make_record("done", source="Rig(a)"))
    assert "Rig(a)            done" in line3

    # Oversized source is shortened at the cap (24 chars on 80-col terminal).
    # The last component alone does not fit behind the marker, so it is cut.
    long_src = "ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)"
    line4 = formatter.format(_make_record("tx", source=long_src))
    assert "...yDriver(/dev/ttyUSB0) tx" in line4
    assert long_src not in line4


def test_console_source_drops_outer_components_first() -> None:
    """Verify oversized source chains keep the innermost components intact."""
    formatter = ConsoleFormatter(
        ConsoleOpts(colour=False, width=80, ascii_only=True, source_max_width=24)
    )
    line = formatter.format(
        _make_record("tx", source="Campaign > Sweep > SerialDriver(left)")
    )
    assert "... > SerialDriver(left) tx" in line
    assert "Campaign" not in line
    assert "Sweep" not in line


def test_console_formatter_elapsed_time_and_third_party_fallback() -> None:
    """Verify elapsed-time mode and third-party ``%``-formatted string fallback."""
    formatter = ConsoleFormatter(ConsoleOpts(colour=False, width=96, elapsed_time=True))
    rec = _make_record(
        "opened %s at %d baud",
        args=("/dev/ttyUSB0", 115200),
        logger_name="serial.serialposix",
    )
    out = formatter.format(rec)
    assert out.startswith("+")
    assert "ms " in out
    assert "serial.serialposix" in out
    assert "opened /dev/ttyUSB0 at 115200 baud" in out


def test_text_file_and_jsonl_formatters_with_exception() -> None:
    """Verify ``TextFileFormatter`` and ``JsonlFormatter`` output and ``exc_info``."""
    text_fmt = TextFileFormatter(TextFileOpts(ascii_only=False))
    jsonl_fmt = JsonlFormatter()

    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(jsonl_fmt)

    try:
        raise ValueError("bad voltage")
    except ValueError:
        exc_info = sys.exc_info()

    rec = logging.LogRecord(
        name="faultsmith.devices.shouter",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=fmt.Table([{"path": Path("/tmp/run.log"), "ok": False}], title="Fail"),
        args=(),
        exc_info=exc_info,
    )
    rec.logger_source = "ChipSHOUTER(left)"

    text_out = text_fmt.format(rec)
    assert "\033[" not in text_out
    assert "[ChipSHOUTER(left)]" in text_out
    assert "ValueError: bad voltage" in text_out

    json_line = jsonl_fmt.format(rec)
    parsed = json.loads(json_line)
    assert parsed["level"] == "ERROR"
    assert parsed["logger"] == "faultsmith.devices.shouter"
    assert parsed["source"] == "ChipSHOUTER(left)"
    assert parsed["type"] == "Table"
    assert parsed["data"]["rows"][0]["path"] == "/tmp/run.log"
    assert "ValueError: bad voltage" in parsed["exc"]


def test_formatters_preserve_preformatted_exc_text_when_exc_info_is_none() -> None:
    """Verify formatters use ``record.exc_text`` when ``exc_info`` is ``None``."""
    rec = _make_record(fmt.Tx(b"\xaa"))
    rec.exc_text = "Traceback (most recent call last):\nValueError: queued boom"

    console_out = ConsoleFormatter(ConsoleOpts(colour=False, width=96)).format(rec)
    text_out = TextFileFormatter().format(rec)
    parsed = json.loads(JsonlFormatter().format(rec))

    assert "ValueError: queued boom" in console_out
    assert "ValueError: queued boom" in text_out
    assert parsed["type"] == "Tx"
    assert parsed["exc"] == rec.exc_text


def test_concurrent_atomic_table_blocks_never_interleave() -> None:
    """Verify multi-line ``fmt.Table`` records stay atomic across worker threads."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(TextFileFormatter())
    logger = logging.getLogger("faultsmith.tests.threaded")
    logger.addHandler(handler)
    logger.propagate = False

    class _Worker:
        def __init__(self, idx: int) -> None:
            self._logger = get_logger(
                self,
                instance_id=f"w{idx}",
                logger_name="faultsmith.tests.threaded",
                parent=None,
            )

        def emit_tables(self) -> None:
            for n in range(10):
                rows = [
                    {"Step": n, "Row": r, "Owner": self._logger.source}
                    for r in range(3)
                ]
                self._logger.info(fmt.Table(rows, title=f"T-{self._logger.source}-{n}"))

    try:
        workers = [_Worker(i) for i in range(4)]
        threads = [threading.Thread(target=w.emit_tables) for w in workers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        logger.removeHandler(handler)
        logger.propagate = True

    lines = buf.getvalue().splitlines()
    # Every table emits 6 lines: 1 framed header line + 5 four-space indented lines.
    assert len(lines) == 4 * 10 * 6
    for i in range(0, len(lines), 6):
        block = lines[i : i + 6]
        assert not block[0].startswith("    ")
        assert all(line.startswith("    ") for line in block[1:])


class _ParamFormatter(logging.Formatter):
    """Custom formatter printing the ``port`` of the objects behind a record."""

    def format(self, record: logging.LogRecord) -> str:
        """Render ``source (ports)`` using the owner chain.

        Args:
            record: Record to format.

        Returns:
            Source label followed by the ports of all live owners.
        """
        meta = RecordMeta.from_record(record)
        ports = [getattr(link.obj, "port", "?") for link in record_link_chain(record)]
        return f"{meta.source} ports={ports} {record.getMessage()}"


def test_custom_formatter_reads_owner_objects_from_chain() -> None:
    """Verify a custom formatter can print parameters of the chain's objects."""

    class _Tty:
        def __init__(self, port: str) -> None:
            self.port = port
            self._logger = get_logger(self)

    class _Shouter:
        def __init__(self, port: str) -> None:
            self.port = port
            self._logger = get_logger(self, instance_id="left", name="CS")
            self.tty = _Tty("/dev/ttyUSB7")

    shouter = _Shouter("/dev/ttyUSB0")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_ParamFormatter())
    logger = logging.getLogger(_Tty.__module__)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        shouter.tty._logger.info("ping")
    finally:
        logger.removeHandler(handler)

    assert stream.getvalue().strip() == (
        "CS(left) > _Tty ports=['/dev/ttyUSB0', '/dev/ttyUSB7'] ping"
    )


@pytest.mark.parametrize(
    "formatter",
    [ConsoleFormatter(ConsoleOpts(colour=False, width=100)), TextFileFormatter()],
    ids=["console", "text-file"],
)
def test_level_column_fits_critical(formatter: logging.Formatter) -> None:
    """Verify ``CRITICAL`` lines up with shorter level names."""
    source_columns = {
        formatter.format(_make_record("msg", level=level, source="demo")).index("demo")
        for level in (logging.INFO, logging.WARNING, logging.CRITICAL)
    }
    assert len(source_columns) == 1


def test_console_thread_name_follows_the_source_column() -> None:
    """Verify a worker thread's name does not shift the source column."""
    formatter = ConsoleFormatter(ConsoleOpts(colour=False, width=100))
    main = formatter.format(_make_record("msg", source="demo"))
    worker = formatter.format(_make_record("msg", source="demo", thread_name="rx"))
    assert main.index("demo") == worker.index("demo")
    assert worker.endswith("demo [rx] msg")


@pytest.mark.parametrize(
    "formatter",
    [ConsoleFormatter(ConsoleOpts(colour=False, width=100)), TextFileFormatter()],
    ids=["console", "text-file"],
)
def test_stack_info_follows_as_indented_lines(formatter: logging.Formatter) -> None:
    """Verify ``stack_info`` is printed below the message."""
    record = _make_record("msg")
    record.stack_info = "Stack (most recent call last):\n  frame"
    lines = formatter.format(record).splitlines()
    assert lines[0].endswith("msg")
    assert lines[1:] == ["    Stack (most recent call last):", "      frame"]


def test_stack_info_is_stored_in_json_lines() -> None:
    """Verify JSON Lines output carries ``stack_info`` under ``"stack"``."""
    record = _make_record("msg")
    assert "stack" not in json.loads(JsonlFormatter().format(record))

    record.stack_info = "Stack (most recent call last):\n  frame"
    assert json.loads(JsonlFormatter().format(record))["stack"] == record.stack_info


def test_json_lines_writes_user_fields_under_extra() -> None:
    """Verify user attributes appear under ``"extra"``, and only those."""
    record = _make_record("pulse done")
    # Another handler's formatter adds ``message`` and ``asctime`` to the record.
    logging.Formatter("%(asctime)s %(message)s").format(record)
    assert "extra" not in json.loads(JsonlFormatter().format(record))

    record.volts = 480
    record.dump = Path("run/dump.bin")  # not JSON serializable, written as str
    payload = json.loads(JsonlFormatter().format(record))
    assert payload["extra"] == {"volts": 480, "dump": "run/dump.bin"}


def test_extra_argument_reaches_json_lines_only(fs_logs: LogCapture) -> None:
    """Verify ``extra=`` shows up in JSON Lines but not on console or in files."""

    class Probe:
        def __init__(self) -> None:
            self._logger = get_logger(self, logger_name="faultsmith.tests.extra")

    Probe()._logger.info("pulse done", extra={"target": "stm32-board"})
    record = fs_logs.records[-1]

    payload = json.loads(JsonlFormatter().format(record))
    assert payload["extra"] == {"target": "stm32-board"}
    for formatter in (ConsoleFormatter(), TextFileFormatter()):
        assert "stm32-board" not in formatter.format(record)
