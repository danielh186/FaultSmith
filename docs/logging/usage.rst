.. _logging-usage:

=====================
Using FaultSmith Logs
=====================
This page is for people who use FaultSmith devices in scripts and notebooks.


Out of the box, FaultSmith logs to the console without any setup. On import, it
sets the ``faultsmith`` logger to ``INFO`` and adds one console handler, so
warnings, errors and state changes appear while the ``DEBUG`` wire traffic stays
hidden. The root logger of your script is not touched. To start with another
level, set the environment variable ``FAULTSMITH_LOG_LEVEL`` (see
`Setting the Level with an Environment Variable`_).

The sections below show how to change this without modifying FaultSmith's code.
Use them to read the output, adjust verbosity, write files or filter records:

* **Read** the console output and log from your own script
  (`Reading Console Output`_, `Logging from Your Own Script`_).
* **Choose how much** is shown, for all devices or for one module or device
  (`Changing Verbosity`_).
* **Write** logs to text files and JSON Lines (`Writing Log Files`_).
* **Filter** which messages each output writes, by level, device instance or
  message type (`Filtering Records on a Handler`_).

FaultSmith logs through Python's standard :mod:`logging` module. If the words
*logger*, *handler* or *propagation* are new to you, read
:ref:`python-logging` first: this page builds on it.

.. testsetup:: *

   import io
   import logging
   import sys
   import tempfile
   from pathlib import Path

   from faultsmith.log import (
       ConsoleFormatter,
       ConsoleOpts,
       default_handler,
       fmt,
       get_logger,
   )


   class TtyDriver:
       """Demo serial driver: logs every byte it sends and receives."""

       def __init__(self, port: str) -> None:
           self._logger = get_logger(
               self, instance_id=port, logger_name="faultsmith.drivers.tty"
           )
           self.port = port

       def write(self, data: bytes) -> None:
           self._logger.debug(fmt.Tx(data))

       def read(self) -> bytes:
           reply = b"OK\r\n"
           self._logger.debug(fmt.Rx(reply))
           return reply


   class ChipSHOUTER:
       """Demo fault-injection device that owns a TtyDriver."""

       def __init__(self, port: str, *, name: str | None = None) -> None:
           self._logger = get_logger(
               self,
               instance_id=port,
               label=f"ChipSHOUTER({name})" if name else None,
               logger_name="faultsmith.devices.chipshouter",
           )
           self.tty = TtyDriver(port)
           self.armed = False
           self.volts = 0

       def arm(self, volts: int) -> None:
           if volts > 500:
               self._logger.error("arm refused: %d V is above the 500 V limit", volts)
               return
           self.tty.write(f"arm {volts}\r\n".encode())
           self.armed, self.volts = True, volts
           self._logger.info(fmt.State("idle", "armed"))
           self._logger.warning(fmt.Safety(f"HV armed ({volts} V)"))

       def pulse(self) -> None:
           self.tty.write(b"pulse\r\n")
           self.tty.read()

       def disarm(self) -> None:
           self._logger.info(fmt.State("armed", "idle"))
           self.tty.write(b"disarm\r\n")
           self.armed, self.volts = False, 0


   shouter_a = ChipSHOUTER("/dev/ttyUSB0", name="A")
   shouter_b = ChipSHOUTER("/dev/ttyUSB1", name="B")


   class _Stdout:
       """Stream that writes to the current ``sys.stdout`` (doctest replaces it)."""

       def write(self, text: str) -> None:
           sys.stdout.write(text)

       def flush(self) -> None:
           sys.stdout.flush()


   _REAL_STREAM = default_handler.stream
   _REAL_FORMATTER = default_handler.formatter
   _ROOT_HANDLERS = list(logging.getLogger().handlers)
   _QUIET = io.StringIO()


   def _console(on: bool) -> None:
       """Show the console output in the examples, or hide it."""
       default_handler.setStream(_Stdout() if on else _QUIET)


   def _reset(*, console: bool = False) -> None:
       """Restore the logging setup that the examples start from."""
       for name in (
           "faultsmith",
           "faultsmith.devices.chipshouter",
           "faultsmith.drivers.tty",
           "sweep",
           "serial",
           "",
       ):
           logger = logging.getLogger(name or None)
           keep = {"faultsmith": [default_handler], "sweep": [default_handler]}.get(
               name, _ROOT_HANDLERS if name == "" else []
           )
           for handler in list(logger.handlers):
               if handler not in keep:
                   logger.removeHandler(handler)
                   if handler is not default_handler:
                       handler.close()
           for handler in keep:
               if handler not in logger.handlers:
                   logger.addHandler(handler)
           logger.propagate = True
           if name:
               logger.setLevel(logging.NOTSET)
       logging.getLogger("faultsmith").setLevel(logging.INFO)
       logging.getLogger("sweep").setLevel(logging.INFO)
       default_handler.setLevel(logging.INFO)
       default_handler.filters.clear()
       default_handler.setFormatter(ConsoleFormatter(ConsoleOpts(colour=False, width=88)))
       _console(console)


   _reset(console=True)
   logging.getLogger("sweep").removeHandler(default_handler)

.. testcleanup:: *

   _reset()
   logging.getLogger("sweep").removeHandler(default_handler)
   logging.getLogger("sweep").setLevel(logging.NOTSET)
   default_handler.setStream(_REAL_STREAM)
   default_handler.setFormatter(_REAL_FORMATTER)

.. Getting Started
.. ===============

.. By default faultsmith is configured to print all message of level ``INFO`` and
.. above to the console.

.. The examples on this page use a demo device, ``ChipSHOUTER``, that owns a
.. serial driver, ``TtyDriver``. They are defined behind the scenes and log the way
.. real FaultSmith devices do:

.. .. list-table::
..    :header-rows: 1
..    :widths: 26 74

..    * - Call
..      - What it logs
..    * - ``shouter_a.arm(480)``
..      - ``DEBUG``: the bytes sent to the device. ``INFO``: the state change
..        ``idle → armed``. ``WARNING``: a safety message, high voltage is on.
..        Above 500 V it logs an ``ERROR`` instead and does nothing.
..    * - ``shouter_a.pulse()``
..      - ``DEBUG``: the bytes sent and the reply received.
..    * - ``shouter_a.disarm()``
..      - ``INFO``: the state change ``armed → idle``. ``DEBUG``: the bytes sent.

.. The device logs through the logger ``faultsmith.devices.chipshouter``, its
.. driver through ``faultsmith.drivers.tty``. The console output on this page is
.. shown without colour and at a fixed width of 88 columns.

.. The examples connect two ChipSHOUTERs, on ``/dev/ttyUSB0`` and
.. ``/dev/ttyUSB1``. Each gets a short ``name`` (``"A"`` and ``"B"``) that only
.. serves to tell them apart in the log: their messages are labelled
.. ``ChipSHOUTER(A)`` and ``ChipSHOUTER(B)``. Without a name, the port would be
.. used instead, as in ``ChipSHOUTER(/dev/ttyUSB0)``.

.. .. testcode::

..    shouter_a = ChipSHOUTER("/dev/ttyUSB0", name="A")
..    shouter_b = ChipSHOUTER("/dev/ttyUSB1", name="B")

..    shouter_a.arm(480)
..    shouter_a.pulse()

.. .. testoutput::
..    :options: +NORMALIZE_WHITESPACE

..    ... INFO    ChipSHOUTER(A) state: idle → armed
..    ... WARNING ChipSHOUTER(A) SAFETY: HV armed (480 V)

.. The ``DEBUG`` messages, the bytes on the wire, are hidden by default.
.. `Changing Verbosity`_ shows how to see them.

What FaultSmith Adds
====================

FaultSmith keeps the standard logging system and adds three things you see in
the output: source labels, message types, and a ready-made console.

Source Labels
-------------

Loggers for drivers and devices are named by their module path. Every instance
of a class in the same module therefore shares one stdlib logger, and the logger
name alone cannot tell those instances apart.

To distinguish log messages from multiple instances of the same module,
FaultSmith adds a **source label** to every log record. The label identifies the device
instance that produced the log record. A component created inside another component takes the owner's label as its prefix.
The chain therefore follows the ownership of the objects: a driver that a device creates
is labelled with that device in front of it:

* ``Device(A)``: the class name, combined with an instance identifier.
* ``Device(A) > Driver(/dev/ttyUSB0)``: a component that belongs to another
  component is prefixed with its owner, joined by ``" > "``.


In a custom handler or filter, read the label from a
log record with :func:`faultsmith.log.record_source`, which returns the source
label of a log record.
Every module exposes its logger source label as ``_logger.source``.

The source label serves two purposes. It is printed in every output, so the log
messages can be associated with the device that produced them. It cam also be used
for filtering with :class:`~faultsmith.log.SourceFilter` (see
`Filter by Source Label`_). Records from loggers outside FaultSmith, such
as your own script or ``pyserial``, use their logger name instead.

Message Types
-------------

FaultSmith components log message *objects* instead of plain strings. Each type
displays itself in a way that suits the output: compact on the console, complete
in text files, and as raw data in JSON Lines. Plain strings are automatically wrapped
in ``Text``.

.. list-table::
   :header-rows: 1
   :widths: 13 11 44 32

   * - Type
     - Usual level
     - Shown as
     - JSON Lines ``data``
   * - :class:`~faultsmith.log.fmt.Text`
     - any
     - The plain message text.
     - ``message``
   * - :class:`~faultsmith.log.fmt.Tx`
     - ``DEBUG``
     - ``→ TX  b'arm 480\r\n'``: bytes sent to a device.
     - ``direction``, ``bytes_hex``
   * - :class:`~faultsmith.log.fmt.Rx`
     - ``DEBUG``
     - ``← RX  b'OK\r\n'``: bytes received from a device.
     - ``direction``, ``bytes_hex``
   * - :class:`~faultsmith.log.fmt.State`
     - ``INFO``
     - ``state: idle → armed``: a component changed its state.
     - ``from``, ``to``
   * - :class:`~faultsmith.log.fmt.Safety`
     - ``WARNING``
     - ``SAFETY: HV armed (480 V)``. On a colour console the whole line is
       highlighted in white on red.
     - ``event``
   * - :class:`~faultsmith.log.fmt.Divider`
     - ``INFO``
     - ``── Sweep 1 ──``. On the console a rule across the full width.
     - ``title``
   * - :class:`~faultsmith.log.fmt.Table`
     - ``INFO``
     - A table with a title, written as one block of lines.
     - ``title``, ``rows``

You can log these types from your own script as well
(see `Logging from Your Own Script`_).
In a record, ``record.msg`` is the message object itself, so a filter can check
its type with ``isinstance(record.msg, fmt.Safety)``.

Reading Console Output
======================

A console line has up to five parts:

.. code-block:: text

   14:02:11.418 INFO     ChipSHOUTER(/dev/ttyUSB0) [Worker-1] state: idle → armed
   └── time ──┘ └level─┘ └─────── source ────────┘ └ thread ┘ └──── message ────┘

* **Time**: the wall-clock time with milliseconds.
* **Level**: padded to eight characters, the length of ``CRITICAL``.
* **Source**: the source label, padded so that the messages line up. The column
  grows to the longest label seen so far, up to a third of the console width
  (at most 36 characters). Longer labels are shortened from the left, so the
  innermost component stays readable.
* **Thread**: only shown for threads other than the main thread.
* **Message**: the message. Multi-line messages, such as tables and
  tracebacks, continue on the following lines, indented by four spaces.


**Colour.** Level names are coloured, ``Safety`` lines are highlighted across
the whole line, and dividers are drawn in the colour of their level. Colour is
switched on automatically when the console is a terminal or a Jupyter notebook.
The usual environment variables override this:

* ``NO_COLOR`` (any value): never use colour.
* ``FORCE_COLOR`` (any value except ``0``): always use colour, for example in a
  CI system that displays colour codes.
* ``TERM=dumb``: no colour.

**Plain characters.** If the console cannot display characters such as ``→``,
``─`` and ``…`` (some Windows consoles), FaultSmith uses ``->``, ``-`` and
``...`` instead.

**Jupyter.** Inside a notebook the console output goes to ``sys.stdout``
instead of ``sys.stderr``, so it is not shown in red boxes.

Logging from Your Own Script
============================

Your script can log through the same console. Create a logger for the script,
give it a level, and attach :data:`~faultsmith.log.handlers.default_handler` to it. The
``fmt`` message types work with any logger:


.. TODO: update when table formatting is improved!!
.. testcode::

   import logging

   from faultsmith.log import default_handler, fmt

   log = logging.getLogger("sweep")
   log.setLevel(logging.INFO)
   log.addHandler(default_handler)

   log.info(fmt.Divider("Sweep 1"))
   log.info("sweep finished after %d pulses", 3)
   log.info(
       fmt.Table(
           [{"Volts": 300, "Faults": 0}, {"Volts": 480, "Faults": 2}],
           title="Results",
       )
   )

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ── Sweep 1 ─────────────────────────────────────────────────────────────────────────────
   ... INFO    sweep          sweep finished after 3 pulses
   ... INFO    sweep          Results
       Volts  Faults
       ─────  ──────
       300    0
       480    2

The handler must be attached by hand because ``sweep`` is not below
``faultsmith`` in the logger tree, so its records never propagate to the ``faultsmith``
handler. Instead, they climb to the root logger, which has no handler by
default. Python's last-resort handler then prints only the warnings and errors,
as bare text.

Use the ``%`` style for values (``log.info("... %d pulses", 3)``), not
f-strings, and log exceptions with ``log.exception(...)`` inside an ``except``
block, which adds the traceback. If you would rather have one console for
everything, including third-party libraries, see
`Replacing the Console Handler`_.

Replacing the Console Handler
-----------------------------

To format logs from your script, FaultSmith, and third-party libraries
uniformly on one console, attach a :class:`~faultsmith.log.ConsoleHandler` to
the root logger. Because records propagate up to the root logger by default,
remove ``default_handler`` from ``faultsmith`` so their messages are not printed twice:

.. testcode::

   from faultsmith.log import ConsoleHandler

   log.removeHandler(default_handler)
   logging.getLogger("faultsmith").removeHandler(default_handler)

   console = ConsoleHandler(level=logging.INFO)
   logging.getLogger().addHandler(console)

.. testcode::
   :hide:

   console.setStream(_Stdout())
   console.setFormatter(ConsoleFormatter(ConsoleOpts(colour=False, width=88)))

All records now reach the same handler:

.. testcode::

   log.info("sweep started")
   shouter_a.arm(600)
   logging.getLogger("serial").warning("port was reset")

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... INFO    sweep          sweep started
   ... ERROR   ChipSHOUTER(A) arm refused: 600 V is above the 500 V limit
   ... WARNING serial         port was reset

.. note::

   The root logger defaults to ``WARNING``, so third-party loggers without their
   own level only emit ``WARNING`` and above unless you also lower the root
   logger's level (``logging.getLogger().setLevel(logging.INFO)``).

.. testcode::
   :hide:

   _reset(console=True)

Changing Verbosity
==================

Three gates decide whether a record is printed, checked in this order:

1. **Logger level.** The logger that logs compares the record's level with its
   effective level: its own level, or that of the nearest ancestor that has
   one. FaultSmith's module loggers, such as ``faultsmith.drivers.tty``, have
   none, so they use the level of ``faultsmith`` (``INFO`` by default). Records
   below that level (``DEBUG``) are never created.
2. **Handler level.** The record then climbs the logger tree and reaches every
   handler on the way, such as ``default_handler`` on ``faultsmith``. Each
   handler writes only records at or above its own level (``INFO`` by default
   for ``default_handler``).
3. **Handler filters.** Last, the filters of each handler can filter out records
   to prevent them from getting handled.
   These support parameters, such as the device instance or the message type.

To see more, open the gates; to see less, close one. Levels and filters can be
changed at any time while a script runs; there is no setup function that has to
run again. :ref:`python-logging-journey` explains the path of a record in
detail.

Increase Loglevel (show less)
-----------------------------

Close the logger gate further to show only warnings and errors:

.. testcode::

   logging.getLogger("faultsmith").setLevel(logging.WARNING)

Decrease Loglevel (show more)
-----------------------------

Open both level gates to see every ``DEBUG`` message:

.. testcode::

   logging.getLogger("faultsmith").setLevel(logging.DEBUG)
   default_handler.setLevel(logging.DEBUG)

   shouter_a.pulse()

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... DEBUG   … > TtyDriver(/dev/ttyUSB0)   → TX  b'pulse\r\n'
   ... DEBUG   … > TtyDriver(/dev/ttyUSB0)   ← RX  b'OK\r\n'


Setting the Level with an Environment Variable
----------------------------------------------

``FAULTSMITH_LOG_LEVEL`` sets the level of the console output without changing
any code:

.. code-block:: console

   $ FAULTSMITH_LOG_LEVEL=DEBUG python sweep.py      # also show the wire traffic
   $ FAULTSMITH_LOG_LEVEL=WARNING python sweep.py    # only warnings and errors

The value must be ``DEBUG``, ``INFO``, ``WARNING``, ``ERROR`` or ``CRITICAL``,
any other value is ignored and the ``INFO`` fallback is used.

.. code-block:: text

   UserWarning: Ignoring FAULTSMITH_LOG_LEVEL='LOUD': expected DEBUG, INFO, WARNING, ERROR or CRITICAL. Using INFO.

A valid value sets the two level gates on import:

.. list-table::
   :header-rows: 1
   :widths: 40 30 30

   * - ``FAULTSMITH_LOG_LEVEL``
     - ``default_handler``
     - ``faultsmith`` logger
   * - not set or empty
     - ``INFO``
     - ``INFO``
   * - ``DEBUG``
     - ``DEBUG``
     - ``DEBUG``
   * - ``WARNING``, ``ERROR`` or ``CRITICAL``
     - as set
     - ``INFO``

When ``FAULTSMITH_LOG_LEVEL`` is set to ``WARNING`` or higher, only the console
output (``default_handler``) becomes quieter. The ``faultsmith`` logger remains
at ``INFO``, so any additional handler you attach (such as a file handler) still
receives ``INFO`` messages.

``FAULTSMITH_LOG_LEVEL`` is read once when ``faultsmith`` is imported. Changes to
``os.environ`` after that point have no effect unless the process or notebook
kernel is restarted.

Change Loglevel for one module
------------------------------

Keep the ``faultsmith`` logger at ``INFO`` and lower only the logger of that
module. Its own level overrides the inherited ``INFO``. The handler must still
let ``DEBUG`` through:

.. testcode::

   logging.getLogger("faultsmith").setLevel(logging.INFO)
   logging.getLogger("faultsmith.drivers.tty").setLevel(logging.DEBUG)
   default_handler.setLevel(logging.DEBUG)

Change loglevel for one instance
--------------------------------

Levels belong to loggers, and all instances of a class share one logger. To see
``DEBUG`` for one instance, open the logger gate for everyone and attach a filter
to a handler that lets only the records of that instance through (see
`Filtering Records on a Handler`_).

Method 1: Filtering the Console Handler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Open both level gates, then let a filter on ``default_handler`` put the
``INFO`` floor back for everyone except ChipSHOUTER A:

.. testcode::

   from faultsmith.log import InstanceFilter, LevelFilter

   shouter_a = ChipSHOUTER("/dev/ttyUSB0", name="A")

   # 1. Every component creates its DEBUG records.
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   # 2. The handler accepts them. This removes its INFO floor for everyone.
   default_handler.setLevel(logging.DEBUG)

   # 3. Filter out everything below the INFO floor except for ChipSHOUTER A and the components it owns.
   debug_cs_a = LevelFilter(min_level=logging.INFO) | InstanceFilter(
       include=[shouter_a]
   )
   default_handler.addFilter(debug_cs_a)

   shouter_a.pulse()  # DEBUG lines are printed
   shouter_b.pulse()  # DEBUG lines are filtered out

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... DEBUG   … > TtyDriver(/dev/ttyUSB0)   → TX  b'pulse\r\n'
   ... DEBUG   … > TtyDriver(/dev/ttyUSB0)   ← RX  b'OK\r\n'

.. testcode::
   :hide:

   default_handler.removeFilter(debug_cs_a)
   default_handler.setLevel(logging.INFO)

Method 2: A Second Console Handler
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Instead of changing ``default_handler``, add a second console handler that
writes only the ``DEBUG`` lines of ChipSHOUTER A.

:class:`~faultsmith.log.ConsoleHandler` creates a console handler that looks
like ``default_handler``: same stream, same formatting, but by default without a level
limit, so it writes every record that reaches it.
Set a limit with ``ConsoleHandler(level=...)`` or ``setLevel()`` if you need one:

.. testcode::

   from faultsmith.log import ConsoleHandler

   # 1. Every component creates its DEBUG records.
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   # 2. A second console handler. default_handler stays at INFO.
   debug_a_handler = ConsoleHandler()

   # 3. The filter lets through only the DEBUG lines of ChipSHOUTER A and the
   #    components it owns. INFO and above are left to default_handler.
   debug_a_handler.addFilter(
       InstanceFilter(include=[shouter_a]) & LevelFilter(max_level=logging.DEBUG)
   )
   logging.getLogger("faultsmith").addHandler(debug_a_handler)

.. testcode::
   :hide:

   debug_a_handler.setStream(_Stdout())
   debug_a_handler.setFormatter(ConsoleFormatter(ConsoleOpts(colour=False, width=88)))

.. testcode::

   shouter_a.arm(480)
   shouter_b.arm(240)

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... DEBUG   … > TtyDriver(/dev/ttyUSB0)   → TX  b'arm 480\r\n'
   ... INFO    ChipSHOUTER(A)                state: idle → armed
   ... WARNING ChipSHOUTER(A)                SAFETY: HV armed (480 V)
   ... INFO    ChipSHOUTER(B)                state: idle → armed
   ... WARNING ChipSHOUTER(B)                SAFETY: HV armed (240 V)

.. note::

   Lowering the ``faultsmith`` logger to ``DEBUG`` lets every record of
   ChipSHOUTER A reach **both** handlers, and ``default_handler`` already writes
   ``INFO`` and above. ``LevelFilter(max_level=logging.DEBUG)`` leaves those to
   it. Without that upper bound, every ``INFO``, ``WARNING`` and ``ERROR`` line
   of ChipSHOUTER A is printed twice.

The second handler leaves ``default_handler`` as it is, and can be removed again in
one line:

.. testcode::

   logging.getLogger("faultsmith").removeHandler(debug_a_handler)
   logging.getLogger("faultsmith").setLevel(logging.INFO)

Hiding the Wire Traffic
-----------------------

With ``DEBUG`` on, the TX and RX lines of every device can drown out everything
else. A filter by message type hides them and keeps all other messages (see
`Filter by Message Type`_):

.. testcode::

   from faultsmith.log import MessageFilter

   logging.getLogger("faultsmith").setLevel(logging.DEBUG)
   default_handler.setLevel(logging.DEBUG)

   wire_filter = MessageFilter(exclude={fmt.Tx, fmt.Rx})
   default_handler.addFilter(wire_filter)

   shouter_a.arm(480)  # its TX line is hidden

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... INFO    ChipSHOUTER(A)                state: idle → armed
   ... WARNING ChipSHOUTER(A)                SAFETY: HV armed (480 V)

Back to the Defaults
--------------------

Undo what you changed:

.. testcode::

   default_handler.removeFilter(debug_cs_a)
   default_handler.removeFilter(wire_filter)
   default_handler.setLevel(logging.INFO)
   logging.getLogger("faultsmith").setLevel(logging.INFO)
   logging.getLogger("faultsmith.drivers.tty").setLevel(logging.NOTSET)

.. testcode::
   :hide:

   _reset(console=True)

Customizing the Console
=======================

``default_handler`` is a :class:`~faultsmith.log.ConsoleHandler`: an ordinary
:class:`logging.StreamHandler` with a
:class:`~faultsmith.log.ConsoleFormatter`. To change how lines look, give it a
new formatter with different :class:`~faultsmith.log.ConsoleOpts`:

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Option
     - Effect
   * - ``colour``
     - ``True`` or ``False``: use colour codes. Default ``True``.
   * - ``width``
     - Console width in columns, or ``None`` (default) to resolve dynamically:
       ``COLUMNS`` environment variable first, then the terminal size of the
       handler's stream (or ``stdout`` when used without a
       :class:`~faultsmith.log.ConsoleHandler`), falling back to 96. Sets the
       length of dividers and the limit of the source column.
   * - ``ascii_only``
     - Use ``->``, ``-`` and ``...`` instead of ``→``, ``─`` and ``…``.
   * - ``elapsed_time``
     - Show milliseconds since the program started instead of the time of day.
   * - ``max_len``
     - Cut messages longer than this many characters (console only; files keep
       everything). Default ``None``, no limit.
   * - ``source_max_width``
     - Upper limit for the source column. Default 36. ``0`` means no limit.
   * - ``source_width``
     - Fixed width for the source column instead of a growing one.

.. testcode::

   from faultsmith.log import ConsoleFormatter, ConsoleOpts

   default_handler.setFormatter(
       ConsoleFormatter(ConsoleOpts(colour=False, width=88, elapsed_time=True, max_len=20))
   )
   log.info("a long message that will be cut")

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   +...ms INFO    sweep a long message that…

Give every handler its own formatter object. A ``ConsoleFormatter`` remembers
the width of its source column, and sharing one between two handlers mixes
their columns.

**Another stream.** The console stream is chosen once, when ``faultsmith`` is
imported. Code that replaces ``sys.stderr`` later, such as ``pytest``'s
``capsys``, does not redirect it. Point the handler somewhere else with
``default_handler.setStream(sys.stdout)``.

.. testcode::
   :hide:

   _reset(console=True)

Writing Log Files
=================

To save logs to disk, attach a standard :class:`logging.FileHandler` alongside
``default_handler``. Pair it with :class:`~faultsmith.log.TextFileFormatter` for
plain text or :class:`~faultsmith.log.JsonlFormatter` for machine-readable JSON
Lines. The ``default_handler`` printing to the console will not be affected by this.

In the following examples, ``run_dir`` is the :class:`~pathlib.Path` of the logging directory.

.. testcode::
   :hide:

   run_dir = Path(tempfile.mkdtemp()) / "run-1"
   run_dir.mkdir()
   _reset()

Everything Next to the Console
------------------------------

Attach the file handler to the **root logger**. Every record reaches the root
logger: FaultSmith's, your script's and the warnings of third-party libraries
such as ``pyserial``. A handler on the ``faultsmith`` logger would receive
FaultSmith's records only. No level changes, so the file receives what the
console shows:

.. testcode::

   from faultsmith.log import TextFileFormatter

   # 1. Configure a file handler and attach it to the root logger.
   file_handler = logging.FileHandler(run_dir / "run.log", encoding="utf-8")
   file_handler.setFormatter(TextFileFormatter())
   logging.getLogger().addHandler(file_handler)

   # 2. Run your devices and script as usual.
   shouter_a.arm(480)
   log.info("sweep started")

   # 3. Flush buffered records and read back the log file.
   file_handler.flush()
   print((run_dir / "run.log").read_text(encoding="utf-8"), end="")

.. testoutput::

   ... INFO     [MainThread] [ChipSHOUTER(A)] state: idle → armed
   ... WARNING  [MainThread] [ChipSHOUTER(A)] SAFETY: HV armed (480 V)
   ... INFO     [MainThread] [sweep] sweep started

Things to know about log files:

* **Encoding.** Pass ``encoding="utf-8"``. Without it, Windows may use an
  encoding that cannot store ``→`` or ``─``. If a tool needs pure ASCII, use
  ``TextFileFormatter(TextFileOpts(ascii_only=True))``.
* **Large runs.** :class:`logging.handlers.RotatingFileHandler` starts a new
  file when ``maxBytes`` is reached and keeps ``backupCount`` old ones
  (``run.log.1``, ``run.log.2``, …):
  ``RotatingFileHandler(run_dir / "run.log", maxBytes=10_000_000,
  backupCount=5, encoding="utf-8")``.
* **Closing handlers.** Python flushes and closes file handlers automatically
  when a script exits. In long-lived sessions such as Jupyter notebooks (or
  scripts that switch log files between runs), detach and close the handler
  yourself with ``logging.getLogger().removeHandler(file_handler)`` and
  ``file_handler.close()`` so the file is released and later runs do not keep
  writing to it (see `Jupyter Notebooks`_).

.. testcode::
   :hide:

   _reset()

``DEBUG`` in the File, ``INFO`` on the Console
----------------------------------------------

During a run, ``DEBUG`` records such as raw serial TX/RX traffic quickly crowd
the console, yet are often essential when investigating a failure afterwards.
Because logger levels and handler levels act as separate gates (see
`Changing Verbosity`_), you can capture ``DEBUG`` in a file while leaving the
console at ``INFO``: lower the ``faultsmith`` logger to ``DEBUG`` so those
records are created, and leave ``default_handler`` untouched at ``INFO``. A
newly created :class:`logging.FileHandler` defaults to ``NOTSET``, so it writes
every record that reaches it:

.. testcode::

   debug_handler = logging.FileHandler(run_dir / "debug.log", encoding="utf-8")
   debug_handler.setFormatter(TextFileFormatter())
   logging.getLogger().addHandler(debug_handler)

   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   shouter_a.arm(480)
   shouter_a.pulse()

   debug_handler.flush()
   print((run_dir / "debug.log").read_text(encoding="utf-8"), end="")

.. testoutput::

   ... DEBUG    [MainThread] [ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)] → TX  b'arm 480\r\n'
   ... INFO     [MainThread] [ChipSHOUTER(A)] state: idle → armed
   ... WARNING  [MainThread] [ChipSHOUTER(A)] SAFETY: HV armed (480 V)
   ... DEBUG    [MainThread] [ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)] → TX  b'pulse\r\n'
   ... DEBUG    [MainThread] [ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)] ← RX  b'OK\r\n'

Because a new file handler defaults to ``NOTSET`` and applies no level limit of
its own, it records everything the loggers emit. If you want the file to exclude
lower levels while the logger stays at ``DEBUG`` (for example, keeping only
``WARNING`` and above), set a threshold on the handler itself with
``debug_handler.setLevel(logging.WARNING)``.

.. testcode::
   :hide:

   _reset()

``DEBUG`` of All ChipSHOUTERs
-----------------------------

When debugging one kind of device in a multi-device setup, you can collect all
records from every instance of that device—including the low-level components
each instance owns, such as its serial driver—into a dedicated file while
leaving out unrelated devices and script messages.

To do this, lower the ``faultsmith`` logger to ``DEBUG``, attach the file
handler to the root logger, and add a :class:`~faultsmith.log.SourceFilter`
that matches the devices' source labels. Because an owned component inherits
its owner's label as a prefix (for example,
``ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)``), the glob pattern
``"*ChipSHOUTER(*"`` matches every ``ChipSHOUTER`` instance as well as every
component owned by one (see `Filter by Source Label`_ for the full pattern
rules):

.. testcode::

   from faultsmith.log import SourceFilter

   shouters_handler = logging.FileHandler(run_dir / "chipshouters.log", encoding="utf-8")
   shouters_handler.setFormatter(TextFileFormatter())
   # Every ChipSHOUTER, and the components it owns such as its TtyDriver.
   shouters_handler.addFilter(SourceFilter(include=["*ChipSHOUTER(*"]))
   logging.getLogger().addHandler(shouters_handler)
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   shouter_a.arm(480)
   shouter_b.arm(240)
   log.info("sweep started")  # not from a ChipSHOUTER: not in the file

   shouters_handler.flush()
   print((run_dir / "chipshouters.log").read_text(encoding="utf-8"), end="")

.. testoutput::

   ... DEBUG    [MainThread] [ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)] → TX  b'arm 480\r\n'
   ... INFO     [MainThread] [ChipSHOUTER(A)] state: idle → armed
   ... WARNING  [MainThread] [ChipSHOUTER(A)] SAFETY: HV armed (480 V)
   ... DEBUG    [MainThread] [ChipSHOUTER(B) > TtyDriver(/dev/ttyUSB1)] → TX  b'arm 240\r\n'
   ... INFO     [MainThread] [ChipSHOUTER(B)] state: idle → armed
   ... WARNING  [MainThread] [ChipSHOUTER(B)] SAFETY: HV armed (240 V)

Attaching the handler to the root logger and filtering by source label is
necessary because Python's logger tree follows **module names**, not device
ownership. A ``ChipSHOUTER`` logs through ``faultsmith.devices.chipshouter``,
whereas its ``TtyDriver`` logs through ``faultsmith.drivers.tty``. A handler
attached directly to ``faultsmith.devices.chipshouter`` would therefore never
see the driver's wire traffic.

.. testcode::
   :hide:

   _reset()

``DEBUG`` of One ChipSHOUTER
----------------------------

When several devices of the same type are running at once (here ``shouter_a``
and ``shouter_b``), you may want a log file dedicated to just one specific
instance. Attach an :class:`~faultsmith.log.InstanceFilter` to the file handler
and pass the device object itself.

:class:`~faultsmith.log.InstanceFilter` matches records by Python object
identity rather than by label text, so it does not depend on names or glob
patterns. By default, it also includes records from any components owned by
that object—such as ``shouter_a``'s ``TtyDriver``—while dropping records from
other devices and unrelated loggers (see `Filter by Object`_):

.. testcode::

   from faultsmith.log import InstanceFilter

   a_handler = logging.FileHandler(run_dir / "shouter_a.log", encoding="utf-8")
   a_handler.setFormatter(TextFileFormatter())
   # ChipSHOUTER A and the components it owns, nothing else.
   a_handler.addFilter(InstanceFilter(include=[shouter_a]))
   logging.getLogger().addHandler(a_handler)
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   shouter_a.arm(480)
   shouter_b.arm(240)

   a_handler.flush()
   print((run_dir / "shouter_a.log").read_text(encoding="utf-8"), end="")

.. testoutput::

   ... DEBUG    [MainThread] [ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0)] → TX  b'arm 480\r\n'
   ... INFO     [MainThread] [ChipSHOUTER(A)] state: idle → armed
   ... WARNING  [MainThread] [ChipSHOUTER(A)] SAFETY: HV armed (480 V)

If you prefer matching by source label instead of passing the device object,
``SourceFilter(include=["*ChipSHOUTER(A)*"])`` selects the same records. To
write a separate log file for each device, attach one filtered
:class:`logging.FileHandler` per device instance.

.. testcode::
   :hide:

   _reset()

Machine-Readable JSON Lines
---------------------------

Plain text logs are designed for humans to read. When you want to analyze logs
programmatically—for statistics, plots, or comparing runs—use
:class:`~faultsmith.log.JsonlFormatter` instead of
:class:`~faultsmith.log.TextFileFormatter`.

JSON Lines (``.jsonl``) stores one self-contained JSON object per line. Rather
than rendering FaultSmith's structured message objects (such as ``fmt.State``,
``fmt.Tx``, and ``fmt.Safety``) into formatted text,
:class:`~faultsmith.log.JsonlFormatter` preserves their typed fields directly in
JSON. The example below records both a device operation and a caught exception
(``log.exception(...)`` logs at ``ERROR`` and stores the formatted traceback),
then detaches and closes the file handler so all lines are flushed to disk:

.. testcode::

   import json

   from faultsmith.log import JsonlFormatter

   jsonl_handler = logging.FileHandler(run_dir / "run.jsonl", encoding="utf-8")
   jsonl_handler.setFormatter(JsonlFormatter())
   logging.getLogger().addHandler(jsonl_handler)
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   shouter_a.arm(480)
   try:
       1 / 0
   except ZeroDivisionError:
       log.exception("analysis failed")

   logging.getLogger().removeHandler(jsonl_handler)
   jsonl_handler.close()

Each line is a JSON object with the following fields (``exc`` is present only
when the record carries an exception traceback):

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - Field
     - Content
   * - ``ts``
     - Time as seconds since the epoch (a float). Convert it with
       ``datetime.fromtimestamp(record["ts"])``.
   * - ``level``
     - Level name, such as ``"INFO"``.
   * - ``logger``
     - Name of the stdlib logger, such as ``"faultsmith.devices.chipshouter"``.
   * - ``thread``
     - Name of the thread that logged.
   * - ``source``
     - The source label, such as ``"ChipSHOUTER(A)"``.
   * - ``type``
     - The message type: ``"Text"``, ``"Tx"``, ``"State"``, …
   * - ``data``
     - The content of the message. Its fields depend on ``type`` (see the table
       in `Message Types`_). Values that JSON cannot store, such as a
       :class:`~pathlib.Path` in a table, are written as strings.
   * - ``exc``
     - The traceback, only present if the record has one.
   * - ``stack``
     - The call stack, only present if logged with ``stack_info=True``.
   * - ``extra``
     - Your own fields, only present if the record has any.

To attach your own data to a record, pass ``extra=`` to any log call. The fields
are written to JSON Lines only; console and text file output do not change:

.. code-block:: python

   log.info("pulse done", extra={"volts": 480})
   # JSON Lines: {..., "data": {"message": "pulse done"}, "extra": {"volts": 480}}

Do not use the names of built-in record attributes, such as ``name`` or
``message``; :mod:`logging` raises a ``KeyError`` for them.

Because each line is an independent JSON document, you can stream and parse a
``.jsonl`` file line by line with :func:`json.loads` without loading the entire
file into memory. Dispatch on ``record["type"]`` to inspect structured payloads,
convert hexadecimal wire traffic back to ``bytes`` with
``bytes.fromhex(record["data"]["bytes_hex"])``, and check for ``"exc"`` when
inspecting logged exceptions:

.. testcode::

   with open(run_dir / "run.jsonl", encoding="utf-8") as jsonl_file:
       for line in jsonl_file:
           record = json.loads(line)
           if record["type"] == "Tx":
               print(record["source"], bytes.fromhex(record["data"]["bytes_hex"]))
           elif "exc" in record:
               print(record["source"], record["exc"].splitlines()[-1])
           else:
               print(record["level"], record["source"], record["type"], record["data"])

.. testoutput::

   ChipSHOUTER(A) > TtyDriver(/dev/ttyUSB0) b'arm 480\r\n'
   INFO ChipSHOUTER(A) State {'from': 'idle', 'to': 'armed'}
   WARNING ChipSHOUTER(A) Safety {'event': 'HV armed (480 V)'}
   sweep ZeroDivisionError: division by zero

.. testcode::
   :hide:

   _reset()

Filtering Records on a Handler
=======================================

Levels select records by importance. **Filters** select them by anything else.
A filter sits on a handler and decides for each record whether that handler
writes it. Other handlers are not affected: the console can hide wire traffic
while a file keeps it.

FaultSmith has four ready-made filters, which can be combined with ``|``, ``&``
and ``~``, and any function can be a filter as well.

Put filters on the **handler**, not on a logger. A filter on a logger only sees
the records logged on that logger itself, not those propagated from its child
loggers: a filter on ``faultsmith`` never sees what ``faultsmith.drivers.tty``
logs.

Filter by Level
------------------

A handler level is only a lower bound. :class:`~faultsmith.log.LevelFilter`
also sets an upper bound or picks exact levels:

* ``min_level``: keep this level and above.
* ``max_level``: keep this level and below.
* ``levels``: keep exactly these levels. Cannot be combined with the other two.

Both bounds are inclusive. This sends everything up to ``INFO`` to standard
output, and leaves warnings and errors to a second handler on standard error:

.. testcode::

   from faultsmith.log import LevelFilter

   to_stdout = logging.StreamHandler(sys.stdout)
   to_stdout.addFilter(LevelFilter(max_level=logging.INFO))

   to_stderr = logging.StreamHandler(sys.stderr)
   to_stderr.setLevel(logging.WARNING)

Filter by Message Type
-------------------------

:class:`~faultsmith.log.MessageFilter` keeps or drops records by their message
type (see `Message Types`_):

* ``include``: keep only these types.
* ``exclude``: drop these types. Applied after ``include``.

Plain string messages count as ``fmt.Text``. Types are matched like
``isinstance``, so a subclass of ``fmt.Tx`` counts as ``fmt.Tx``.

This writes a short overview file that contains only the section dividers:

.. testcode::

   from faultsmith.log import MessageFilter

   overview_handler = logging.FileHandler(run_dir / "overview.log", encoding="utf-8")
   overview_handler.setFormatter(TextFileFormatter())
   overview_handler.addFilter(MessageFilter(include={fmt.Divider}))
   logging.getLogger().addHandler(overview_handler)

   log.info(fmt.Divider("Sweep 1"))
   shouter_a.arm(480)
   log.info(fmt.Divider("Sweep 2"))
   shouter_b.arm(240)

   overview_handler.flush()
   print((run_dir / "overview.log").read_text(encoding="utf-8"), end="")

.. testoutput::

   ... INFO     [MainThread] [sweep] ── Sweep 1 ──
   ... INFO     [MainThread] [sweep] ── Sweep 2 ──

.. testcode::
   :hide:

   _reset()

Filter by Source Label
----------------------------

:class:`~faultsmith.log.SourceFilter` keeps or drops records by their source
label. It takes the same ``include`` and ``exclude`` arguments, with
:mod:`fnmatch` patterns: ``*`` matches any text, ``?`` one character. A pattern
must match the **whole** label:

.. list-table::
   :header-rows: 1
   :widths: 38 62

   * - Pattern
     - Matches
   * - ``"*ChipSHOUTER(A)"``
     - That instance only, whatever owns it.
   * - ``"*ChipSHOUTER(A)*"``
     - That instance and every component it owns (its ``TtyDriver``).
   * - ``"*ChipSHOUTER(*"``
     - Every ChipSHOUTER and the components they own.
   * - ``"*TtyDriver(*"``
     - Every ``TtyDriver``, whichever device owns it.
   * - ``"sweep"``, ``"serial*"``
     - Records from ordinary loggers, matched by logger name.

For example, ``SourceFilter(include=["*ChipSHOUTER(A)*"])`` keeps everything
from ChipSHOUTER A, including its wire traffic. `DEBUG of All ChipSHOUTERs`_
shows a complete example with a file handler.

Filter by Object
--------------------------

:class:`~faultsmith.log.InstanceFilter` selects by the device objects
themselves instead of their labels. It takes ``include`` and ``exclude`` like
the other filters, with objects instead of patterns. By default an object also
matches the components it owns; ``children=False`` matches only the records the
object logs itself.

For example, ``InstanceFilter(include=[shouter_a])`` keeps everything from
ChipSHOUTER A and its driver, without a pattern. `DEBUG of One ChipSHOUTER`_
shows a complete example with a file handler.

Which of the two to use:

* **InstanceFilter** when you have the object at hand. It does not depend on
  names or labels, so two devices with the same name or a renamed class cannot
  confuse it. It holds the objects only weakly, so it does not keep a device
  alive; once a device is gone, its records no longer match.
* **SourceFilter** to select by label: every device of a class
  (``"*TtyDriver(*"``), records from ordinary loggers (``"sweep"``), or devices
  that do not exist yet when the handler is set up.

.. testcode::
   :hide:

   _reset()

Combining Filters
-----------------

A handler can have several filters. It writes a record only if **all** of them
keep it. This keeps the records of ChipSHOUTER A, without its wire traffic:

.. testcode::

   handler = logging.StreamHandler(io.StringIO())
   handler.addFilter(InstanceFilter(include=[shouter_a]))
   handler.addFilter(MessageFilter(exclude={fmt.Tx, fmt.Rx}))

For "this *or* that", and to build one filter that you can add to several
handlers, combine the filters with operators:

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Operator
     - Keeps a record if
   * - ``a | b``
     - ``a`` **or** ``b`` keeps it.
   * - ``a & b``
     - ``a`` **and** ``b`` keep it.
   * - ``~a``
     - ``a`` drops it.

The result is a filter like any other. Parentheses group as in arithmetic, and
``&`` binds more tightly than ``|``:

.. testcode::

   # Safety events or anything at ERROR and above.
   alerts_filter = MessageFilter(include={fmt.Safety}) | LevelFilter(
       min_level=logging.ERROR
   )

   # ChipSHOUTER A, but without the DEBUG lines of its driver.
   a_quiet_driver = InstanceFilter(include=[shouter_a]) & ~(
       InstanceFilter(include=[shouter_a.tty])
       & LevelFilter(max_level=logging.DEBUG)
   )

   # A device and the script, nothing else.
   a_and_script = InstanceFilter(include=[shouter_a]) | SourceFilter(
       include=["sweep"]
   )

   # One filter, used by two handlers.
   console_alerts = logging.StreamHandler(io.StringIO())
   console_alerts.addFilter(alerts_filter)
   alerts_file = logging.FileHandler(run_dir / "alerts.log", encoding="utf-8")
   alerts_file.addFilter(alerts_filter)
   alerts_file.close()

   print(alerts_filter)

.. testoutput::

   MessageFilter(include={fmt.Safety}) | LevelFilter(min_level=logging.ERROR)

Printing a filter shows what it does, which helps to check what a handler's
``filters`` list contains.

For anything the ready-made filters cannot express, write a function. It
receives the record and returns ``True`` to keep it. ``record.levelno`` is the
level, ``record.msg`` the message object, and
:func:`~faultsmith.log.record_source` returns the source label. A function can
be one side of ``|`` or ``&`` as long as the other side is a FaultSmith filter.
To combine two functions, write one function with ``or`` and ``and``:

.. testcode::

   from faultsmith.log import record_source

   # Records of ChipSHOUTER A that mention arming.
   a_arming = logging.StreamHandler(io.StringIO())
   a_arming.addFilter(
       InstanceFilter(include=[shouter_a])
       & (lambda record: "arm" in record.getMessage())
   )

   # Records of the script, but only from worker threads.
   script_workers = logging.StreamHandler(io.StringIO())
   script_workers.addFilter(
       lambda record: record_source(record) == "sweep"
       and record.threadName != "MainThread"
   )

Third-Party Libraries
=====================

Libraries such as ``pyserial`` log through their own loggers (``serial``, …).
These have no level and inherit the root logger's ``WARNING``, so only their
warnings and errors appear.

Change the level of one library by its logger name:

.. testcode::

   logging.getLogger("serial").setLevel(logging.ERROR)   # quieter
   logging.getLogger("serial").setLevel(logging.DEBUG)   # everything, to debug it

Do not lower the root logger to ``DEBUG`` to debug FaultSmith. Every library
without a level of its own would start logging ``DEBUG``. Lower the
``faultsmith`` logger instead (see `Changing Verbosity`_).

.. testcode::
   :hide:

   _reset(console=True)

End-of-Run Summary
==================

After a long campaign, the warnings and errors are spread over thousands of
lines. :class:`~faultsmith.log.RunSummaryHandler` writes nothing while the run
goes on. It counts warnings, errors and critical messages per source label and,
at the end, logs them as one table.

Used as a context manager, it attaches itself to the ``faultsmith`` logger,
and logs the table when the block ends:

.. testcode::

   from faultsmith.log import RunSummaryHandler

   with RunSummaryHandler(title="Campaign Summary") as summary:
       shouter_a.arm(480)
       shouter_b.arm(600)
       shouter_b.arm(240)

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... INFO    ChipSHOUTER(A) state: idle → armed
   ... WARNING ChipSHOUTER(A) SAFETY: HV armed (480 V)
   ... ERROR   ChipSHOUTER(B) arm refused: 600 V is above the 500 V limit
   ... INFO    ChipSHOUTER(B) state: idle → armed
   ... WARNING ChipSHOUTER(B) SAFETY: HV armed (240 V)
   ... INFO    faultsmith     Campaign Summary
       Source          Warnings  Errors  Critical
       ──────────────  ────────  ──────  ────────
       ChipSHOUTER(B)  1         1       0
       ChipSHOUTER(A)  1         0       0

Sources with errors come first. The counts are also available as a dictionary:

.. doctest::

   >>> summary.counts()["ChipSHOUTER(B)"]
   {'WARNING': 1, 'ERROR': 1, 'CRITICAL': 0, 'total': 2}

Options:

* ``logger_name``: the logger to attach to. The default ``"faultsmith"`` counts
  FaultSmith only; ``""`` (the root logger) counts your script and third-party
  libraries as well.
* ``min_level``: the lowest level counted, default ``logging.WARNING``. Use
  ``logging.ERROR`` to count errors only.
* ``emit_on_exit=False``: do not log the table automatically. Call
  ``summary.emit_summary()`` (optionally with a logger) or
  ``summary.to_table()`` yourself.

Outside a ``with`` block, attach and remove it like any handler:

.. testcode::

   summary = RunSummaryHandler(min_level=logging.ERROR)
   logging.getLogger("faultsmith").addHandler(summary)
   shouter_b.arm(600)
   logging.getLogger("faultsmith").removeHandler(summary)

   print(summary.to_table())

.. testoutput::
   :options: +NORMALIZE_WHITESPACE

   ... ERROR   ChipSHOUTER(B) arm refused: 600 V is above the 500 V limit
   Run Summary
   Source          Warnings  Errors  Critical
   ──────────────  ────────  ──────  ────────
   ChipSHOUTER(B)  0         1       0

.. testcode::
   :hide:

   _reset()

Advanced Recipes
================

.. _logging-usage-device-state:

Filtering and Formatting by Device State
----------------------------------------

A source label only says *which* component logged. Every record also refers to
the component objects themselves, and through them to their current state.
:func:`~faultsmith.log.record_link_chain` returns one link per component, from
the outermost owner to the component that logged. Each link has a ``label``
and an ``obj``, the component instance.

This example writes wire traffic only while the device that owns the driver is
armed, and appends the voltage of the device to every line. A
:class:`~faultsmith.log.SourceFilter` cannot do this, because it only sees the
label. The demo ChipSHOUTER has two plain attributes, ``armed`` and ``volts``:

.. testcode::

   from faultsmith.log import record_link_chain


   def while_armed(record: logging.LogRecord) -> bool:
       """Keep a record only if a component in its owner chain is armed."""
       return any(
           getattr(link.obj, "armed", False) for link in record_link_chain(record)
       )


   class VoltsFormatter(TextFileFormatter):
       """Text-file lines followed by the voltage of every device that has one."""

       def format(self, record: logging.LogRecord) -> str:
           line = super().format(record)
           volts = [
               f"{link.label}: {link.obj.volts} V"
               for link in record_link_chain(record)
               if hasattr(link.obj, "volts")
           ]
           return f"{line}  <{', '.join(volts)}>" if volts else line


   hv_buffer = io.StringIO()  # use a FileHandler for a real file
   hv_handler = logging.StreamHandler(hv_buffer)
   hv_handler.setFormatter(VoltsFormatter())
   hv_handler.addFilter(while_armed)
   logging.getLogger().addHandler(hv_handler)
   logging.getLogger("faultsmith").setLevel(logging.DEBUG)

   shouter_c = ChipSHOUTER("/dev/ttyUSB2", name="C")
   shouter_c.pulse()  # dropped: not armed yet
   shouter_c.arm(480)
   shouter_c.pulse()
   shouter_c.disarm()
   shouter_c.pulse()  # dropped: disarmed again

   print(hv_buffer.getvalue(), end="")

.. testoutput::

   ... INFO     [MainThread] [ChipSHOUTER(C)] state: idle → armed  <ChipSHOUTER(C): 480 V>
   ... WARNING  [MainThread] [ChipSHOUTER(C)] SAFETY: HV armed (480 V)  <ChipSHOUTER(C): 480 V>
   ... DEBUG    [MainThread] [ChipSHOUTER(C) > TtyDriver(/dev/ttyUSB2)] → TX  b'pulse\r\n'  <ChipSHOUTER(C): 480 V>
   ... DEBUG    [MainThread] [ChipSHOUTER(C) > TtyDriver(/dev/ttyUSB2)] ← RX  b'OK\r\n'  <ChipSHOUTER(C): 480 V>
   ... INFO     [MainThread] [ChipSHOUTER(C)] state: armed → idle  <ChipSHOUTER(C): 480 V>
   ... DEBUG    [MainThread] [ChipSHOUTER(C) > TtyDriver(/dev/ttyUSB2)] → TX  b'disarm\r\n'  <ChipSHOUTER(C): 480 V>

The ``TX`` lines come from the ``TtyDriver``, which has no ``volts`` of its own.
The voltage comes from its owner, one link further up the chain. The ``arm``
command itself is missing: the device logs it before it sets ``armed``.

Rules for code that reads the objects:

* **Decide in a filter, describe in a formatter.** A filter on an ordinary
  handler runs in the thread that logs, so it sees the state at the moment of
  the call. A formatter behind a queue runs later and may see a newer state.
* **Expect missing attributes.** ``obj`` is ``None`` once the device has been
  deleted, because the record refers to it only weakly. A component of another
  class has other attributes. ``getattr(..., default)`` and ``hasattr`` handle
  both.
* **Read attributes, never call methods.** Do not call a method that talks to
  the hardware, such as ``read_voltage()``, from a filter or formatter. It may
  block, and if it logs, it logs again from inside the logging call.

.. testcode::
   :hide:

   _reset()

Jupyter Notebooks
=================

Inside a notebook, the console output appears below the cell (on
``sys.stdout``). Two things behave differently from scripts:

* **Re-running a cell adds a handler again.** Loggers live as long as the
  kernel. A cell that calls ``addHandler`` adds one more handler every time it
  runs, and each line appears once more. Give your handlers a name and replace
  the old handler with the same name:

  .. testcode::

     def replace_handler(logger: logging.Logger, handler: logging.Handler) -> None:
         """Attach handler, first removing an older handler with the same name."""
         for old in [h for h in logger.handlers if h.name == handler.name]:
             logger.removeHandler(old)
             old.close()
         logger.addHandler(handler)


     for _ in range(2):  # as if the cell ran twice
         file_handler = logging.FileHandler(run_dir / "notebook.log", encoding="utf-8")
         file_handler.set_name("notebook-file")
         replace_handler(logging.getLogger(), file_handler)

     print(sum(h.name == "notebook-file" for h in logging.getLogger().handlers))

  .. testoutput::

     1

* **Files stay open.** A file handler stays open until the kernel stops. Detach
  and close it when you are done (``logging.getLogger().removeHandler(handler)``
  and ``handler.close()``), or wrap the run in a ``try``/``finally`` block or
  context manager so the file is always released.

.. testcode::
   :hide:

   _reset()

Troubleshooting
===============

**I see no output at all.** Check that ``default_handler`` is still attached
(``default_handler in logging.getLogger("faultsmith").handlers``), that the
``faultsmith`` logger is not above the level you expect, and that
``FAULTSMITH_LOG_LEVEL`` is not set to a high level in your shell. Messages from
your own script need a handler of their own (see
`Logging from Your Own Script`_).

**DEBUG messages do not show.** Both the logger level and the handler level
must allow them (see `Changing Verbosity`_). ``FAULTSMITH_LOG_LEVEL=DEBUG``
opens both, but only if it is set before ``faultsmith`` is imported.

**Every line appears twice.** Two handlers on the path of the record write it,
usually ``default_handler`` on ``faultsmith`` and a console handler on the root
logger. In a notebook, the cell may have added the same handler twice
(see `Jupyter Notebooks`_).

**Warnings from pyserial are missing.** Third-party records only reach handlers
on the root logger. Add your handler there (see `Third-Party Libraries`_).

**My log file contains escape codes like ``\033[32m``.** A
``ConsoleFormatter`` is writing to the file. Use ``TextFileFormatter`` for
files. For a CI log that shows colour codes as text, set ``NO_COLOR=1``.

**Everything changed after calling logging.basicConfig().** ``basicConfig``,
and the module functions ``logging.info()`` and friends, put a console handler on
the root logger. FaultSmith's lines then appear twice, in two formats. Use named
loggers in your script (see `Logging from Your Own Script`_).

Quick Reference
===============

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Task
     - Code
   * - Show ``DEBUG`` on the console
     - ``logging.getLogger("faultsmith").setLevel(logging.DEBUG)`` and
       ``default_handler.setLevel(logging.DEBUG)``
   * - Set the console level without code changes
     - ``FAULTSMITH_LOG_LEVEL=DEBUG python sweep.py``
   * - Show ``DEBUG`` of one module
     - ``logging.getLogger("faultsmith.drivers.tty").setLevel(logging.DEBUG)``
       and ``default_handler.setLevel(logging.DEBUG)``
   * - Show ``DEBUG`` of one device
     - As for ``DEBUG`` on the console, plus
       ``default_handler.addFilter(LevelFilter(min_level=logging.INFO) |
       InstanceFilter(include=[shouter_a]))``
   * - Show only warnings and errors
     - ``logging.getLogger("faultsmith").setLevel(logging.WARNING)``
   * - Silence FaultSmith's console
     - ``logging.getLogger("faultsmith").removeHandler(default_handler)``
   * - Hide wire traffic on the console
     - ``default_handler.addFilter(MessageFilter(exclude={fmt.Tx, fmt.Rx}))``
   * - Log from your script
     - ``log = logging.getLogger("sweep")``, ``log.setLevel(logging.INFO)``,
       ``log.addHandler(default_handler)``
   * - Write a text log
     - ``FileHandler(path, encoding="utf-8")`` with ``TextFileFormatter()``
       on the root logger
   * - Write JSON Lines
     - ``FileHandler(path, encoding="utf-8")`` with ``JsonlFormatter()`` on
       the root logger
   * - One file per device
     - A file handler on the root logger with
       ``InstanceFilter(include=[shouter_a])`` or
       ``SourceFilter(include=["*ChipSHOUTER(A)*"])``
   * - Quiet a library
     - ``logging.getLogger("serial").setLevel(logging.ERROR)``
   * - Summary of warnings and errors
     - ``with RunSummaryHandler(): ...``

The API reference of :mod:`faultsmith.log` lists every class and option.
