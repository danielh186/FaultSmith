# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Background thread that owns the controller, independent of any toolkit.

The GUI submits :data:`Task` objects and receives :data:`Event` objects. Only
the worker thread reads from the serial port. The real-time methods
(:meth:`ControllerWorker.emergency_stop`,
:meth:`~ControllerWorker.feed_hold` and :meth:`~ControllerWorker.resume`)
write a single byte from the calling thread, so they also work while the worker
waits for a reply.
"""

from __future__ import annotations

__doc_title__ = "Controller Worker"

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import assert_never

from faultsmith.devices.grblhal_controller import GrblHalController
from faultsmith.drivers.positioning import Point3D

#: Seconds between status polls while connected.
POLL_INTERVAL: float = 0.15

#: Seconds the firmware needs to restart after a soft reset.
RESET_SETTLE: float = 1.0

#: Timeout for a homing cycle started from the GUI.
HOMING_TIMEOUT: float = 90.0

#: Timeout for a command typed into the console.
CONSOLE_TIMEOUT: float = 30.0

#: Optional per-axis values; ``None`` leaves an axis unchanged.
type Axes = tuple[float | None, float | None, float | None]


# ---------------------------------------------------------------------------- #
#                                    Tasks                                     #
# ---------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Connect:
    """Open the connection on ``port``."""

    #: Serial device path or USB serial ID.
    port: str


@dataclass(frozen=True)
class Disconnect:
    """Close the connection."""


@dataclass(frozen=True)
class Move:
    """Queue a move without waiting for it to finish."""

    #: Target coordinates or offsets in mm.
    position: Axes

    #: Whether ``position`` is absolute rather than relative.
    absolute: bool = True

    #: Whether ``position`` is in machine coordinates.
    machine: bool = False


@dataclass(frozen=True)
class Home:
    """Run a homing cycle."""

    #: Axis letters, or ``None`` for all axes.
    axes: str | None = None


@dataclass(frozen=True)
class Unlock:
    """Clear an alarm with ``$X``."""


@dataclass(frozen=True)
class SelectWcs:
    """Activate a work coordinate system."""

    #: Coordinate system index (``1`` = ``G54``).
    index: int


@dataclass(frozen=True)
class SetWorkPosition:
    """Touch off so the current location reads as ``position``."""

    #: Desired work coordinates.
    position: Axes


@dataclass(frozen=True)
class SetWorkOffset:
    """Write the offset of the active work coordinate system."""

    #: Offset in machine coordinates.
    offset: Axes


@dataclass(frozen=True)
class SendGcode:
    """Send a raw command line."""

    #: G-code or ``$`` command.
    command: str


#: Any request the worker accepts.
type Task = (
    Connect
    | Disconnect
    | Move
    | Home
    | Unlock
    | SelectWcs
    | SetWorkPosition
    | SetWorkOffset
    | SendGcode
)


# ---------------------------------------------------------------------------- #
#                                    Events                                    #
# ---------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Connected:
    """The connection is open."""

    #: Port that was opened.
    port: str


@dataclass(frozen=True)
class Disconnected:
    """The connection is closed."""


@dataclass(frozen=True)
class Status:
    """Result of one status poll."""

    #: GRBL state name, such as ``"Idle"``.
    state: str

    #: Machine position, if reported.
    mpos: Point3D | None

    #: Current feedrate in mm/min.
    feedrate: float

    #: Current spindle speed in RPM.
    spindle: float


@dataclass(frozen=True)
class Offsets:
    """Active work coordinate system and its offset."""

    #: Coordinate system index (``1`` = ``G54``).
    wcs: int

    #: Offset in machine coordinates.
    wco: Point3D


@dataclass(frozen=True)
class GcodeReply:
    """Reply lines of a console command."""

    #: Lines received before ``ok``.
    lines: tuple[str, ...]


@dataclass(frozen=True)
class TaskDone:
    """A submitted task has left the worker."""

    #: The finished task.
    task: Task

    #: Failure description, or ``None`` on success.
    error: str | None = None

    #: Whether an emergency stop discarded the task before it ran.
    discarded: bool = False


@dataclass(frozen=True)
class PollFailed:
    """Status polling started to fail; reported once until it recovers."""

    #: Failure description.
    error: str


#: Any notification the worker sends.
type Event = (
    Connected | Disconnected | Status | Offsets | GcodeReply | TaskDone | PollFailed
)


# ---------------------------------------------------------------------------- #
#                                    Worker                                    #
# ---------------------------------------------------------------------------- #


class ControllerWorker(threading.Thread):
    """Run controller tasks and status polls on a background thread."""

    #: Notifications for the GUI, in the order they happened.
    events: queue.Queue[Event]

    #: Pending tasks with the stop generation they were submitted in. ``None``
    #: ends the thread.
    _tasks: queue.Queue[tuple[int, Task] | None]

    #: Creates a controller for a port.
    _factory: Callable[[str], GrblHalController]

    #: Connected controller, or ``None``.
    _controller: GrblHalController | None

    #: Number of emergency stops so far; older tasks are discarded.
    _generation: int

    #: Set by :meth:`emergency_stop` until the worker has resynchronized.
    _stopped: threading.Event

    #: Whether the cached offsets must be read again once the stage rests.
    _offsets_stale: bool

    #: Whether the last poll failure has already been reported.
    _poll_failing: bool

    #: Monotonic time of the last status poll.
    _last_poll: float

    def __init__(
        self,
        factory: Callable[[str], GrblHalController] = GrblHalController,
        *,
        poll_interval: float = POLL_INTERVAL,
        reset_settle: float = RESET_SETTLE,
    ) -> None:
        """Initialize the worker without starting it.

        Args:
            factory: Creates a controller for a port.
            poll_interval: Seconds between status polls.
            reset_settle: Seconds to wait after an emergency stop before the
                next exchange with the controller.
        """
        super().__init__(daemon=True)
        self.events = queue.Queue()
        self._tasks = queue.Queue()
        self._factory = factory
        self._poll_interval = poll_interval
        self._reset_settle = reset_settle
        self._controller = None
        self._generation = 0
        self._stopped = threading.Event()
        self._offsets_stale = False
        self._poll_failing = False
        self._last_poll = 0.0

    # ------------------------------------------------------------------------ #
    #                        Called from the GUI thread                        #
    # ------------------------------------------------------------------------ #

    def submit(self, task: Task) -> None:
        """Queue ``task`` for execution.

        Args:
            task: Request to execute.
        """
        self._tasks.put((self._generation, task))

    def shutdown(self, timeout: float = 1.0) -> None:
        """Disconnect after the queued tasks and stop the thread.

        Motion already sent to the controller keeps running.

        Args:
            timeout: Seconds to wait for the thread to end.
        """
        self.submit(Disconnect())
        self._tasks.put(None)
        if self.is_alive():
            self.join(timeout)

    def emergency_stop(self) -> None:
        """Soft-reset the controller and discard all queued tasks.

        Work coordinate offsets are kept.
        """
        controller = self._controller
        if controller is None:
            return
        self._generation += 1
        self._stopped.set()
        controller.send_realtime(b"\x18")

    def feed_hold(self) -> None:
        """Pause motion."""
        if (controller := self._controller) is not None:
            controller.feed_hold()

    def resume(self) -> None:
        """Resume paused motion."""
        if (controller := self._controller) is not None:
            controller.resume()

    # ------------------------------------------------------------------------ #
    #                              Worker thread                               #
    # ------------------------------------------------------------------------ #

    def run(self) -> None:
        """Process tasks and poll until :meth:`shutdown` is called."""
        while self.step(timeout=0.05):
            pass

    def step(self, timeout: float = 0.0) -> bool:
        """Run one loop iteration: the next task, or else a due status poll.

        Args:
            timeout: Seconds to wait for a task.

        Returns:
            ``False`` once the thread should end.
        """
        self._resynchronize()
        try:
            item = self._tasks.get(block=timeout > 0, timeout=timeout or None)
        except queue.Empty:
            if time.monotonic() - self._last_poll >= self._poll_interval:
                self._poll()
                self._last_poll = time.monotonic()
            return True

        if item is None:
            return False
        generation, task = item
        if generation != self._generation and not isinstance(task, Disconnect):
            self.events.put(TaskDone(task, discarded=True))
            return True

        # A stop may have arrived while waiting for the task.
        self._resynchronize()
        try:
            self._execute(task)
        except Exception as err:  # the thread must survive any device fault
            self.events.put(TaskDone(task, error=str(err)))
            if _is_link_failure(err):
                self._drop_connection()
        else:
            self.events.put(TaskDone(task))
        return True

    def _execute(self, task: Task) -> None:
        """Execute one task on the controller.

        Args:
            task: Request to execute.
        """
        if isinstance(task, Connect):
            self._connect(task.port)
            return
        if isinstance(task, Disconnect):
            self._drop_connection()
            return

        controller = self._controller
        if controller is None:
            raise RuntimeError("Not connected.")

        match task:
            case Move():
                self._move(controller, task)
            case Home():
                controller.home(task.axes, timeout=HOMING_TIMEOUT)
            case Unlock():
                controller.unlock_alarm()
            case SelectWcs():
                controller.active_coordinate_system = task.index
                self._read_offsets(controller)
            case SetWorkPosition():
                controller.set_wpos(task.position)
                self._read_offsets(controller)
            case SetWorkOffset():
                controller.set_wco(task.offset)
                self._read_offsets(controller)
            case SendGcode():
                # The command may change offsets, also when it fails halfway.
                self._offsets_stale = True
                lines = controller.send_gcode(task.command, timeout=CONSOLE_TIMEOUT)
                self.events.put(GcodeReply(tuple(lines)))
            case _:
                assert_never(task)

    def _connect(self, port: str) -> None:
        """Open a connection and read the active offsets.

        Args:
            port: Serial device path or USB serial ID.
        """
        self._drop_connection()
        controller = self._factory(port)
        controller.connect()
        try:
            self._read_offsets(controller)
        except Exception:
            controller.disconnect()
            raise
        self._controller = controller
        self._poll_failing = False
        self.events.put(Connected(port))

    def _drop_connection(self) -> None:
        """Disconnect, if connected, and report it."""
        controller, self._controller = self._controller, None
        if controller is None:
            return
        try:
            controller.disconnect()
        finally:
            self.events.put(Disconnected())

    @staticmethod
    def _move(controller: GrblHalController, task: Move) -> None:
        """Queue a move in work or machine coordinates.

        Args:
            controller: Connected controller.
            task: Move to queue.
        """
        if not task.machine:
            controller.move(task.position, absolute=task.absolute, blocking=False)
            return

        previous = controller.active_coordinate_system
        controller.active_coordinate_system = 0
        try:
            controller.move(
                task.position, absolute=task.absolute, rapid=True, blocking=False
            )
        finally:
            # Re-selecting the unchanged WCS does not wait for the motion.
            controller.active_coordinate_system = previous

    def _read_offsets(self, controller: GrblHalController) -> None:
        """Read and report the active WCS offset. The stage must be at rest.

        Args:
            controller: Connected controller.
        """
        wcs = controller.active_coordinate_system
        wco = controller.get_wcos()[wcs]
        self._offsets_stale = False
        if wco is not None:
            self.events.put(Offsets(wcs, wco))

    def _resynchronize(self) -> None:
        """Discard the restart output left behind by an emergency stop."""
        if not self._stopped.is_set():
            return
        self._stopped.clear()
        controller = self._controller
        if controller is None:
            return
        time.sleep(self._reset_settle)
        self._offsets_stale = True
        # A status query flushes the input, including the restart banner.
        self._poll()

    def _poll(self) -> None:
        """Query the status and report it."""
        controller = self._controller
        if controller is None:
            return
        try:
            status = controller.get_status()
            self.events.put(
                Status(
                    state=status.state,
                    mpos=status.mpos,
                    feedrate=status.current_feedrate or 0.0,
                    spindle=status.current_spindle_speed or 0.0,
                )
            )
            if self._offsets_stale and status.state in ("Idle", "Alarm"):
                self._read_offsets(controller)
        except Exception as err:  # the thread must survive any device fault
            if not self._poll_failing:
                self._poll_failing = True
                self.events.put(PollFailed(str(err)))
            if _is_link_failure(err):
                self._drop_connection()
        else:
            self._poll_failing = False


def _is_link_failure(err: Exception) -> bool:
    """Tell a broken serial link from a slow or refusing controller.

    Args:
        err: Exception raised by the controller.

    Returns:
        ``True`` if the connection is unusable.
    """
    return isinstance(err, OSError) and not isinstance(err, TimeoutError)
