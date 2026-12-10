.. _python-logging:

=====================
Python Logging Basics
=====================

FaultSmith has no logging system of its own. It uses Python's standard
:mod:`logging` module and adds a few pieces on top. This page explains the parts
of :mod:`logging` that you need for the other logging pages. It assumes that you
know Python, but not the logging module. All examples use the standard library
only.

.. testsetup:: *

   import logging
   import sys


   def _reset() -> None:
       """Remove handlers and settings from the example loggers."""
       for name in ("lab", "lab.psu"):
           logger = logging.getLogger(name)
           for handler in list(logger.handlers):
               logger.removeHandler(handler)
               handler.close()
           logger.setLevel(logging.NOTSET)
           logger.propagate = True

.. testcleanup:: *

   _reset()

Why Logging Instead of ``print``
================================

``print`` writes every message to the same place, always. A log call does two
more things: it says how important the message is (its *level*) and who sends it
(its *logger*). The program decides later, in one place, which messages to show,
where to write them and how they look. The code that logs does not change.

This split matters most for libraries. FaultSmith, ``pyserial`` and most other
libraries log, but they never decide where the output goes. Your script does.
You can show everything while you debug a device, write a complete log file
during a long campaign, and keep the console quiet, all without touching the
library.

The Pieces
==========

Five kinds of objects work together:

.. code-block:: text

   your code ──► logger ──────► handler ──────► formatter ──► console, file, …
                 (name, level)  (level, filters) (record → text)

* A **log record** is one message, created by one log call.
* A **level** says how important a record is.
* A **logger** is the named object your code calls. It creates records.
* A **handler** sends records to one destination, such as the console or a file.
* A **formatter** turns a record into the text that a handler writes.
* A **filter** decides, record by record, whether a handler writes it.

The following sections explain each piece.

Log Records
-----------

Every call such as ``logger.warning(...)`` creates a
:class:`logging.LogRecord`. The record stores the message and everything known
about the moment it was logged:

.. code-block:: python

   logger.warning("output %s at %.1f V", "on", 12.0)

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Record attribute
     - Value in this example
   * - ``msg`` and ``args``
     - ``"output %s at %.1f V"`` and ``("on", 12.0)``
   * - ``getMessage()``
     - ``"output on at 12.0 V"`` (``msg`` with the ``args`` filled in)
   * - ``levelname`` / ``levelno``
     - ``"WARNING"`` / ``30``
   * - ``name``
     - The name of the logger, for example ``"lab.psu"``
   * - ``created``
     - The time of the call, in seconds since the epoch
   * - ``threadName``
     - The thread that logged, usually ``"MainThread"``
   * - ``exc_info``
     - The exception, for ``logger.exception(...)`` or ``exc_info=True``

The message text is only built when a handler actually writes the record.
That is why log calls pass values as arguments (``"%s"``) instead of using an
f-string: a ``DEBUG`` message that nobody shows costs almost nothing.

``msg`` does not have to be a string. Any object works, and ``getMessage()``
calls ``str()`` on it. FaultSmith uses this to log message *objects* that know
how to display themselves (see :ref:`logging-usage`).

Levels
------

A level is a number. The module defines five named levels:

.. list-table::
   :header-rows: 1
   :widths: 16 10 74

   * - Level
     - Value
     - Meaning
   * - ``DEBUG``
     - 10
     - Detailed diagnostics, such as every byte sent to a device.
   * - ``INFO``
     - 20
     - Normal progress, such as "device armed".
   * - ``WARNING``
     - 30
     - Something unexpected or important that does not stop the program.
   * - ``ERROR``
     - 40
     - An operation failed.
   * - ``CRITICAL``
     - 50
     - The program, or the hardware, cannot continue safely.

Loggers and handlers both have a level setting, and it works as a threshold. A
setting of ``INFO`` lets ``INFO``, ``WARNING``, ``ERROR`` and ``CRITICAL``
through and drops ``DEBUG``. A sixth value, ``NOTSET`` (0), means "no level of
my own".

Loggers
-------

A logger is identified by its name. :func:`logging.getLogger` returns the same
object every time it is called with the same name, so any part of a program can
reach any logger by name:

.. doctest::

   >>> import logging
   >>> psu = logging.getLogger("lab.psu")
   >>> logging.getLogger("lab.psu") is psu
   True

Dots in the name build a tree. ``lab.psu`` is a child of ``lab``, and ``lab`` is
a child of the **root logger**, which is the top of every tree and has no name
(``logging.getLogger()``):

.. doctest::

   >>> lab = logging.getLogger("lab")
   >>> psu.parent is lab
   True
   >>> lab.parent is logging.getLogger()
   True

The usual convention is one logger per module, named after the module:
``logging.getLogger(__name__)``. The tree of loggers then follows the package
structure. FaultSmith's loggers are all below ``faultsmith``, for example
``faultsmith.devices.chipshouter``.

**A logger without a level asks its parent.** New loggers start at ``NOTSET``.
Their *effective level* is the level of the nearest ancestor that has one. The
root logger starts at ``WARNING``, so by default only warnings and above get
through:

.. doctest::

   >>> psu.level
   0
   >>> psu.getEffectiveLevel() == logging.WARNING
   True
   >>> lab.setLevel(logging.DEBUG)
   >>> psu.getEffectiveLevel() == logging.DEBUG
   True
   >>> lab.setLevel(logging.NOTSET)

Changing the level of ``lab`` changes it for every logger below ``lab`` that has
no level of its own.

Handlers
--------

A logger does not write anything by itself. **Handlers** do. Each handler sends
records to one destination:

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Handler
     - Destination
   * - :class:`logging.StreamHandler`
     - A stream, such as ``sys.stderr`` (the default) or ``sys.stdout``.
   * - :class:`logging.FileHandler`
     - A file.
   * - :class:`logging.handlers.RotatingFileHandler`
     - A file that is replaced by a new one when it reaches a size limit.
   * - :class:`logging.handlers.QueueHandler`
     - A queue, so a background thread can do the slow writing.

.. note::

   The standard :class:`logging.handlers.QueueHandler` formats records in its
   ``prepare()`` method and replaces ``record.msg`` with a plain string, which
   flattens FaultSmith's structured :mod:`~faultsmith.log.fmt` messages into
   plain text for listener-side filters and formatters. When using a queue with
   structured messages, subclass ``QueueHandler`` and override ``prepare()`` so
   that ``record.msg`` is kept intact (copy the record, pre-format ``exc_info``
   into ``record.exc_text`` so tracebacks survive, and clear ``exc_info`` and
   ``args``).

You attach handlers to loggers, and a logger can have several. Each handler has
its own level as well:

.. testcode::

   import logging
   import sys

   lab = logging.getLogger("lab")
   lab.setLevel(logging.DEBUG)

   console = logging.StreamHandler(sys.stdout)
   console.setLevel(logging.INFO)
   lab.addHandler(console)

   psu = logging.getLogger("lab.psu")
   psu.info("output on")
   psu.debug("raw reply: %r", b"OK")  # the logger lets it pass, the handler does not

.. testoutput::

   output on

.. testcode::
   :hide:

   _reset()

Formatters
----------

A handler without a formatter writes only the message text. A
:class:`logging.Formatter` decides what a line looks like. The stdlib formatter
takes a template with ``%(attribute)s`` placeholders for the record attributes:

.. testcode::

   console = logging.StreamHandler(sys.stdout)
   console.setFormatter(logging.Formatter("%(levelname)-8s %(name)s: %(message)s"))
   lab.addHandler(console)

   psu.warning("output %s at %.1f V", "on", 12.0)

.. testoutput::

   WARNING  lab.psu: output on at 12.0 V

Each handler has one formatter, so the console and a log file can look
different. FaultSmith ships formatters for the console, text files and JSON
Lines, so you rarely write a template yourself.

.. testcode::
   :hide:

   _reset()

Filters
-------

A filter looks at one record and decides whether the handler writes it. Any
function that takes a record and returns ``True`` (keep) or ``False`` (drop) can
be a filter:

.. testcode::

   console = logging.StreamHandler(sys.stdout)
   console.addFilter(lambda record: "heartbeat" not in record.getMessage())
   lab.addHandler(console)

   psu.warning("heartbeat missed")
   psu.warning("over-current")

.. testoutput::

   over-current

A handler can have several filters. It writes a record only if every filter
keeps it. Loggers accept filters too, but a filter on a logger only sees records
logged *on that logger*, not the ones coming up from its children. Put filters on
handlers.

.. testcode::
   :hide:

   _reset()

.. _python-logging-journey:

The Journey of a Record
=======================

This is the part that explains most surprises. When code calls
``logger.info(...)`` on ``lab.psu``, the record travels like this:

.. code-block:: text

   psu.info("output on")
     │
     ├─ 1. Level gate: is INFO >= the effective level of "lab.psu"?
     │     No  → the record is dropped. Nothing else happens.
     │     Yes → a record is created.
     │
     ├─ 2. Handlers of "lab.psu": each checks its own level and filters,
     │     formats the record and writes it.
     │
     ├─ 3. Propagation to the parent "lab": its handlers do the same.
     │     The level of "lab" is NOT checked again.
     │
     └─ 4. Propagation to the root logger: its handlers do the same.

Three consequences:

* **Both levels must allow a record.** The logger level decides whether the
  record exists at all. The handler level decides whether that handler writes
  it. To see ``DEBUG`` messages, lower both.
* **Records climb the tree.** A handler on ``lab`` sees the records of
  ``lab.psu`` and of every other logger below ``lab``. A handler on the root
  logger sees everything.
* **Ancestor levels do not stop climbing records.** Only the level of the logger
  the call was made on counts. Setting ``propagate = False`` on a logger stops
  the climb at that logger.

The example puts one handler on ``lab`` and one on ``lab.psu``:

.. testcode::

   def tagged_handler(tag: str) -> logging.Handler:
       handler = logging.StreamHandler(sys.stdout)
       handler.setFormatter(logging.Formatter(f"{tag}: %(levelname)s %(message)s"))
       return handler

   lab.addHandler(tagged_handler("lab handler"))
   psu.addHandler(tagged_handler("psu handler"))
   lab.setLevel(logging.WARNING)

   psu.info("one")       # dropped: psu has no level, its effective level is WARNING

   psu.setLevel(logging.INFO)
   psu.info("two")       # passes psu's gate, then reaches both handlers

   psu.propagate = False
   psu.info("three")     # stops at psu, the lab handler never sees it

.. testoutput::

   psu handler: INFO two
   lab handler: INFO two
   psu handler: INFO three

Record ``two`` reached the ``lab`` handler although ``lab`` is set to
``WARNING``: the ``lab`` level was never checked, because the record was logged
on ``lab.psu``.

.. testcode::
   :hide:

   _reset()

Common Pitfalls
===============

**"My DEBUG messages do not show."** Two gates must be open: the level of the
logger (or of its nearest ancestor with a level), and the level of the handler.
Lowering only one of them is not enough.

**"Every line appears twice."** Two handlers on the path of a record both write
it, for example one on ``faultsmith`` and one on the root logger. Remove one of
them, or set ``propagate = False`` on the lower logger.

**"Warnings appear even though I configured nothing."** If no handler at all is
found on the path, Python prints ``WARNING`` and above to ``sys.stderr`` as a last
resort, as bare message text.

**``logging.basicConfig`` and ``logging.info``.** ``logging.basicConfig()`` adds a
handler to the root logger. The module-level functions ``logging.info()``,
``logging.warning()`` and so on log on the root logger and call
``basicConfig()`` for you if the root logger has no handler yet. After that, a
second console handler sits on the root logger, and records from libraries that
already have their own console handler appear twice. Prefer named loggers and
explicit handlers, as shown on these pages. ``basicConfig`` also does nothing if
the root logger already has a handler, which makes the order of calls matter.

**Filters on loggers.** A filter on a logger does not see records that come up
from child loggers. Put filters on handlers.

**Unclosed files.** Call ``handler.close()`` after removing a file handler. It
writes buffered data and releases the file, which matters on Windows and in
long-running notebooks.

**f-strings in log calls.** ``logger.debug(f"reply {data!r}")`` builds the text
even when ``DEBUG`` is hidden. Pass values as arguments instead:
``logger.debug("reply %r", data)``.

How FaultSmith Uses This
========================

FaultSmith keeps all of the above and adds a few pieces:

* Every FaultSmith logger is below ``faultsmith``, named after its module.
* ``import faultsmith`` sets the ``faultsmith`` logger to ``INFO`` and attaches
  one console handler to it. That is the only configuration FaultSmith does.
* Records carry the device instance that logged them, and messages can be
  objects (``Tx``, ``State``, ``Table``, …) instead of strings.
* FaultSmith provides formatters for the console, text files and JSON Lines, and
  filters that select records by instance or message type.

:ref:`logging-usage` shows how to use these pieces to control the output of
your experiments.
