# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Structured logging for FaultSmith, built on the standard :mod:`logging` module.

There is no configuration function to call. Importing ``faultsmith`` attaches
:data:`default_handler` to the ``"faultsmith"`` logger, so ``INFO`` and above
appear on the console (stderr, or stdout inside Jupyter). The environment
variable ``FAULTSMITH_LOG_LEVEL`` (e.g. ``DEBUG`` or ``WARNING``) changes that
level without touching code. Everything else is ordinary stdlib logging: attach
stdlib handlers with the formatters and filters from this package wherever you
need output. The logging guide in the documentation has recipes for files, JSON
Lines, per-device logs, filtering and routing.

The package adds three things on top of the stdlib:

* **Instance labels**: :func:`get_logger` gives each component instance a
  :class:`SourceLogger`. It labels every record with the instance and its
  owners, such as ``ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)``.
* **Structured messages**: :mod:`fmt` classes (``Tx``, ``State``, ``Safety``,
  ``Table``, …) are logged as objects and render themselves differently for the
  console, text files and JSON Lines.
* **Building blocks**: formatters, filters and handlers that work with any
  stdlib logger and handler.

Modules:

.. list-table::
   :widths: 22 78

   * - :mod:`~faultsmith.log.logger`
     - :func:`get_logger`, :class:`SourceLogger` and :class:`SourceLink`
       (instance labels, ownership chains and the owner objects behind them).
   * - :mod:`~faultsmith.log.fmt`
     - The message classes, how they render, and :class:`RecordMeta`
       (the record data every render method receives).
   * - :mod:`~faultsmith.log.formatters`
     - :class:`ConsoleFormatter`, :class:`TextFileFormatter`,
       :class:`JsonlFormatter`: attach one to a handler to choose its output
       format.
   * - :mod:`~faultsmith.log.filters`
     - :class:`LevelFilter`, :class:`MessageFilter`, :class:`SourceFilter` and
       :class:`InstanceFilter`: choose which records a handler writes. They are
       :class:`RecordFilter` objects and combine with ``|``, ``&`` and ``~``.
   * - :mod:`~faultsmith.log.handlers`
     - :class:`ConsoleHandler`, :data:`default_handler` and
       :class:`RunSummaryHandler`.
   * - :mod:`~faultsmith.log.options`
     - :class:`ConsoleOpts` and :class:`TextFileOpts` for the formatters,
       console detection, and the console style constants.
   * - :mod:`~faultsmith.log.testing`
     - :class:`LogCapture` for assertions in unit tests.
"""

from __future__ import annotations

from . import fmt
from .filters import (
    FilterLike,
    InstanceFilter,
    LevelFilter,
    MessageFilter,
    RecordFilter,
    SourceFilter,
)
from .fmt import Message, RecordMeta
from .formatters import ConsoleFormatter, JsonlFormatter, TextFileFormatter
from .handlers import ConsoleHandler, RunSummaryHandler, default_handler
from .logger import (
    SourceLink,
    SourceLogger,
    get_logger,
    record_link_chain,
    record_owner_link,
    record_source,
)
from .options import ConsoleOpts, TextFileOpts, default_console_stream
from .testing import LogCapture

__all__ = [
    "ConsoleFormatter",
    "ConsoleHandler",
    "ConsoleOpts",
    "FilterLike",
    "InstanceFilter",
    "JsonlFormatter",
    "LevelFilter",
    "LogCapture",
    "Message",
    "MessageFilter",
    "RecordFilter",
    "RecordMeta",
    "RunSummaryHandler",
    "SourceFilter",
    "SourceLink",
    "SourceLogger",
    "TextFileFormatter",
    "TextFileOpts",
    "default_console_stream",
    "default_handler",
    "fmt",
    "get_logger",
    "record_link_chain",
    "record_owner_link",
    "record_source",
]
