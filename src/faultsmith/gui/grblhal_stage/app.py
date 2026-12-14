# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Main window of the grblHAL stage GUI."""

from __future__ import annotations

__doc_title__ = "Application"

import queue
import tkinter as tk
from tkinter import messagebox
from typing import assert_never

from faultsmith.drivers.positioning import WCS_CODES, Point3D

from . import theme
from . import worker as w
from .panels import (
    AXES,
    ConnectionBar,
    ConsolePanel,
    MotionPanel,
    ReadoutPanel,
    SetupPanel,
    axis_values,
    set_enabled,
)
from .ports import list_serial_ports

#: Milliseconds between checks for worker events.
EVENT_INTERVAL_MS: int = 50

#: States in which the busy indicator is shown.
MOVING_STATES: frozenset[str] = frozenset({"Run", "Jog", "Home"})


class StageApp(tk.Tk):
    """Window that drives a :class:`~.worker.ControllerWorker`."""

    #: Background thread owning the controller.
    worker: w.ControllerWorker

    #: Whether a controller is connected.
    connected: bool

    #: Submitted tasks that have not finished.
    pending: int

    #: State of the last status report, or ``None`` while it may be outdated.
    state_name: str | None

    #: Active coordinate system index.
    wcs: int

    #: Active work coordinate offset.
    wco: Point3D

    #: Last reported machine position.
    mpos: Point3D

    def __init__(self, worker: w.ControllerWorker) -> None:
        """Build the window.

        Args:
            worker: Unstarted or running controller worker.
        """
        super().__init__()
        self.worker = worker
        self.connected = False
        self.pending = 0
        self.state_name = None
        self.wcs = 1
        self.wco = (0.0, 0.0, 0.0)
        self.mpos = (0.0, 0.0, 0.0)

        self.title("Faultsmith CNC Controller (grblHAL)")
        self.geometry("1180x780")
        self.configure(bg=theme.BG_MAIN)
        theme.apply_ttk_style(self)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.connection = ConnectionBar(self, self)
        self.connection.grid(row=0, column=0, sticky="ew", padx=10, pady=5)

        middle = tk.Frame(self, bg=theme.BG_MAIN)
        middle.grid(row=1, column=0, sticky="nsew", padx=10, pady=5)
        middle.columnconfigure((0, 2), weight=4)
        middle.columnconfigure(1, weight=5)
        middle.rowconfigure(0, weight=1)
        self.readout = ReadoutPanel(middle)
        self.motion = MotionPanel(middle, self)
        self.setup = SetupPanel(middle, self)
        for column, panel in enumerate((self.readout, self.motion, self.setup)):
            panel.grid(row=0, column=column, sticky="nsew", padx=5)

        self.console = ConsolePanel(self, self)
        self.console.grid(row=2, column=0, sticky="ew", padx=10, pady=(5, 10))

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_ports()
        self._update_controls()
        self.after(EVENT_INTERVAL_MS, self._process_events)

    def close(self) -> None:
        """Disconnect and close the window. Queued motion keeps running."""
        self.worker.shutdown()
        self.destroy()

    # ------------------------------------------------------------------------ #
    #                               User input                                 #
    # ------------------------------------------------------------------------ #

    def toggle_connection(self) -> None:
        """Connect or disconnect."""
        if self.connected:
            self.console.write("Disconnecting from machine...", "info")
            self._submit(w.Disconnect())
            return
        port = self.connection.port.get().strip()
        if not port:
            messagebox.showwarning(
                "Connection Error", "Please select or type a TTY port first."
            )
            return
        self.console.write(f"Connecting to port '{port}'...", "info")
        self._submit(w.Connect(port))

    def refresh_ports(self) -> None:
        """Rescan the serial ports, leaving the selection empty."""
        ports = list_serial_ports()
        self.connection.port.configure(values=ports)
        self.connection.port.set("")
        if ports:
            self.console.write(f"Found {len(ports)} serial port(s).", "info")
        else:
            self.console.write("No serial ports detected. Enter one manually.", "error")

    def jog(self, axis: int, direction: int) -> None:
        """Move one axis by the selected step.

        Args:
            axis: Axis index.
            direction: ``1`` or ``-1``.
        """
        offset = direction * self.motion.step.get()
        self.console.write(f"Jogging: {AXES[axis]} by {offset:+.3f} mm", "cmd")
        x, y, z = (offset if index == axis else None for index in range(3))
        self._submit(w.Move((x, y, z), absolute=False))

    def move_to(self) -> None:
        """Move to the typed coordinates."""
        try:
            target = axis_values(self.motion.targets)
        except ValueError:
            self._invalid_number()
            return
        if target == (None, None, None):
            return
        machine = self.motion.machine.get()
        system = "machine coordinates" if machine else "WCS"
        self.console.write(f"Manual move in {system}: {target}", "cmd")
        self._submit(w.Move(target, machine=machine))

    def home(self, axes: str | None) -> None:
        """Home the given axes.

        Args:
            axes: Axis letters, or ``None`` for all.
        """
        self.console.write(f"Homing {axes or 'all axes'}...", "cmd")
        self._submit(w.Home(axes))
        # The worker is busy until homing ends and cannot poll the state.
        self.readout.show_state("Home")

    def select_wcs(self) -> None:
        """Activate the chosen work coordinate system."""
        index = self.setup.wcs.current() + 1
        self.console.write(f"Switching to {WCS_CODES[index]}...", "info")
        self._submit(w.SelectWcs(index))

    def set_offset(self, axis: int) -> None:
        """Write the typed offset of one axis.

        Args:
            axis: Axis index.
        """
        try:
            values = axis_values(self.setup.offsets)
        except ValueError:
            self._invalid_number()
            return
        if values[axis] is None:
            return
        x, y, z = (values[i] if i == axis else None for i in range(3))
        self.console.write(
            f"Setting {AXES[axis]} offset of {WCS_CODES[self.wcs]} to "
            f"{values[axis]:.3f} mm",
            "cmd",
        )
        self._submit(w.SetWorkOffset((x, y, z)))

    def touch_off(self, axis: int | None) -> None:
        """Set the current location to the typed work coordinate.

        Args:
            axis: Axis index, or ``None`` to zero all axes.
        """
        if axis is None:
            self.console.write(f"Zeroing all axes in {WCS_CODES[self.wcs]}", "cmd")
            self._submit(w.SetWorkPosition((0.0, 0.0, 0.0)))
            return
        try:
            values = axis_values(self.setup.touches)
        except ValueError:
            self._invalid_number()
            return
        if values[axis] is None:
            return
        x, y, z = (values[i] if i == axis else None for i in range(3))
        self.console.write(
            f"Touching off {AXES[axis]} to {values[axis]:.3f} mm "
            f"in {WCS_CODES[self.wcs]}",
            "cmd",
        )
        self._submit(w.SetWorkPosition((x, y, z)))

    def unlock(self) -> None:
        """Clear an alarm."""
        self.console.write("Unlocking alarm...", "cmd")
        self._submit(w.Unlock())

    def soft_reset(self) -> None:
        """Stop the controller immediately, bypassing the task queue."""
        self.console.write("Sending soft reset (0x18)...", "error")
        try:
            self.worker.emergency_stop()
        except OSError as err:
            self.console.write(f"Soft reset failed: {err}", "error")

    def feed_hold(self) -> None:
        """Pause motion."""
        self.console.write("Pausing (feed hold)...", "warning")
        try:
            self.worker.feed_hold()
        except OSError as err:
            self.console.write(f"Feed hold failed: {err}", "error")

    def resume(self) -> None:
        """Resume motion."""
        self.console.write("Resuming (cycle start)...", "info")
        try:
            self.worker.resume()
        except OSError as err:
            self.console.write(f"Cycle start failed: {err}", "error")

    def send_gcode(self) -> None:
        """Send the typed command."""
        command = self.console.command.get().strip()
        if not command or not self.connected:
            return
        self.console.write(command, "cmd")
        self.console.command.delete(0, tk.END)
        self._submit(w.SendGcode(command))

    # ------------------------------------------------------------------------ #
    #                             Worker events                                #
    # ------------------------------------------------------------------------ #

    def handle(self, event: w.Event) -> None:
        """Update the window for one worker event.

        Args:
            event: Notification from the worker.
        """
        match event:
            case w.Connected(port=port):
                self.connected = True
                self.connection.show_connected(True)
                self.console.write(f"Connected to controller on {port}", "info")
            case w.Disconnected():
                self.connected = False
                self.state_name = None
                self.connection.show_connected(False)
                self.readout.show_state("Offline")
                self.console.write("Disconnected from controller.", "info")
            case w.Status():
                self._show_status(event)
            case w.Offsets(wcs=wcs, wco=wco):
                self._show_offsets(wcs, wco)
            case w.GcodeReply(lines=lines):
                for line in (*lines, "ok"):
                    self.console.write(line)
            case w.TaskDone(task=task, error=error, discarded=discarded):
                self.pending = max(0, self.pending - 1)
                # Wait for a report taken after the task before trusting it.
                self.state_name = None
                if discarded:
                    self.console.write(
                        f"Discarded {type(task).__name__} after reset.", "warning"
                    )
                elif error is not None:
                    self.console.write(
                        f"ERROR executing {type(task).__name__}: {error}", "error"
                    )
            case w.PollFailed(error=error):
                self.console.write(f"Status query failed: {error}", "error")
            case _:
                assert_never(event)
        self._update_controls()

    def _show_status(self, status: w.Status) -> None:
        """Update state and position readouts.

        Args:
            status: Latest status report.
        """
        self.state_name = status.state
        if status.mpos is not None:
            self.mpos = status.mpos
        self.readout.show_state(status.state)
        self.readout.show_position(self.mpos, self.wco)
        self.readout.feed.configure(
            text=f"Feed: {status.feedrate:.0f} mm/m | Spindle: {status.spindle:.0f} RPM"
        )

    def _show_offsets(self, wcs: int, wco: Point3D) -> None:
        """Update everything that depends on the active offset.

        Args:
            wcs: Coordinate system index.
            wco: Its offset.
        """
        self.wcs, self.wco = wcs, wco
        self.setup.wcs.current(wcs - 1)
        for label, value in zip(self.setup.current, wco, strict=True):
            label.configure(text=f"{value:.3f}")
        self.readout.wcs.configure(text=f"Active WCS: {WCS_CODES[wcs]}")
        self.readout.wco.configure(
            text=f"Offsets: [{wco[0]:.2f}, {wco[1]:.2f}, {wco[2]:.2f}]"
        )
        self.readout.show_position(self.mpos, wco)

    def _update_controls(self) -> None:
        """Enable the widgets that are usable in the current state."""
        free = self.connected and self.pending == 0
        at_rest = free and self.state_name == "Idle"
        set_enabled(self.motion.controls + self.setup.controls, at_rest)
        set_enabled(self.setup.homing, free and self.state_name in ("Idle", "Alarm"))
        self.setup.wcs.configure(state="readonly" if at_rest else "disabled")
        set_enabled(self.console.controls, self.connected)
        set_enabled([self.connection.connect], self.connected or self.pending == 0)
        busy = self.pending > 0 or self.state_name in MOVING_STATES
        self.motion.busy.configure(fg=theme.WARNING if busy else theme.BG_CARD)

    def _process_events(self) -> None:
        """Handle all queued worker events, then schedule the next check."""
        while True:
            try:
                event = self.worker.events.get_nowait()
            except queue.Empty:
                break
            self.handle(event)
        self.after(EVENT_INTERVAL_MS, self._process_events)

    def _submit(self, task: w.Task) -> None:
        """Hand a task to the worker and lock the motion controls.

        Args:
            task: Request to execute.
        """
        self.pending += 1
        self.worker.submit(task)
        self._update_controls()

    @staticmethod
    def _invalid_number() -> None:
        """Tell the user that a field does not hold a number."""
        messagebox.showerror("Input Error", "Please enter a valid number.")


def main() -> None:
    """Start the worker thread and run the window."""
    worker = w.ControllerWorker()
    app = StageApp(worker)
    worker.start()
    app.mainloop()
