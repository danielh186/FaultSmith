.. _device-driver-guidelines:

===========================
Device & Driver Guidelines
===========================

This guide defines the architectural conventions for implementing hardware
devices (:mod:`faultsmith.devices`) and low-level drivers
(:mod:`faultsmith.drivers`) in FaultSmith. For Python formatting, typing,
docstring, and suppression rules, see :ref:`coding-standards`.

Package Layering
================

FaultSmith separates shared core primitives, reusable drivers, and concrete
devices into three layers:

* :mod:`faultsmith.core` — Shared exceptions (:class:`~faultsmith.core.DeviceError`,
  :class:`~faultsmith.core.NotConnectedError`), error attribution
  (:func:`~faultsmith.core.tag_error`, :func:`~faultsmith.core.error_origin`),
  and decorators (:func:`~faultsmith.core.requires_connection`,
  :func:`~faultsmith.core.tag_errors`). Both devices and drivers import from
  ``faultsmith.core``.
* :mod:`faultsmith.drivers` — Reusable transports, protocols, discovery
  utilities, and power switches (for example
  :class:`~faultsmith.drivers.misc.usb_utils.USBPort`,
  :class:`~faultsmith.drivers.power.power_switch.PowerSwitch`,
  :class:`~faultsmith.drivers.power.usb_power.USBPower`). **Drivers must never import**
  :mod:`faultsmith.devices`.
* :mod:`faultsmith.devices` — Concrete hardware controllers subclassing
  :class:`~faultsmith.devices.abstract.Device` (or
  :class:`~faultsmith.devices.abstract.scpi_device.SCPIDevice` for SCPI
  instruments — see :ref:`scpi-guide`), plus optional capability mixins such as
  :class:`~faultsmith.devices.abstract.Resettable`, and composing drivers.

Standard Attribute & Property Conventions
=========================================

Use consistent names across all devices and drivers so callers and campaign
scripts can work with different hardware uniformly:

.. list-table::
   :header-rows: 1
   :widths: 22 20 18 40

   * - Concern
     - Name
     - Type
     - Convention
   * - Identity & logging
     - ``_logger``, ``id``, ``label``
     - :class:`~faultsmith.log.SourceLogger`, ``str``, ``str | None``
     - Every device and driver binds its logger to ``self._logger``.
       :class:`~faultsmith.devices.abstract.Device` subclasses manage the logger
       label via mutable ``id``/``label`` properties. Standalone drivers call
       :func:`~faultsmith.log.get_logger` directly, which automatically links
       them to any owning device on the call stack.
   * - Power control
     - ``power``
     - :class:`~faultsmith.drivers.power.power_switch.PowerSwitch` ``| None``
     - Uniform across all devices (``device.power.power_off()``,
       ``device.power.is_powered``). Wrap in
       :class:`~faultsmith.drivers.power.power_switch.GuardedPowerSwitch` when shutdown or
       startup requires safety steps (such as disarming before cutting power).
       Defaults to ``None`` when no controllable switch is attached.
   * - Physical USB port
     - ``usb_port``
     - :class:`~faultsmith.drivers.misc.usb_utils.USBPort`
     - Read-only. Prefer ``usb_port`` over bare ``port`` so it never collides
       with TCP ``port: int`` or serial TTY paths.
   * - Serial / TTY
     - ``tty``, ``baudrate``
     - ``str | None``, ``int``
     - Re-query ``self.usb_port.tty()`` during ``connect()`` instead of
       caching a stale ``/dev/tty*`` path across power cycles.
   * - Network endpoints
     - ``host``, ``port``
     - ``str``, ``int``
     - Read-only connection target parameters passed to ``__init__``.
   * - Boolean state
     - ``is_*``
     - ``bool`` (or ``bool | None``)
     - Always **read-only**: ``is_connected``, ``is_powered``, ``is_armed``,
       ``is_homed``, ``is_busy``. Mutate state through explicit methods
       (``connect()``, ``power_off()``, ``arm()``), never property setters.
   * - Hardware constants
     - ``VENDOR_ID``, ``PRODUCT_ID``, ``DEFAULT_BAUDRATE``, ``DEFAULT_PORT``
     - ``ClassVar[...]``
     - Class-level defaults enabling zero-argument auto-discovery (for example
       ``MyDevice()`` via :meth:`~faultsmith.drivers.misc.usb_utils.USBPort.find`).
   * - Hardware limits
     - ``capabilities``
     - frozen ``dataclass``
     - Static or queried bounds and supported features (voltage limits, stage
       travel bounds, trigger modes).
   * - Vendor handles
     - ``_client``, ``_lib``, ``_serial``, ``_proc``
     - private
     - Keep third-party SDK objects, ctypes DLL handles, sockets, and
       subprocesses private so callers depend only on FaultSmith's public API.

Lifecycle & Constructor Rules
=============================

* **Parameter-free lifecycle**: :meth:`~faultsmith.devices.abstract.Device.connect`
  and :meth:`~faultsmith.devices.abstract.Device.disconnect` take no arguments.
  Pass all connection targets, timeouts, and optional collaborators to
  ``__init__`` so ``with device:`` and ``device.connect()`` behave identically.
* **Keyword-only optional parameters**: Place optional dependencies and tuning
  knobs after ``*`` (for example
  ``*, serial: str | None = None, power: PowerSwitch | None = None, timeout: float = 10.0, label: str | None = None``).
* **No hidden hardware I/O in ``__init__``**: Validate arguments, initialize
  ``self._logger``, and wire up child drivers without talking to hardware. The
  one accepted exception is opt-in USB discovery (``USBPort.find(...)`` when
  the caller omits ``usb_port``). Drivers that depend on external tools or
  optional hardware capabilities (such as :class:`~faultsmith.drivers.power.usb_power.USBPower`)
  should expose an explicit ``is_available()`` probe.
* **Composition over mixin inheritance**: Compose drivers (``self.power``,
  ``self._serial``) rather than inheriting multiple driver mixins. Use
  :class:`~faultsmith.drivers.power.power_switch.GuardedPowerSwitch` to enforce custom
  ``power_off()`` / ``power_on()`` safety sequences while preserving the
  uniform ``device.power`` API, and implement
  :class:`~faultsmith.devices.abstract.Resettable` when a device coordinates
  ``disconnect()`` → ``power.power_cycle()`` → ``connect()``.

Logging
=======

See :ref:`logging-usage` for the full logging API. When writing devices and
drivers, follow these rules:

1. **Initialize ``self._logger`` first**: For devices, logger instantiation is handled
   by the abstract :class:`~faultsmith.devices.abstract.Device` parent class.
   Simply call ``super().__init__(id=..., label=...)``.
   For drivers (which do not inherit from ``Device``), create the logger
   directly via ``self._logger = get_logger(self, instance_id=..., label=...)``
   using :func:`~faultsmith.log.get_logger`.
   In both cases, initialize ``self._logger`` **before** constructing any child
   components (ideally very early within ``__init__``). This is required, so that
   child component loggers properly pick up the owner chain
   (for example ``ChipShouter(left) > USBPower(3-1.4)``).
2. **Never use ``print()`` or the root logger**: Ruff enforces ``T20``,
   ``LOG``, and ``G``. Always log through ``self._logger`` using lazy ``%s``
   formatting (``self._logger.debug("Running %s", cmd)``).
3. **Use structured messages when they fit**: Emit
   :class:`~faultsmith.log.fmt.Tx` / :class:`~faultsmith.log.fmt.Rx` for wire
   traffic, :class:`~faultsmith.log.fmt.State` for state transitions, and
   :class:`~faultsmith.log.fmt.Safety` for safety-critical events (such as HV
   arming or thermal trips).
4. **Log or raise, not both**: Log normal operations, wire traffic, and
   recovery steps, but do not log an exception right before raising it—let the
   caller decide how to report fatal errors.

Error Handling
==============

FaultSmith uses **explicit, non-wrapping error attribution** rather than
catching and re-wrapping every exception:

* **Keep original exception types**: Programming bugs (``TypeError``,
  ``AttributeError``), invalid arguments (``ValueError``), and standard I/O
  errors (``TimeoutError``, ``OSError``) propagate unchanged so callers can
  handle them specifically.
* **Exception guidelines**:

  * ``ValueError`` — Invalid caller arguments (out-of-range voltage, negative
    delay, malformed port name).
  * :class:`~faultsmith.core.NotConnectedError` — Calling a hardware operation
    before ``connect()``. Subclasses ``RuntimeError`` (not ``OSError``) because
    it is a caller precondition error, not an I/O fault.
  * :class:`~faultsmith.core.DeviceError` — Raised explicitly by device code
    when hardware misbehaves (readback mismatch, unexpected reply, fault flag).
    Chain low-level causes with ``raise DeviceError(self, ...) from err``.
  * **Driver-specific I/O errors** (such as
    :class:`~faultsmith.drivers.power.power_switch.PowerControlError`) — Subclass ``OSError``
    for backend or transport failures and preserve the underlying cause via
    ``from err``.

* **Choosing a guard decorator** (from :mod:`faultsmith.core`):

  * :func:`~faultsmith.core.requires_connection` — Use on connected hardware
    I/O methods and properties. Checks ``self.is_connected``, raises
    :class:`~faultsmith.core.NotConnectedError` when disconnected, and tags
    escaping exceptions with ``self`` via :func:`~faultsmith.core.tag_error`.
  * :func:`~faultsmith.core.tag_errors` — Use on hardware-facing lifecycle
    methods (``connect()``, ``disconnect()``) and standalone driver methods
    (``USBPower.power_on()``) that do not require an active connection.
  * **No decorator** — Pure in-memory properties and helpers (``id``,
    ``label``, ``is_connected``, ``timeout``, ``usb_port``).

* **Never silently no-op**: If hardware or a required tool (such as ``uhubctl``)
  is unavailable or reports an error, raise a clear domain exception instead of
  logging a warning and returning ``None``.

Retries & Recovery
==================

Hardware recovery (such as cooling down and resetting an overheated fault
injector) is an opt-in capability provided by the
:class:`~faultsmith.devices.abstract.device_mixins.Recoverable` mixin and the
:func:`~faultsmith.devices.abstract.device_mixins.recoverable` decorator.
Recovery is **explicit, bounded, and visible**:

* **Opt-in mixin + explicit per method (never class-wide auto-wrapping)**:
  Only devices that support recovery inherit from ``Recoverable`` and implement
  :meth:`~faultsmith.devices.abstract.device_mixins.Recoverable._recover`.
  Decorate only the specific I/O methods and property setters that can safely
  be repeated with ``@recoverable``. Always place ``@recoverable`` **outside**
  ``@requires_connection`` so :class:`~faultsmith.core.NotConnectedError` is
  never treated as a hardware fault. Calling ``@recoverable`` on a class that
  does not inherit ``Recoverable`` raises ``TypeError``.
* **Filter strictly to transient hardware errors**: Only exceptions matching
  :attr:`~faultsmith.devices.abstract.device_mixins.Recoverable.recoverable_errors`
  (default ``(OSError, DeviceError)``) trigger recovery, and an error
  originating from a *different* :class:`~faultsmith.devices.abstract.Device`
  is never recovered (errors attributed to standalone drivers remain
  recoverable). ``ValueError``, ``TypeError``, ``AttributeError``, and
  :class:`~faultsmith.core.NotConnectedError` propagate immediately.
* **Restore exact pre-fault state transparently**: Because ``@recoverable``
  retries and returns normally to the caller, ``_recover()`` **must** restore
  the exact hardware configuration and state the device had before the fault
  (for example voltage, pulse width, trigger mode, and armed state). If an
  operation cannot be retried without leaving the hardware in an identical
  state, do **not** decorate it with ``@recoverable``.
* **No nested retry amplification or recursion**: ``@recoverable`` tracks
  re-entrancy so nested ``@recoverable`` calls recover only at the outermost
  level, and state-restoring calls made from inside ``_recover()`` execute
  without starting inner retry loops. Re-entrancy is tracked per device
  instance, not per thread, so never use one ``Recoverable`` device instance
  from several threads at once.
* **Bounded attempts, logged transitions, preserved exception**: Configure the
  cap via
  :attr:`~faultsmith.devices.abstract.device_mixins.Recoverable.max_recovery_attempts`
  (default ``3``). Each failed operation and failed recovery attempt is logged
  at ``WARNING``, and a successful recovery is logged at ``INFO``, through
  ``self._logger``. When all attempts are exhausted, the last exception is
  re-raised unchanged with a ``gave up after N recovery attempts`` traceback
  note. A non-recoverable error raised during recovery (for example a lookup
  failure after a power cycle) propagates immediately, with the original fault
  chained as its ``__context__`` and named in a traceback note.

.. code-block:: python

    from typing import override

    from faultsmith.devices.abstract import (
        Device,
        Recoverable,
        recoverable,
        requires_connection,
    )


    class MyFaultInjector(Device, Recoverable):
        _target_voltage: int = 0

        @property
        def voltage(self) -> int:
            return self._target_voltage

        @voltage.setter
        @recoverable
        @requires_connection
        def voltage(self, value: int) -> None:
            if not 0 <= value <= 500:
                raise ValueError(f"{value} V outside 0..500 V")  # never retried
            self._target_voltage = value
            self._write_voltage(value)  # OSError / DeviceError -> _recover()

        @override
        def _recover(self, error: Exception) -> None:
            self._logger.warning("Resetting hardware after %s", error)
            self.connect()
            self.voltage = self._target_voltage  # runs directly, no recursion

Timeouts & Polling
==================

* **Every blocking operation needs a timeout**: Subprocess calls
  (``subprocess.run(..., timeout=self._timeout)``), serial reads/writes, socket
  operations, and hardware polling loops must never block indefinitely.
* **Validate upfront**: Reject non-finite or non-positive timeouts
  (``if not math.isfinite(timeout) or timeout <= 0: raise ValueError(...)``),
  and reject negative or non-finite delays (``delay < 0``).
* **Use ``time.monotonic()`` for deadlines**: Never compute deadlines with
  ``time.time()``, which can jump backwards or forwards on clock adjustments:

  .. code-block:: python

      import time
      from collections.abc import Callable


      def wait_until_ready(
          check: Callable[[], bool], *, timeout: float, poll: float = 0.05
      ) -> None:
          deadline = time.monotonic() + timeout
          while time.monotonic() < deadline:
              if check():
                  return
              time.sleep(poll)
          if not check():
              raise TimeoutError(f"Hardware did not become ready within {timeout}s.")

* **Translate or propagate timeouts cleanly**: Either let ``TimeoutError``
  propagate (attributed by ``@requires_connection`` / ``@tag_errors``) or chain
  ``subprocess.TimeoutExpired`` into a driver exception with ``from err``.

Testing Expectations
====================

* **Separate pure logic from I/O**: Extract parsers, frame codecs, and state
  machines into pure functions so they are 100% deterministically unit-tested
  without hardware or subprocesses.
* **Use contract tests for interfaces**: Every abstract driver/device interface
  should have a reusable pytest contract class under ``tests/contracts/`` (for
  example ``PowerSwitchContractTests``) that concrete implementations inherit
  in their unit test suites.
* **Isolate HIL tests**: Place physical hardware tests under ``tests/hil/``,
  skip cleanly when unconfigured in ``.hil.toml`` / ``FAULTSMITH_HIL_*``, gate
  disruptive actions (such as USB power cycling or HV pulsing) behind explicit
  opt-in flags, and always restore a safe hardware state in a ``try/finally``
  block.
