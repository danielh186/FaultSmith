.. _logging-index:

=======
Logging
=======

FaultSmith logs through Python's standard :mod:`logging` module. Every device
and driver instance labels its messages with its name, such as
``ChipSHOUTER(A)``, and messages like state changes or wire traffic are
logged as typed objects that display well on the console, in text files and in
JSON Lines. Out of the box, ``INFO`` and above are printed to the console;
nothing has to be set up. The environment variable ``FAULTSMITH_LOG_LEVEL``
can be used to overwrite the default level, for example to ``DEBUG``.

Which page to read:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Page
     - Read it if you …
   * - :ref:`python-logging`
     - have not configured Python's ``logging`` module before. Explains loggers,
       levels, handlers, formatters, filters and propagation.
   * - :ref:`logging-usage`
     - use FaultSmith in scripts or notebooks and want to control the output:
       verbosity, log files, JSON Lines, filters, routing and summaries.

.. toctree::
   :maxdepth: 2

   python-logging
   usage
