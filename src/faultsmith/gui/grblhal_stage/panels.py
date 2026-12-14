# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""The cards of the main window.

Panels only lay out widgets and report user input through the callbacks of
:class:`Actions`. They hold no knowledge of the controller.
"""

from __future__ import annotations

__doc_title__ = "Panels"

import tkinter as tk
from collections.abc import Sequence
from tkinter import ttk
from typing import Protocol

from faultsmith.drivers.positioning import WCS_CODES, Point3D

from . import theme
from .worker import Axes

AXES: tuple[str, str, str] = ("X", "Y", "Z")

#: Selectable jog step sizes in mm.
JOG_STEPS: tuple[float, ...] = (100.0, 10.0, 1.0, 0.1, 0.01, 0.001)

#: Widgets whose ``state`` option can be toggled.
type Control = tk.Button | tk.Entry | tk.Radiobutton


class Actions(Protocol):
    """User input the panels forward to the application."""

    def toggle_connection(self) -> None:
        """Connect or disconnect."""

    def refresh_ports(self) -> None:
        """Rescan the serial ports."""

    def jog(self, axis: int, direction: int) -> None:
        """Move one axis by the selected step.

        Args:
            axis: Axis index.
            direction: ``1`` or ``-1``.
        """

    def move_to(self) -> None:
        """Move to the typed coordinates."""

    def home(self, axes: str | None) -> None:
        """Home the given axes.

        Args:
            axes: Axis letters, or ``None`` for all.
        """

    def select_wcs(self) -> None:
        """Activate the chosen work coordinate system."""

    def set_offset(self, axis: int) -> None:
        """Write the typed offset of one axis.

        Args:
            axis: Axis index.
        """

    def touch_off(self, axis: int | None) -> None:
        """Set the current location to the typed work coordinate.

        Args:
            axis: Axis index, or ``None`` to zero all axes.
        """

    def unlock(self) -> None:
        """Clear an alarm."""

    def soft_reset(self) -> None:
        """Stop the controller immediately."""

    def feed_hold(self) -> None:
        """Pause motion."""

    def resume(self) -> None:
        """Resume motion."""

    def send_gcode(self) -> None:
        """Send the typed command."""


def set_enabled(controls: Sequence[Control], enabled: bool) -> None:
    """Enable or disable a group of widgets.

    Args:
        controls: Widgets to change.
        enabled: Whether they accept input.
    """
    for control in controls:
        control.configure(state="normal" if enabled else "disabled")


def axis_values(entries: Sequence[tk.Entry]) -> Axes:
    """Read three optional numbers; empty fields become ``None``.

    Args:
        entries: Fields for X, Y and Z.

    Returns:
        Parsed values.
    """
    x, y, z = (float(text) if (text := e.get().strip()) else None for e in entries)
    return (x, y, z)


def _card(parent: tk.Misc, title: str) -> tuple[ttk.Frame, tk.Frame]:
    """Create a titled card.

    Args:
        parent: Containing widget.
        title: Card heading.

    Returns:
        The unplaced card and the frame for its content.
    """
    card = ttk.Frame(parent, style="Card.TFrame")
    ttk.Label(card, text=title, style="CardTitle.TLabel").pack(
        anchor="w", padx=15, pady=(12, 8)
    )
    body = tk.Frame(card, bg=theme.BG_CARD)
    body.pack(fill="both", expand=True, padx=15, pady=(0, 12))
    return card, body


class ConnectionBar(tk.Frame):
    """Port selection and connection state."""

    #: Serial port selector.
    port: ttk.Combobox

    #: Connect or disconnect button.
    connect: tk.Button

    #: Connection badge.
    badge: tk.Label

    def __init__(self, parent: tk.Misc, actions: Actions) -> None:
        """Build the bar.

        Args:
            parent: Containing widget.
            actions: Receiver of user input.
        """
        super().__init__(parent, bg=theme.BG_CARD)
        theme.label(self, "faultsmith CNC", fg=theme.ACCENT, size=13, bold=True).pack(
            side=tk.LEFT, padx=15, pady=12
        )
        theme.label(self, "TTY Port:", fg=theme.TEXT_MUTED).pack(side=tk.LEFT, padx=5)
        self.port = ttk.Combobox(self, width=45)
        self.port.pack(side=tk.LEFT, padx=5)
        theme.button(self, "🔄", actions.refresh_ports).pack(side=tk.LEFT, padx=2)
        self.connect = theme.button(
            self,
            "Connect",
            actions.toggle_connection,
            bg=theme.ACCENT,
            fg=theme.BG_MAIN,
            size=10,
        )
        self.connect.pack(side=tk.LEFT, padx=15, ipadx=10)
        self.badge = theme.label(self, "● OFFLINE", fg=theme.DANGER, size=10, bold=True)
        self.badge.pack(side=tk.RIGHT, padx=20)

    def show_connected(self, connected: bool) -> None:
        """Update button and badge.

        Args:
            connected: Whether a controller is connected.
        """
        color = theme.DANGER if connected else theme.ACCENT
        self.connect.configure(
            text="Disconnect" if connected else "Connect",
            bg=color,
            activebackground=color,
        )
        self.badge.configure(
            text="● CONNECTED" if connected else "● OFFLINE",
            fg=theme.SUCCESS if connected else theme.DANGER,
        )


class ReadoutPanel(tk.Frame):
    """Machine state and position readout."""

    #: State banner.
    state: tk.Label

    #: Work position per axis.
    wpos: list[tk.Label]

    #: Machine position per axis.
    mpos: list[tk.Label]

    #: Active coordinate system.
    wcs: tk.Label

    #: Active offset.
    wco: tk.Label

    #: Feedrate and spindle speed.
    feed: tk.Label

    def __init__(self, parent: tk.Misc) -> None:
        """Build the panel.

        Args:
            parent: Containing widget.
        """
        super().__init__(parent, bg=theme.BG_MAIN)
        banner = tk.Frame(self, bg=theme.BG_CARD)
        banner.pack(fill="x", pady=(0, 10))
        theme.label(banner, "MACHINE STATE", fg=theme.TEXT_MUTED, bold=True).pack(
            anchor="w", padx=15, pady=(8, 0)
        )
        self.state = theme.label(
            banner, "OFFLINE", fg=theme.TEXT_MUTED, size=18, bold=True
        )
        self.state.pack(anchor="w", padx=15, pady=(0, 8))

        card, body = _card(self, "POSITION READOUT")
        card.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure((1, 2), weight=2)
        headers = (
            ("Axis", theme.TEXT_MUTED),
            ("Work Position (WPos)", theme.ACCENT),
            ("Machine Position (MPos)", theme.TEXT_MUTED),
        )
        for column, (text, color) in enumerate(headers):
            theme.label(body, text, fg=color, bold=True).grid(
                row=0, column=column, sticky="w", pady=5
            )
        self.wpos, self.mpos = [], []
        for row, axis in enumerate(AXES, start=1):
            theme.label(body, axis, size=20, bold=True).grid(
                row=row, column=0, sticky="w", pady=15
            )
            for column, size, color, labels in (
                (1, 20, theme.ACCENT, self.wpos),
                (2, 14, theme.TEXT_MUTED, self.mpos),
            ):
                value = tk.Label(
                    body,
                    text="0.000",
                    bg=theme.BG_CARD,
                    fg=color,
                    font=(theme.MONO_FAMILY, size, "bold"),
                )
                value.grid(row=row, column=column, sticky="w")
                labels.append(value)

        meta = tk.Frame(card, bg=theme.BG_FIELD)
        meta.pack(side=tk.BOTTOM, fill="x", padx=15, pady=15)
        self.wcs = theme.label(meta, "Active WCS: G54", bg=theme.BG_FIELD, bold=True)
        self.wco = theme.label(meta, "Offsets: [0.00, 0.00, 0.00]", bg=theme.BG_FIELD)
        self.feed = theme.label(
            meta, "Feed: 0 mm/m | Spindle: 0 RPM", bg=theme.BG_FIELD
        )
        for item in (self.wcs, self.wco, self.feed):
            item.pack(anchor="w", padx=10, pady=2)

    def show_state(self, state: str) -> None:
        """Show a machine state.

        Args:
            state: GRBL state name or ``"Offline"``.
        """
        self.state.configure(
            text=state.upper(),
            fg=theme.STATE_COLORS.get(state, theme.TEXT_PRIMARY),
        )

    def show_position(self, mpos: Point3D, wco: Point3D) -> None:
        """Show machine and work positions.

        Args:
            mpos: Machine position.
            wco: Active work coordinate offset.
        """
        for index in range(3):
            self.mpos[index].configure(text=f"{mpos[index]:.3f}")
            self.wpos[index].configure(text=f"{mpos[index] - wco[index]:.3f}")


class MotionPanel(tk.Frame):
    """Jog pad and manual coordinate move."""

    #: Indicator shown while the stage moves.
    busy: tk.Label

    #: Selected jog step in mm.
    step: tk.DoubleVar

    #: Whether manual moves use machine coordinates.
    machine: tk.BooleanVar

    #: Target fields for X, Y and Z.
    targets: list[tk.Entry]

    #: Widgets usable while the stage is at rest.
    controls: list[Control]

    def __init__(self, parent: tk.Misc, actions: Actions) -> None:
        """Build the panel.

        Args:
            parent: Containing widget.
            actions: Receiver of user input.
        """
        super().__init__(parent, bg=theme.BG_MAIN)
        self.step = tk.DoubleVar(self, value=1.0)
        self.machine = tk.BooleanVar(self, value=False)
        self.controls = []

        card, body = _card(self, "JOG CONTROL")
        card.pack(fill="both", expand=True, pady=(0, 10))
        self.busy = theme.label(
            card, "● MOTION BUSY", fg=theme.BG_CARD, size=8, bold=True
        )
        self.busy.place(relx=1.0, x=-15, y=14, anchor="ne")
        self._build_jog_pad(body, actions)
        self._build_step_selector(body)

        card, body = _card(self, "MANUAL COORDINATE MOVE")
        card.pack(fill="both")
        self._build_manual_move(body, actions)

    def _build_jog_pad(self, parent: tk.Frame, actions: Actions) -> None:
        """Lay out the direction buttons.

        Args:
            parent: Card content frame.
            actions: Receiver of user input.
        """
        pad = tk.Frame(parent, bg=theme.BG_CARD)
        pad.pack(fill="both", expand=True)
        pad.columnconfigure((0, 1, 2, 4), weight=1)
        pad.columnconfigure(3, minsize=20)
        pad.rowconfigure((0, 1, 2), weight=1)
        layout = (
            ("Y+ ▲", 1, 1, 0, 1),
            ("◀ X-", 0, -1, 1, 0),
            ("X+ ▶", 0, 1, 1, 2),
            ("▼ Y-", 1, -1, 2, 1),
            ("Z+ ▴", 2, 1, 0, 4),
            ("▾ Z-", 2, -1, 2, 4),
        )
        for text, axis, direction, row, column in layout:
            jog = theme.button(
                pad,
                text,
                lambda a=axis, d=direction: actions.jog(a, d),
                size=14,
            )
            jog.grid(row=row, column=column, sticky="nsew", padx=5, pady=5)
            self.controls.append(jog)

    def _build_step_selector(self, parent: tk.Frame) -> None:
        """Lay out the jog step choices.

        Args:
            parent: Card content frame.
        """
        theme.label(parent, "Step Increment (mm):", fg=theme.TEXT_MUTED).pack(
            anchor="w", pady=(10, 5)
        )
        bar = tk.Frame(parent, bg=theme.BG_CARD)
        bar.pack(fill="x")
        for value in JOG_STEPS:
            tk.Radiobutton(
                bar,
                text=str(value),
                variable=self.step,
                value=value,
                indicatoron=False,
                bg=theme.BG_FIELD,
                fg=theme.TEXT_PRIMARY,
                selectcolor=theme.NEUTRAL,
                activebackground=theme.NEUTRAL,
                activeforeground=theme.TEXT_PRIMARY,
                relief="flat",
                bd=0,
                pady=5,
                cursor="hand2",
            ).pack(side=tk.LEFT, expand=True, fill="x", padx=1)

    def _build_manual_move(self, parent: tk.Frame, actions: Actions) -> None:
        """Lay out the target fields and the move button.

        Args:
            parent: Card content frame.
            actions: Receiver of user input.
        """
        parent.columnconfigure((0, 1, 2, 3), weight=1)
        self.targets = []
        for column, axis in enumerate(AXES):
            theme.label(parent, f"{axis} Coordinate", fg=theme.TEXT_MUTED).grid(
                row=0, column=column, sticky="w", padx=2
            )
            field = theme.entry(parent)
            field.grid(row=1, column=column, sticky="ew", padx=2, pady=5, ipady=4)
            self.targets.append(field)

        side = tk.Frame(parent, bg=theme.BG_CARD)
        side.grid(row=0, column=3, rowspan=2, sticky="nsew", padx=5)
        choices = tk.Frame(side, bg=theme.BG_CARD)
        choices.pack(fill="x", pady=2)
        for text, value in (("WCS (G90)", False), ("Machine (G53)", True)):
            tk.Radiobutton(
                choices,
                text=text,
                variable=self.machine,
                value=value,
                indicatoron=False,
                bg=theme.BG_FIELD,
                fg=theme.TEXT_PRIMARY,
                selectcolor=theme.NEUTRAL,
                relief="flat",
                bd=0,
                font=theme.font(8),
                padx=5,
                pady=2,
                cursor="hand2",
            ).pack(side=tk.LEFT, fill="x", expand=True, padx=1)
        move = theme.button(
            side,
            "Move To",
            actions.move_to,
            bg=theme.SUCCESS,
            fg=theme.WHITE,
            size=10,
        )
        move.pack(fill="both", expand=True, pady=2, ipady=4)
        self.controls += [*self.targets, move]


class SetupPanel(tk.Frame):
    """Homing, coordinate system selection, offsets and touch-off."""

    #: Coordinate system selector.
    wcs: ttk.Combobox

    #: Current offset per axis.
    current: list[tk.Label]

    #: New offset fields.
    offsets: list[tk.Entry]

    #: Touch-off value fields.
    touches: list[tk.Entry]

    #: Homing buttons.
    homing: list[Control]

    #: Widgets usable while the stage is at rest.
    controls: list[Control]

    def __init__(self, parent: tk.Misc, actions: Actions) -> None:
        """Build the panel.

        Args:
            parent: Containing widget.
            actions: Receiver of user input.
        """
        super().__init__(parent, bg=theme.BG_MAIN)
        self.controls = []

        card, body = _card(self, "HOMING ACTIONS")
        card.pack(fill="x", pady=(0, 10))
        body.columnconfigure((0, 1, 2, 3), weight=1)
        self.homing = []
        for column, axes in enumerate((None, *AXES)):
            home = theme.button(
                body,
                f"Home {axes or 'All'}",
                lambda a=axes: actions.home(a),
                bg=theme.ACCENT if axes is None else theme.BG_FIELD,
                fg=theme.BG_MAIN if axes is None else theme.TEXT_PRIMARY,
            )
            home.grid(row=0, column=column, sticky="ew", padx=2, ipady=4)
            self.homing.append(home)

        card, body = _card(self, "WORK COORDINATE SYSTEM (WCS)")
        card.pack(fill="x", pady=(0, 10))
        self.wcs = ttk.Combobox(
            body,
            values=[f"{code} (WCS {i})" for i, code in enumerate(WCS_CODES) if i],
            state="disabled",
        )
        self.wcs.current(0)
        self.wcs.pack(fill="x")
        self.wcs.bind("<<ComboboxSelected>>", lambda _event: actions.select_wcs())

        card, body = _card(self, "WCS OFFSETS (WCO)")
        card.pack(fill="x", pady=(0, 10))
        self._build_offsets(body, actions)

        card, body = _card(self, "WORK COORDINATE TOUCH-OFF")
        card.pack(fill="both", expand=True)
        self._build_touch_off(body, actions)

    def _build_offsets(self, parent: tk.Frame, actions: Actions) -> None:
        """Lay out the offset table.

        Args:
            parent: Card content frame.
            actions: Receiver of user input.
        """
        parent.columnconfigure((0, 3), weight=1)
        parent.columnconfigure((1, 2), weight=2)
        for column, text in enumerate(("Axis", "Current", "New WCO Offset")):
            theme.label(parent, text, fg=theme.TEXT_MUTED, bold=True).grid(
                row=0, column=column, sticky="w", padx=2
            )
        self.current, self.offsets = [], []
        for index, axis in enumerate(AXES):
            row = index + 1
            theme.label(parent, f"{axis} Axis").grid(row=row, column=0, sticky="w")
            current = tk.Label(
                parent,
                text="0.000",
                bg=theme.BG_CARD,
                fg=theme.ACCENT,
                font=(theme.MONO_FAMILY, 10, "bold"),
            )
            current.grid(row=row, column=1, sticky="w", padx=5)
            field = theme.entry(parent)
            field.insert(0, "0.0")
            field.grid(row=row, column=2, sticky="ew", padx=5, ipady=2)
            apply = theme.button(
                parent, f"Set {axis}", lambda i=index: actions.set_offset(i)
            )
            apply.grid(row=row, column=3, sticky="ew", padx=2, pady=2)
            self.current.append(current)
            self.offsets.append(field)
            self.controls += [field, apply]

    def _build_touch_off(self, parent: tk.Frame, actions: Actions) -> None:
        """Lay out the touch-off table.

        Args:
            parent: Card content frame.
            actions: Receiver of user input.
        """
        parent.columnconfigure((0, 2), weight=1)
        parent.columnconfigure(1, weight=2)
        for column, text in enumerate(("Axis", "Touch-Off Value (mm)")):
            theme.label(parent, text, fg=theme.TEXT_MUTED, bold=True).grid(
                row=0, column=column, sticky="w"
            )
        zero_all = theme.button(
            parent, "Zero All Axes", lambda: actions.touch_off(None), size=8
        )
        zero_all.grid(row=0, column=2, sticky="ew", padx=2)
        self.controls.append(zero_all)
        self.touches = []
        for index, axis in enumerate(AXES):
            row = index + 1
            theme.label(parent, f"{axis} Axis").grid(row=row, column=0, sticky="w")
            field = theme.entry(parent)
            field.insert(0, "0.0")
            field.grid(row=row, column=1, sticky="ew", padx=5, ipady=2)
            apply = theme.button(
                parent, f"Set {axis}", lambda i=index: actions.touch_off(i)
            )
            apply.grid(row=row, column=2, sticky="ew", padx=2, pady=2)
            self.touches.append(field)
            self.controls += [field, apply]


class ConsolePanel(tk.Frame):
    """Safety buttons, log and G-code input."""

    #: Scrollable message log.
    output: tk.Text

    #: Command input.
    command: tk.Entry

    #: Widgets usable while connected.
    controls: list[Control]

    def __init__(self, parent: tk.Misc, actions: Actions) -> None:
        """Build the panel.

        Args:
            parent: Containing widget.
            actions: Receiver of user input.
        """
        super().__init__(parent, bg=theme.BG_CARD)
        self.columnconfigure(0, weight=3)
        self.columnconfigure(1, weight=7)
        self.controls = []

        safety = tk.Frame(self, bg=theme.BG_CARD, padx=15, pady=15)
        safety.grid(row=0, column=0, sticky="nsew")
        safety.rowconfigure((0, 1), weight=1)
        safety.columnconfigure((0, 1), weight=1)
        buttons = (
            ("🔓 Unlock Alarm", actions.unlock, theme.WARNING, theme.BG_MAIN),
            ("↺ Soft Reset", actions.soft_reset, theme.DANGER, theme.TEXT_PRIMARY),
            ("⏸ Feed Hold", actions.feed_hold, theme.NEUTRAL, theme.TEXT_PRIMARY),
            ("▶ Resume Cycle", actions.resume, theme.RUN, theme.TEXT_PRIMARY),
        )
        for index, (text, command, bg, fg) in enumerate(buttons):
            item = theme.button(safety, text, command, bg=bg, fg=fg, size=10)
            item.grid(
                row=index // 2,
                column=index % 2,
                sticky="ew",
                padx=5,
                pady=5,
                ipady=8,
            )
            self.controls.append(item)

        console = tk.Frame(self, bg=theme.BG_CARD, padx=15, pady=10)
        console.grid(row=0, column=1, sticky="nsew")
        console.columnconfigure(0, weight=1)
        self.output = tk.Text(
            console,
            bg=theme.BG_MAIN,
            fg=theme.TEXT_PRIMARY,
            relief="flat",
            bd=0,
            font=(theme.MONO_FAMILY, 9),
            height=6,
            state="disabled",
        )
        self.output.grid(row=0, column=0, columnspan=2, sticky="nsew", pady=(0, 5))
        for tag, color in (
            ("cmd", theme.ACCENT),
            ("resp", theme.TEXT_MUTED),
            ("info", theme.SUCCESS),
            ("warning", theme.WARNING),
            ("error", theme.DANGER),
        ):
            self.output.tag_config(tag, foreground=color)

        self.command = theme.entry(console)
        self.command.grid(row=1, column=0, sticky="ew", ipady=4, padx=(0, 5))
        self.command.bind("<Return>", lambda _event: actions.send_gcode())
        send = theme.button(console, "Send", actions.send_gcode)
        send.grid(row=1, column=1, sticky="ns", ipadx=10)
        self.controls += [self.command, send]

    def write(self, text: str, tag: str = "resp") -> None:
        """Append a line to the log.

        Args:
            text: Message.
            tag: Colour tag.
        """
        self.output.configure(state="normal")
        self.output.insert(tk.END, text + "\n", tag)
        self.output.see(tk.END)
        self.output.configure(state="disabled")
