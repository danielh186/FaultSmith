# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Formatter options, console capability detection, and the console style.

* :class:`ConsoleOpts` configures :class:`~faultsmith.log.ConsoleFormatter`:
  colour, terminal width, ASCII-only glyphs, elapsed time instead of wall-clock
  time, body truncation, and the source column width.
  :meth:`ConsoleOpts.from_stream` detects sensible values for a stream. Colour
  is enabled for terminals and Jupyter, honouring ``NO_COLOR``, ``FORCE_COLOR``
  and ``TERM=dumb``. ASCII-only is enabled when the stream's encoding cannot
  represent glyphs such as ``─``, ``→`` and ``…``.
* :class:`TextFileOpts` configures :class:`~faultsmith.log.TextFileFormatter`.
* :func:`default_console_stream` returns ``sys.stderr``, or ``sys.stdout``
  inside Jupyter so that log lines do not appear in red ``stderr`` boxes. The
  default console handler uses it, and so should your own console handlers.

The module constants (ANSI colours per level, the safety highlight style, the
default widths and the continuation indent) define the console look in one
place. This module depends on nothing else in the package, so the message classes
in :mod:`~faultsmith.log.fmt` and the formatters can both import it.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from dataclasses import dataclass
from typing import Literal, TextIO

#: ANSI escape sequence resetting text attributes.
ANSI_RESET: str = "\033[0m"

#: Default ANSI foreground colour codes keyed by numeric stdlib log level.
LEVEL_COLOURS: dict[int, str] = {
    logging.DEBUG: "\033[36m",  # cyan
    logging.INFO: "\033[32m",  # green
    logging.WARNING: "\033[33m",  # yellow
    logging.ERROR: "\033[31m",  # red
    logging.CRITICAL: "\033[1;31m",  # bold red
}

#: ANSI full-line highlight style for safety events (bold white on red).
SAFETY_HIGHLIGHT: str = "\033[1;97;41m"

#: Fallback terminal width in columns when terminal size cannot be determined.
DEFAULT_CONSOLE_WIDTH: int = 96

#: Default maximum column width reserved for the console source label.
DEFAULT_SOURCE_MAX_WIDTH: int = 36

#: Fixed four-space indentation used for multi-line bodies and tracebacks.
CONTINUATION_INDENT: str = "    "

#: Sample Unicode glyphs tested when detecting stream encoding capabilities.
_UNICODE_PROBE: str = "─→←…"


def is_jupyter() -> bool:
    """Return whether execution is running inside an IPython/Jupyter kernel.

    Returns:
        ``True`` if ``ipykernel`` is loaded in ``sys.modules``, otherwise ``False``.
    """
    return "ipykernel" in sys.modules


def default_console_stream() -> TextIO:
    """Select the default interactive console stream for the current environment.

    Defaults to ``sys.stderr`` in terminals and scripts so ``sys.stdout`` remains
    clean for machine-readable output, and switches to ``sys.stdout`` inside
    Jupyter notebooks to avoid red ``stderr`` output boxes.

    Returns:
        The default console text stream.
    """
    return sys.stdout if is_jupyter() else sys.stderr


def _supports_colour(stream: object) -> bool:
    """Detect whether ANSI colour output should be enabled for ``stream``.

    Honours ``NO_COLOR``, ``FORCE_COLOR``, ``TERM=dumb``, TTY status, and Jupyter
    notebooks.

    Args:
        stream: Target text stream.

    Returns:
        ``True`` if ANSI colour escapes are appropriate for ``stream``.
    """
    if os.environ.get("NO_COLOR"):
        return False
    force = os.environ.get("FORCE_COLOR", "")
    if force and force != "0":
        return True
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    if callable(isatty):
        try:
            if isatty():
                return True
        except (OSError, ValueError):
            return False
    return is_jupyter() and stream in (sys.stdout, sys.stderr)


def _stream_requires_ascii(stream: object) -> bool:
    """Detect whether ``stream`` cannot encode box-drawing and arrow glyphs.

    Args:
        stream: Target text stream.

    Returns:
        ``True`` if rendering should degrade to pure ASCII characters.
    """
    encoding = getattr(stream, "encoding", None)
    if not isinstance(encoding, str) or not encoding:
        return False
    try:
        _UNICODE_PROBE.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return True
    return False


def _stream_fileno(stream: object) -> int | None:
    """Return the OS file descriptor of ``stream``, or ``None`` if unavailable.

    Args:
        stream: Target text stream.

    Returns:
        Non-negative integer file descriptor, or ``None`` when the stream has
        no underlying OS descriptor.
    """
    fileno = getattr(stream, "fileno", None)
    if not callable(fileno):
        return None
    try:
        fd = fileno()
    except (OSError, ValueError):
        return None
    return fd if isinstance(fd, int) and not isinstance(fd, bool) and fd >= 0 else None


@dataclass(frozen=True, slots=True)
class ConsoleOpts:
    """Runtime formatting options for the interactive console sink."""

    #: Whether to emit ANSI colour escape sequences.
    colour: bool = True

    #: Target console width in columns, or ``None`` to query dynamically.
    width: int | None = None

    #: Whether to restrict glyphs to 7-bit ASCII characters.
    ascii_only: bool = False

    #: Whether to display elapsed milliseconds instead of wall-clock time.
    elapsed_time: bool = False

    #: Maximum body character length on the console, or ``None`` for unlimited.
    max_len: int | None = None

    #: Upper bound for the adaptive console source column width.
    source_max_width: int = DEFAULT_SOURCE_MAX_WIDTH

    #: Explicit source column pad width used by adaptive formatters.
    source_width: int | None = None

    def effective_width(self, *, fd: int | None = None) -> int:
        """Return the active console width in columns.

        Args:
            fd: Optional OS file descriptor of the target console stream. When
                given, its terminal size is queried instead of ``stdout``.
                Defaults to ``None``.

        Returns:
            Explicit :attr:`width` when set, otherwise the ``COLUMNS``
            environment variable, then the terminal width of ``fd`` (or
            ``stdout`` when ``fd`` is ``None``), falling back to
            :data:`DEFAULT_CONSOLE_WIDTH` when unavailable or non-positive.
        """
        if self.width is not None:
            return self.width
        columns = os.environ.get("COLUMNS")
        if columns:
            try:
                parsed = int(columns)
            except ValueError:
                parsed = 0
            if parsed > 0:
                return parsed
        if fd is not None:
            try:
                cols = os.get_terminal_size(fd).columns
            except OSError:
                return DEFAULT_CONSOLE_WIDTH
            return cols if cols > 0 else DEFAULT_CONSOLE_WIDTH
        return shutil.get_terminal_size((DEFAULT_CONSOLE_WIDTH, 24)).columns

    def effective_source_cap(self, term_width: int | None = None) -> int:
        """Compute the capped source column width for a terminal width.

        Args:
            term_width: Terminal width in columns. Defaults to
                :meth:`effective_width` when ``None``.

        Returns:
            Maximum characters allocated to the source label, or ``0`` if uncapped.
        """
        if self.source_max_width <= 0:
            return 0
        width = self.effective_width() if term_width is None else term_width
        return min(self.source_max_width, max(16, width // 3))

    @classmethod
    def from_stream(
        cls,
        stream: object,
        *,
        colour: bool | Literal["auto"] = "auto",
        width: int | None = None,
        ascii_only: bool | Literal["auto"] = "auto",
        elapsed_time: bool = False,
        max_len: int | None = None,
        source_max_width: int = DEFAULT_SOURCE_MAX_WIDTH,
    ) -> ConsoleOpts:
        """Create :class:`ConsoleOpts` by auto-detecting stream capabilities.

        Args:
            stream: Console stream used to detect TTY status and encoding.
            colour: ``True``, ``False``, or ``"auto"`` to detect via ``NO_COLOR``,
                ``FORCE_COLOR``, ``TERM``, TTY, and Jupyter. Defaults to ``"auto"``.
            width: Explicit column width, or ``None`` for dynamic terminal sizing.
                Defaults to ``None``.
            ascii_only: ``True``, ``False``, or ``"auto"`` to check stream encoding.
                Defaults to ``"auto"``.
            elapsed_time: Show elapsed milliseconds instead of wall-clock time.
                Defaults to ``False``.
            max_len: Maximum body length on the console, or ``None`` for unlimited.
                Defaults to ``None``.
            source_max_width: Upper cap for the adaptive source column width.
                Defaults to :data:`DEFAULT_SOURCE_MAX_WIDTH`.

        Returns:
            Resolved :class:`ConsoleOpts` instance for ``stream``.
        """
        resolved_colour = _supports_colour(stream) if colour == "auto" else colour
        resolved_ascii = (
            _stream_requires_ascii(stream) if ascii_only == "auto" else ascii_only
        )
        return cls(
            colour=resolved_colour,
            width=width,
            ascii_only=resolved_ascii,
            elapsed_time=elapsed_time,
            max_len=max_len,
            source_max_width=source_max_width,
        )


@dataclass(frozen=True, slots=True)
class TextFileOpts:
    """Runtime formatting options for plain-text log files."""

    #: Whether to restrict glyphs in plain-text log files to 7-bit ASCII.
    ascii_only: bool = False
