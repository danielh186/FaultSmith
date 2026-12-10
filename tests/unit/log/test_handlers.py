# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.handlers`."""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from faultsmith.log import (
    ConsoleFormatter,
    ConsoleHandler,
    ConsoleOpts,
    LogCapture,
    RunSummaryHandler,
    default_handler,
    fmt,
)


def _record(msg: object, *, level: int, source: str) -> logging.LogRecord:
    """Construct a ``LogRecord`` carrying a ``logger_source`` attribute.

    Args:
        msg: Message string or :class:`~faultsmith.log.fmt.Message`.
        level: Numeric severity level.
        source: Source label.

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
    rec.logger_source = source
    return rec


def _import_with_env(value: str | None) -> subprocess.CompletedProcess[str]:
    """Import ``faultsmith`` in a fresh interpreter and report the default levels.

    Args:
        value: Value of ``FAULTSMITH_LOG_LEVEL``, or ``None`` to leave it unset.

    Returns:
        Finished process. Its stdout is ``"<handler level> <logger level>"``.
    """
    env = {k: v for k, v in os.environ.items() if k != "FAULTSMITH_LOG_LEVEL"}
    env.pop("PYTHONWARNINGS", None)
    if value is not None:
        env["FAULTSMITH_LOG_LEVEL"] = value
    code = (
        "import logging, faultsmith\n"
        "from faultsmith.log import default_handler\n"
        "logger = logging.getLogger('faultsmith')\n"
        "assert default_handler in logger.handlers\n"
        "print(default_handler.level, logger.level)\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.parametrize(
    ("value", "handler_level", "logger_level"),
    [
        (None, logging.INFO, logging.INFO),
        ("", logging.INFO, logging.INFO),
        ("DEBUG", logging.DEBUG, logging.DEBUG),
        (" debug ", logging.DEBUG, logging.DEBUG),
        ("WARNING", logging.WARNING, logging.INFO),
        ("ERROR", logging.ERROR, logging.INFO),
        ("CRITICAL", logging.CRITICAL, logging.INFO),
    ],
)
def test_default_levels_follow_environment_variable(
    value: str | None, handler_level: int, logger_level: int
) -> None:
    """Verify ``FAULTSMITH_LOG_LEVEL`` sets the levels applied on import."""
    result = _import_with_env(value)
    assert result.stdout.split() == [str(handler_level), str(logger_level)]
    assert "FAULTSMITH_LOG_LEVEL" not in result.stderr


@pytest.mark.parametrize("value", ["LOUD", "NOTSET", "10"])
def test_invalid_environment_level_warns_and_falls_back_to_info(value: str) -> None:
    """Verify an unusable value warns and keeps ``INFO`` instead of failing."""
    result = _import_with_env(value)
    assert result.stdout.split() == [str(logging.INFO), str(logging.INFO)]
    assert f"Ignoring FAULTSMITH_LOG_LEVEL='{value}'" in result.stderr


def test_default_handler_attached_to_faultsmith_logger() -> None:
    """Verify ``import faultsmith`` attaches the default console handler."""
    assert default_handler in logging.getLogger("faultsmith").handlers
    assert isinstance(default_handler, ConsoleHandler)
    assert isinstance(default_handler.formatter, ConsoleFormatter)


def test_console_handler_stream_follows_jupyter_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ``ConsoleHandler`` writes to stderr, or stdout inside Jupyter."""
    monkeypatch.delitem(sys.modules, "ipykernel", raising=False)
    assert ConsoleHandler().stream is sys.stderr

    monkeypatch.setitem(sys.modules, "ipykernel", SimpleNamespace())
    assert ConsoleHandler().stream is sys.stdout


def test_console_handler_defaults_and_explicit_arguments() -> None:
    """Verify ``ConsoleHandler`` level, stream and options, detected or given."""
    detected = ConsoleHandler(io.StringIO())
    assert detected.level == logging.NOTSET
    assert isinstance(detected.formatter, ConsoleFormatter)
    # A StringIO is not a TTY, so detection turns colour off.
    assert detected.formatter.opts.colour is False

    buf = io.StringIO()
    opts = ConsoleOpts(colour=False, width=60, elapsed_time=True)
    explicit = ConsoleHandler(buf, opts=opts, level=logging.WARNING)
    assert explicit.stream is buf
    assert explicit.level == logging.WARNING
    assert isinstance(explicit.formatter, ConsoleFormatter)
    assert explicit.formatter.opts is opts

    logger = logging.getLogger("faultsmith.tests.console_handler")
    logger.addHandler(explicit)
    try:
        logger.warning(fmt.Safety("HV armed"))
        logger.info("below the handler level")
    finally:
        logger.removeHandler(explicit)
    out = buf.getvalue()
    assert "SAFETY: HV armed" in out
    assert "below the handler level" not in out


def test_console_handler_set_stream_refreshes_detection_and_width(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ``setStream()`` refreshes auto options and keeps user formatters."""

    class _FdStringIO(io.StringIO):
        """In-memory text stream with configurable TTY flag and file descriptor."""

        #: Simulated file descriptor returned by ``fileno()``.
        _fd: int

        #: Whether ``isatty()`` reports an interactive terminal.
        _tty: bool

        def __init__(self, fd: int, *, tty: bool) -> None:
            """Initialize the fake stream.

            Args:
                fd: Simulated OS file descriptor.
                tty: Whether the stream behaves like a TTY.
            """
            super().__init__()
            self._fd = fd
            self._tty = tty

        def fileno(self) -> int:
            """Return the simulated file descriptor."""
            return self._fd

        def isatty(self) -> bool:
            """Return whether the stream is a simulated TTY."""
            return self._tty

    def fake_get_terminal_size(fd: int) -> os.terminal_size:
        """Return distinct terminal widths for each simulated file descriptor."""
        if fd == 42:
            return os.terminal_size((180, 40))
        if fd == 84:
            return os.terminal_size((120, 40))
        raise OSError("not a tty")

    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(os, "get_terminal_size", fake_get_terminal_size)

    first = _FdStringIO(42, tty=True)
    second = _FdStringIO(84, tty=False)
    handler = ConsoleHandler(first)
    assert isinstance(handler.formatter, ConsoleFormatter)
    assert handler.formatter.opts.colour is True
    assert (
        len(
            handler.formatter.format(
                _record(fmt.Divider("a"), level=logging.INFO, source="s")
            )
        )
        > 170
    )

    # Switching streams on an auto-detected handler refreshes colour and width.
    assert handler.setStream(second) is first
    assert isinstance(handler.formatter, ConsoleFormatter)
    assert handler.formatter.opts.colour is False
    assert (
        len(
            handler.formatter.format(
                _record(fmt.Divider("a"), level=logging.INFO, source="s")
            )
        )
        == 120
    )

    # Setting the same stream is a no-op returning None.
    assert handler.setStream(second) is None

    # A user-supplied ConsoleFormatter stays across setStream() with updated width.
    custom = ConsoleFormatter(ConsoleOpts(colour=False))
    handler.setFormatter(custom)
    assert handler.setStream(first) is second
    assert handler.formatter is custom
    assert custom.opts.colour is False
    assert (
        len(custom.format(_record(fmt.Divider("a"), level=logging.INFO, source="s")))
        == 180
    )


def test_default_handler_renders_messages_and_suppresses_debug() -> None:
    """Verify the default handler renders messages, drops DEBUG, and is removable."""
    buf = io.StringIO()
    previous = default_handler.setStream(buf)
    # The developer's FAULTSMITH_LOG_LEVEL must not change the outcome.
    previous_level = default_handler.level
    default_handler.setLevel(logging.INFO)
    logging.getLogger("faultsmith").setLevel(logging.INFO)
    try:
        logger = logging.getLogger("faultsmith.tests.default")
        logger.info(fmt.State("idle", "armed"))
        logger.debug("hidden debug line")
        out = buf.getvalue()
        assert "state: idle" in out
        assert "armed" in out
        assert "hidden debug line" not in out

        logging.getLogger("faultsmith").removeHandler(default_handler)
        logger.info("after removal")
        assert "after removal" not in buf.getvalue()
    finally:
        default_handler.setLevel(previous_level)
        if previous is not None:
            default_handler.setStream(previous)


def test_run_summary_handler_counts_table_and_context_manager() -> None:
    """Verify ``RunSummaryHandler`` tallies records and emits a sorted ``fmt.Table``."""
    logger = logging.getLogger("faultsmith.tests.summary")
    logger.setLevel(logging.DEBUG)

    with (
        LogCapture(logger_name="faultsmith.tests.summary") as logs,
        RunSummaryHandler(
            logger_name="faultsmith.tests.summary",
            title="Campaign Summary",
        ) as summary,
    ):
        logger.info("ignored info", extra={"logger_source": "Dev(a)"})
        logger.warning("warn 1", extra={"logger_source": "Dev(a)"})
        logger.warning("warn 2", extra={"logger_source": "Dev(a)"})
        logger.error("err 1", extra={"logger_source": "Dev(b)"})
        logger.critical("crit 1", extra={"logger_source": "Dev(b)"})

    counts = summary.counts()
    assert counts["Dev(a)"] == {"WARNING": 2, "ERROR": 0, "CRITICAL": 0, "total": 2}
    assert counts["Dev(b)"] == {"WARNING": 0, "ERROR": 1, "CRITICAL": 1, "total": 2}

    # Exiting the context manager emits the summary fmt.Table automatically.
    table_records = logs.assert_logged(message_type=fmt.Table, level="INFO", count=1)
    table = table_records[0].msg
    assert isinstance(table, fmt.Table)
    assert table.title == "Campaign Summary"
    # Higher severity source ("Dev(b)") sorts ahead of warning-only source ("Dev(a)").
    assert [row["Source"] for row in table.rows] == ["Dev(b)", "Dev(a)"]

    summary.reset()
    assert summary.counts() == {}
    assert str(summary.to_table()) == "Campaign Summary (empty)"


def test_run_summary_handler_thread_safety() -> None:
    """Verify ``RunSummaryHandler`` counts concurrently emitted warnings safely."""
    handler = RunSummaryHandler(emit_on_exit=False)
    errors: list[BaseException] = []

    def _worker(worker_id: int) -> None:
        try:
            for _ in range(50):
                handler.emit(
                    _record(
                        "glitch timeout",
                        level=logging.WARNING,
                        source=f"Shouter({worker_id})",
                    )
                )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    counts = handler.counts()
    assert len(counts) == 4
    assert all(entry["WARNING"] == 50 for entry in counts.values())
