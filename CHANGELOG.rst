=========
Changelog
=========

Unreleased
==========

* Re-initialized repository foundation, packaging, CI, documentation scaffold,
  and test harness on Python 3.12+.
* Added OpenOCD target debugging in ``faultsmith.drivers.debugging``.
* Added SQLite experiment logging in ``faultsmith.drivers.logging``.
* Added C sources for the target side of the PacketSerial protocol in
  ``faultsmith.firmware``.

Breaking changes to experiment logging
--------------------------------------

Compared with the SQLite logger before the re-initialization:

* ``extend_existing_db`` and ``overwrite_existing_db`` booleans are replaced by
  ``existing_db: ExistingDBPolicy`` (``AUTO_INCREMENT``, ``EXTEND``,
  ``OVERWRITE``, ``FAIL``).
* Passing ``DefaultGlitchData`` (or any abstract subclass) directly as
  ``glitch_model`` now raises ``TypeError``.
* Foreign keys are enforced (``PRAGMA foreign_keys=ON``), so unregistered
  non-``None`` ``result`` values raise ``sqlalchemy.exc.IntegrityError``.
* ``add_data()`` raises on database errors (after lock retries) instead of
  printing and returning ``None``.
* Structured logging via ``faultsmith.log`` replaces ``print()`` output.
* ``close()`` disposes the engine and marks the logger closed; subsequent
  operations raise ``RuntimeError``.
* ``engine`` and ``session`` are no longer exposed as public attributes; use
  ``get_metadata()``, ``get_categories()``, and ``get_data()``, or open
  ``db_path`` directly for external queries.

Breaking changes to target debugging
------------------------------------

Compared with the drivers before the re-initialization:

* The GDB/MI driver ``GdbMi`` is not included.
* ``OpenOCD(openocd_cmd=...)`` is replaced by ``OpenOCD(server=OpenOCDServer(args))``.
  Shell command strings are not supported; use ``executable`` and ``env``.
* A started server has its GDB and telnet ports disabled unless ``gdb_port`` or
  ``telnet_port`` is given.
* Failed commands raise ``DebugError`` (an ``OSError``) instead of passing
  silently or raising ``RuntimeError``. A timeout also closes the connection.
* ``send_command`` takes ``timeout`` in seconds instead of ``timeout_ms``, and
  ``wait_for_halt`` takes seconds too.
* ``reset_detection_enabled`` and ``reset_detected`` are replaced by
  ``clear_reset()`` and ``check_reset()``, which raises if the target cannot be
  queried. Resets that OpenOCD itself performs are not reported.
* ``auto_polling_enabled``, ``lock`` and ``poll()`` are removed.
* ``get_state()`` returns a ``TargetState``, and ``is_halted`` is a property.
* ``set_breakpoint`` takes ``hardware`` and ``length`` as keywords only.
* ``read_memory`` and ``write_memory`` take ``width`` as a keyword only, and
  ``write_memory`` accepts bytes-like data only (see also ``write_word``).
* ``program_flash`` verifies the image unless ``verify=False``; raw binaries are
  compared with the new ``verify_flash``.
* ``program_flash`` requires ``address`` for raw binaries and rejects it for
  other images.
* OpenOCD 0.12 or newer is required.
