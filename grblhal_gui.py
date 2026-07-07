#!/usr/bin/env python3
# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""A Python GUI application for controlling a CNC machine via GRBLHAL_CONTROLLER.

This program provides a rich desktop interface to control the CNC, monitor
coordinates, jog, configure WCS offsets, home individual axes, and send custom
G-code. It communicates with the hardware controller asynchronously using a
background worker thread to prevent the GUI from freezing.
"""

import glob
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

# Adjust path to import faultsmith from the local src/ folder if needed
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

try:
    from faultsmith.devices.grblhal_controller import GRBLHAL_CONTROLLER
except ImportError:
    messagebox.showerror(
        "Import Error",
        "Could not import faultsmith.devices.grblhal_controller.\n"
        "Please ensure this script is run from the project root with the virtualenv active.",
    )
    sys.exit(1)

# Color Palette (Premium Dark Theme)
BG_MAIN: str = "#121212"  # Dark charcoal background
BG_CARD: str = "#1E1E1E"  # Cards / frames
BG_CARD_LIGHT: str = "#292929"  # Highlights / active fields
TEXT_PRIMARY: str = "#F3F4F6"  # Primary text (off-white)
TEXT_MUTED: str = "#9CA3AF"  # Muted text (gray)
COLOR_ACCENT: str = "#0DC4FF"  # Neon cyan
COLOR_SUCCESS: str = "#10B981"  # Emerald green
COLOR_WARNING: str = "#F59E0B"  # Amber orange
COLOR_DANGER: str = "#EF4444"  # Red
COLOR_RUN: str = "#3B82F6"  # Royal blue
COLOR_MUTED: str = "#4B5563"  # Muted button gray


class ControllerWorker(threading.Thread):
    """Represent the background worker thread to handle all serial and CNC commands."""

    #: The queue containing incoming commands to execute.
    cmd_queue: queue.Queue

    #: The queue used to post status updates and events back to the GUI.
    status_queue: queue.Queue

    #: The GRBLHAL controller instance, or None if disconnected.
    controller: GRBLHAL_CONTROLLER | None

    #: The thread synchronization event used to signal shutdown.
    shutdown_flag: threading.Event

    #: The timestamp of the last status poll.
    last_poll_time: float

    #: The last known work coordinate offset (WCO) as [X, Y, Z] offsets.
    current_wco: list[float]

    #: The currently active work coordinate system index (1 = G54).
    active_wcs: int

    def __init__(self, cmd_queue: queue.Queue, status_queue: queue.Queue) -> None:
        """Initialize the background worker thread with command/status queues.

        Args:
            cmd_queue: The queue containing incoming commands.
            status_queue: The queue used to report status.
        """
        super().__init__(daemon=True)
        self.cmd_queue = cmd_queue
        self.status_queue = status_queue
        self.controller = None
        self.shutdown_flag = threading.Event()
        self.last_poll_time = 0.0
        self.current_wco = [0.0, 0.0, 0.0]
        self.active_wcs = 1  # G54 default

    def run(self) -> None:
        """Execute the worker thread loop, processing incoming commands."""
        while not self.shutdown_flag.is_set():
            try:
                # Check for new tasks to execute (non-blocking wait)
                task = self.cmd_queue.get(timeout=0.05)
                self.execute_task(task)
                self.cmd_queue.task_done()
            except queue.Empty:
                # If connected and idle, poll status periodically
                if self.controller and self.controller.is_connected:
                    now = time.time()
                    if now - self.last_poll_time > 0.15:  # ~6.6Hz poll rate
                        self.poll_status()
                        self.last_poll_time = now

    def execute_task(self, task: tuple[str, Any]) -> None:
        """Execute a single queued task on the controller.

        Args:
            task: A tuple containing the task type and its arguments.
        """
        task_type, args = task
        self.status_queue.put({"event": "task_start", "task_type": task_type})

        try:
            if task_type == "connect":
                port = args
                # Create controller instance (resolves port internally via TTYDevice)
                self.controller = GRBLHAL_CONTROLLER(port)
                self.controller.connect()

                # Fetch active WCS and parameters once on connection
                try:
                    self.active_wcs = self.controller.active_coordinate_system
                except Exception:
                    self.active_wcs = 1

                self.status_queue.put(
                    {"event": "connected", "port": port, "wcs": self.active_wcs}
                )

            elif task_type == "disconnect":
                if self.controller:
                    self.controller.disconnect()
                self.controller = None
                self.status_queue.put({"event": "disconnected"})

            elif task_type == "move":
                pos, feed, absolute, seq, z_hop, rapid = args
                if self.controller:
                    self.controller.move(
                        position=pos,
                        feedrate=feed,
                        absolute=absolute,
                        axis_sequence=seq,
                        z_hop=z_hop,
                        blocking=True,  # Blocks worker thread so we know when movement returns
                        rapid=rapid,
                    )
                self.status_queue.put({"event": "task_done", "task_type": "move"})

            elif task_type == "home":
                axes = args
                if self.controller:
                    self.controller.home(axes=axes, timeout=90)
                self.status_queue.put({"event": "task_done", "task_type": "home"})

            elif task_type == "unlock":
                if self.controller:
                    self.controller.unlock_alarm()
                self.status_queue.put({"event": "task_done", "task_type": "unlock"})

            elif task_type == "reset":
                if self.controller:
                    self.controller.reset()
                self.status_queue.put({"event": "task_done", "task_type": "reset"})

            elif task_type == "wcs":
                index = args
                if self.controller:
                    self.controller.active_coordinate_system = index
                    self.active_wcs = index
                self.status_queue.put({"event": "wcs_changed", "wcs": index})

            elif task_type == "set_wpos":
                pos, wcs_idx = args
                if self.controller:
                    self.controller.set_wpos(pos, coordinate_system=wcs_idx)
                self.status_queue.put({"event": "task_done", "task_type": "set_wpos"})

            elif task_type == "set_wco":
                offset, wcs_idx = args
                if self.controller:
                    self.controller.set_wco(offset, coordinate_system=wcs_idx)
                self.status_queue.put({"event": "task_done", "task_type": "set_wco"})

            elif task_type == "send_gcode":
                cmd, wait_ok = args
                if self.controller:
                    lines = self.controller.send_gcode(cmd, wait_ok=wait_ok)
                    self.status_queue.put(
                        {
                            "event": "gcode_response",
                            "command": cmd,
                            "lines": lines,
                            "error": None,
                        }
                    )

        except Exception as e:
            self.status_queue.put(
                {"event": "task_error", "task_type": task_type, "message": str(e)}
            )

    def poll_status(self) -> None:
        """Poll the active coordinate system and current positions."""
        try:
            if self.controller:
                status = self.controller.get_status()
                if status.wco is not None:
                    self.current_wco = status.wco

                # Post status back to GUI main thread
                self.status_queue.put(
                    {
                        "event": "status",
                        "state": status.state,
                        "mpos": status.mpos,
                        "wco": self.current_wco,
                        "feedrate": status.current_feedrate,
                        "spindle": status.current_spindle_speed,
                        "planner_buf": status.planner_buffer_available,
                    }
                )
        except Exception as e:
            # Check if port is still open; if not, notify main thread
            if self.controller and not self.controller.is_connected:
                self.status_queue.put(
                    {
                        "event": "task_error",
                        "task_type": "poll",
                        "message": f"Connection lost: {str(e)}",
                    }
                )
                self.controller = None
                self.status_queue.put({"event": "disconnected"})


class CNCControllerGUI(tk.Tk):
    """Represent the main Tkinter application window for CNC control."""

    #: The command queue for the worker thread.
    cmd_queue: queue.Queue

    #: The status queue for status updates from the worker thread.
    status_queue: queue.Queue

    #: The background controller worker thread.
    worker: ControllerWorker

    #: True if connected to the CNC machine, False otherwise.
    connected: bool

    #: The number of currently running movement or homing tasks.
    running_tasks_count: int

    #: The active machine state string (e.g. 'Idle', 'Run', 'Alarm').
    machine_state: str

    #: The machine position coordinates as [X, Y, Z].
    mpos: list[float]

    #: The work coordinate system offset coordinates as [X, Y, Z].
    wco: list[float]

    #: The active work coordinate system index (1 = G54).
    active_wcs: int

    #: The variable holding current jog increment size.
    jog_increment: tk.DoubleVar

    #: The variable holding the selected coordinate system for manual moves.
    move_coord_system: tk.StringVar

    #: The dropdown selector for available serial ports.
    port_combo: ttk.Combobox

    #: The button to scan and refresh available serial ports.
    btn_refresh: tk.Button

    #: The button to connect/disconnect from the serial port.
    btn_connect: tk.Button

    #: The status badge showing connection state.
    lbl_conn_status: tk.Label

    #: The frame containing the state status information.
    state_frame: tk.Frame

    #: The label displaying the text 'MACHINE STATE'.
    lbl_state_title: tk.Label

    #: The label displaying the actual active machine state.
    lbl_state_val: tk.Label

    #: The labels for work positions.
    lbl_wpos_x: tk.Label
    lbl_wpos_y: tk.Label
    lbl_wpos_z: tk.Label

    #: The labels for machine positions.
    lbl_mpos_x: tk.Label
    lbl_mpos_y: tk.Label
    lbl_mpos_z: tk.Label

    #: The label displaying the active WCS.
    lbl_wcs_info: tk.Label

    #: The label displaying current work coordinate offsets.
    lbl_wco_info: tk.Label

    #: The label displaying current feedrate and spindle speed.
    lbl_feed_spindle: tk.Label

    #: The motion status busy indicator label.
    lbl_motion_indicator: tk.Label

    #: The jogging buttons.
    btn_y_up: tk.Button
    btn_x_left: tk.Button
    btn_x_right: tk.Button
    btn_y_down: tk.Button
    btn_z_up: tk.Button
    btn_z_down: tk.Button

    #: The absolute coordinate entry widgets for manual move.
    ent_move_x: tk.Entry
    ent_move_y: tk.Entry
    ent_move_z: tk.Entry

    #: The execution button for manual move.
    btn_manual_move: tk.Button

    #: The dropdown selector for selecting coordinate system.
    wcs_combo: ttk.Combobox

    #: The labels displaying the current work coordinate offsets.
    lbl_wco_val_x: tk.Label
    lbl_wco_val_y: tk.Label
    lbl_wco_val_z: tk.Label

    #: The entry widgets for custom work coordinate offsets.
    ent_wco_x: tk.Entry
    ent_wco_y: tk.Entry
    ent_wco_z: tk.Entry

    #: The buttons to set custom work coordinate offsets.
    btn_wco_x: tk.Button
    btn_wco_y: tk.Button
    btn_wco_z: tk.Button

    #: The button to touch-off/zero all axes.
    btn_zero_all: tk.Button

    #: The entry widgets for axis touch-off values.
    ent_zero_x: tk.Entry
    ent_zero_y: tk.Entry
    ent_zero_z: tk.Entry

    #: The buttons to touch-off individual axes.
    btn_zero_x: tk.Button
    btn_zero_y: tk.Button
    btn_zero_z: tk.Button

    #: The button to home all axes.
    btn_home_all: tk.Button

    #: The buttons to home individual axes.
    btn_home_x: tk.Button
    btn_home_y: tk.Button
    btn_home_z: tk.Button

    #: The control buttons for safety and overrides.
    btn_unlock: tk.Button
    btn_reset: tk.Button
    btn_hold: tk.Button
    btn_resume: tk.Button

    #: The text widget displaying console logs and outputs.
    txt_log: tk.Text

    #: The entry widget for typing custom G-code commands.
    ent_gcode: tk.Entry

    #: The button to send custom G-code.
    btn_send_gcode: tk.Button

    def __init__(self) -> None:
        """Initialize the Tkinter window, widgets, and worker thread."""
        super().__init__()
        self.title("Faultsmith CNC Controller (grblHAL)")
        self.geometry("1100x750")
        self.configure(bg=BG_MAIN)

        # Threading infrastructure
        self.cmd_queue = queue.Queue()
        self.status_queue = queue.Queue()
        self.worker = ControllerWorker(self.cmd_queue, self.status_queue)
        self.worker.start()

        # GUI State variables
        self.connected = False
        self.running_tasks_count = 0
        self.machine_state = "Offline"
        self.mpos = [0.0, 0.0, 0.0]
        self.wco = [0.0, 0.0, 0.0]
        self.active_wcs = 1  # 1 = G54

        self.jog_increment = tk.DoubleVar(value=1.0)
        self.move_coord_system = tk.StringVar(value="WCS")  # "WCS" or "Machine"

        # Apply styles
        self._setup_styles()

        # Build UI panels
        self._create_layout()

        # Initialize TTY Port list
        self.refresh_ports()

        # Start periodic status queue check
        self.after(50, self.process_status_queue)

    def _setup_styles(self) -> None:
        """Configure the custom styles and themes for ttk widgets."""
        style = ttk.Style(self)
        style.theme_use("clam")

        # Custom ttk styles
        style.configure(".", bg=BG_MAIN, foreground=TEXT_PRIMARY)
        style.configure(
            "TLabel", bg=BG_MAIN, foreground=TEXT_PRIMARY, font=("Helvetica", 10)
        )
        style.configure("Card.TFrame", background=BG_CARD, relief="flat")
        style.configure(
            "CardTitle.TLabel",
            background=BG_CARD,
            foreground=COLOR_ACCENT,
            font=("Helvetica", 11, "bold"),
        )
        style.configure(
            "Header.TLabel", foreground=TEXT_PRIMARY, font=("Helvetica", 14, "bold")
        )
        style.configure(
            "SubHeader.TLabel", foreground=TEXT_MUTED, font=("Helvetica", 10)
        )

        # Dropdowns/Combobox style
        style.configure(
            "TCombobox",
            fieldbackground=BG_CARD_LIGHT,
            background=BG_CARD,
            foreground=TEXT_PRIMARY,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", BG_CARD_LIGHT)],
            foreground=[("readonly", TEXT_PRIMARY)],
        )

    def _create_layout(self) -> None:
        """Create and place all Tkinter widgets and panels in the window."""
        # Master Grid Configuration
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=0)  # Connection bar
        self.rowconfigure(1, weight=1)  # Main panels area
        self.rowconfigure(2, weight=0)  # Bottom console

        # --------------------------------------------------------------------
        # TOP BAR: Connection Panel
        # --------------------------------------------------------------------
        top_bar = tk.Frame(self, bg=BG_CARD, height=60)
        top_bar.grid(row=0, column=0, sticky="ew", padx=10, pady=5)
        top_bar.pack_propagate(False)

        # Title / Logo
        title_label = tk.Label(
            top_bar,
            text="faultsmith CNC",
            font=("Helvetica", 13, "bold"),
            bg=BG_CARD,
            fg=COLOR_ACCENT,
        )
        title_label.pack(side=tk.LEFT, padx=15)

        # Port Dropdown
        port_label = tk.Label(top_bar, text="TTY Port:", bg=BG_CARD, fg=TEXT_MUTED)
        port_label.pack(side=tk.LEFT, padx=5)

        self.port_combo = ttk.Combobox(top_bar, width=35)
        self.port_combo.pack(side=tk.LEFT, padx=5, pady=10)

        # Refresh Ports button
        self.btn_refresh = tk.Button(
            top_bar,
            text="🔄",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=8,
            command=self.refresh_ports,
            activebackground=BG_CARD,
            activeforeground=COLOR_ACCENT,
        )
        self.btn_refresh.pack(side=tk.LEFT, padx=2)

        # Connect button
        self.btn_connect = tk.Button(
            top_bar,
            text="Connect",
            bg=COLOR_ACCENT,
            fg=BG_MAIN,
            font=("Helvetica", 10, "bold"),
            relief="flat",
            bd=0,
            padx=15,
            command=self.toggle_connection,
        )
        self.btn_connect.pack(side=tk.LEFT, padx=15)

        # Connection status badge
        self.lbl_conn_status = tk.Label(
            top_bar,
            text="● OFFLINE",
            font=("Helvetica", 10, "bold"),
            bg=BG_CARD,
            fg=COLOR_DANGER,
        )
        self.lbl_conn_status.pack(side=tk.RIGHT, padx=20)

        # --------------------------------------------------------------------
        # MIDDLE PANEL: Content split into 3 columns
        # --------------------------------------------------------------------
        middle_frame = tk.Frame(self, bg=BG_MAIN)
        middle_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=5)
        middle_frame.columnconfigure(0, weight=4)  # Left Column: Readouts & State
        middle_frame.columnconfigure(
            1, weight=5
        )  # Center Column: Jogging & Manual Move
        middle_frame.columnconfigure(2, weight=4)  # Right Column: Homing & Offsets
        middle_frame.rowconfigure(0, weight=1)

        # ==========================================
        # COLUMN 0: Coordinates & State display
        # ==========================================
        col0 = tk.Frame(middle_frame, bg=BG_MAIN)
        col0.grid(row=0, column=0, sticky="nsew", padx=5)
        col0.columnconfigure(0, weight=1)
        col0.rowconfigure(0, weight=0)  # State Banner
        col0.rowconfigure(1, weight=1)  # Coordinates Card

        # State Banner
        self.state_frame = tk.Frame(col0, bg=BG_CARD, height=70)
        self.state_frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.state_frame.pack_propagate(False)

        self.lbl_state_title = tk.Label(
            self.state_frame,
            text="MACHINE STATE",
            font=("Helvetica", 9, "bold"),
            bg=BG_CARD,
            fg=TEXT_MUTED,
        )
        self.lbl_state_title.pack(anchor="w", padx=15, pady=(8, 0))

        self.lbl_state_val = tk.Label(
            self.state_frame,
            text="OFFLINE",
            font=("Helvetica", 18, "bold"),
            bg=BG_CARD,
            fg=TEXT_MUTED,
        )
        self.lbl_state_val.pack(anchor="w", padx=15)

        # Coordinates Card
        coord_card = ttk.Frame(col0, style="Card.TFrame")
        coord_card.grid(row=1, column=0, sticky="nsew")
        coord_card.columnconfigure(0, weight=1)
        coord_card.rowconfigure(0, weight=0)  # Title
        coord_card.rowconfigure(1, weight=1)  # Readout body

        lbl_coord_title = ttk.Label(
            coord_card, text="POSITION READOUT", style="CardTitle.TLabel"
        )
        lbl_coord_title.grid(row=0, column=0, sticky="w", padx=15, pady=15)

        # Readout table (X, Y, Z rows)
        readout_frame = tk.Frame(coord_card, bg=BG_CARD)
        readout_frame.grid(row=1, column=0, sticky="nsew", padx=15, pady=(0, 15))
        readout_frame.columnconfigure(0, weight=1)
        readout_frame.columnconfigure(1, weight=2)
        readout_frame.columnconfigure(2, weight=2)

        # Table Headers
        tk.Label(
            readout_frame,
            text="Axis",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=5)
        tk.Label(
            readout_frame,
            text="Work Position (WPos)",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=1, sticky="w", pady=5)
        tk.Label(
            readout_frame,
            text="Machine Position (MPos)",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=2, sticky="w", pady=5)

        # X Readout Row
        tk.Label(
            readout_frame,
            text="X",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 20, "bold"),
        ).grid(row=1, column=0, sticky="w", pady=15)
        self.lbl_wpos_x = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 20, "bold"),
        )
        self.lbl_wpos_x.grid(row=1, column=1, sticky="w")
        self.lbl_mpos_x = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Liberation Mono", 14, "bold"),
        )
        self.lbl_mpos_x.grid(row=1, column=2, sticky="w")

        # Y Readout Row
        tk.Label(
            readout_frame,
            text="Y",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 20, "bold"),
        ).grid(row=2, column=0, sticky="w", pady=15)
        self.lbl_wpos_y = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 20, "bold"),
        )
        self.lbl_wpos_y.grid(row=2, column=1, sticky="w")
        self.lbl_mpos_y = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Liberation Mono", 14, "bold"),
        )
        self.lbl_mpos_y.grid(row=2, column=2, sticky="w")

        # Z Readout Row
        tk.Label(
            readout_frame,
            text="Z",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 20, "bold"),
        ).grid(row=3, column=0, sticky="w", pady=15)
        self.lbl_wpos_z = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 20, "bold"),
        )
        self.lbl_wpos_z.grid(row=3, column=1, sticky="w")
        self.lbl_mpos_z = tk.Label(
            readout_frame,
            text="0.000",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Liberation Mono", 14, "bold"),
        )
        self.lbl_mpos_z.grid(row=3, column=2, sticky="w")

        # Metadata Readout display (Offsets, Feedrate, Spindle, Buffers)
        meta_frame = tk.Frame(coord_card, bg=BG_CARD_LIGHT, height=100)
        meta_frame.grid(row=2, column=0, sticky="sew", padx=15, pady=15)
        meta_frame.columnconfigure((0, 1, 2), weight=1)

        self.lbl_wcs_info = tk.Label(
            meta_frame,
            text="Active WCS: G54",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 9, "bold"),
            pady=8,
        )
        self.lbl_wcs_info.grid(row=0, column=0, sticky="w", padx=10)

        self.lbl_wco_info = tk.Label(
            meta_frame,
            text="Offsets: [0.00, 0.00, 0.00]",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 9),
            pady=8,
        )
        self.lbl_wco_info.grid(row=0, column=1, sticky="w")

        self.lbl_feed_spindle = tk.Label(
            meta_frame,
            text="Feed: 0 mm/m | Spindle: 0 RPM",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 9),
            pady=8,
        )
        self.lbl_feed_spindle.grid(row=0, column=2, sticky="e", padx=10)

        # ==========================================
        # COLUMN 1: Jogging & Manual Coordinate Move
        # ==========================================
        col1 = tk.Frame(middle_frame, bg=BG_MAIN)
        col1.grid(row=0, column=1, sticky="nsew", padx=5)
        col1.columnconfigure(0, weight=1)
        col1.rowconfigure(0, weight=6)  # Jogging Pad Card
        col1.rowconfigure(1, weight=4)  # Manual Move Card

        # Jogging Card
        jog_card = ttk.Frame(col1, style="Card.TFrame")
        jog_card.grid(row=0, column=0, sticky="nsew", pady=(0, 10))
        jog_card.columnconfigure(0, weight=1)
        jog_card.rowconfigure(0, weight=0)  # Title
        jog_card.rowconfigure(1, weight=1)  # Controls body

        # Jog title + Busy badge
        jog_header = tk.Frame(jog_card, bg=BG_CARD)
        jog_header.grid(row=0, column=0, sticky="ew", padx=15, pady=(15, 5))

        ttk.Label(jog_header, text="JOG CONTROL", style="CardTitle.TLabel").pack(
            side=tk.LEFT
        )
        self.lbl_motion_indicator = tk.Label(
            jog_header,
            text="● MOTION BUSY",
            font=("Helvetica", 8, "bold"),
            bg=BG_CARD,
            fg=BG_CARD,  # starts hidden by making foreground same as card bg
        )
        self.lbl_motion_indicator.pack(side=tk.RIGHT, padx=10)

        # Pad layout
        pad_frame = tk.Frame(jog_card, bg=BG_CARD)
        pad_frame.grid(row=1, column=0, sticky="nsew", padx=15)
        pad_frame.columnconfigure((0, 1, 2, 3, 4), weight=1)
        pad_frame.rowconfigure((0, 1, 2), weight=1)

        # Directional buttons style
        btn_style = {
            "font": ("Helvetica", 14, "bold"),
            "bg": BG_CARD_LIGHT,
            "fg": TEXT_PRIMARY,
            "relief": "flat",
            "bd": 0,
            "activebackground": BG_CARD_LIGHT,
            "activeforeground": COLOR_ACCENT,
        }

        # Y+ (Up)
        self.btn_y_up = tk.Button(
            pad_frame, text="Y+ ▲", **btn_style, command=lambda: self.jog("Y", 1)
        )
        self.btn_y_up.grid(row=0, column=1, sticky="nsew", padx=5, pady=5)
        # X- (Left)
        self.btn_x_left = tk.Button(
            pad_frame, text="◀ X-", **btn_style, command=lambda: self.jog("X", -1)
        )
        self.btn_x_left.grid(row=1, column=0, sticky="nsew", padx=5, pady=5)
        # X+ (Right)
        self.btn_x_right = tk.Button(
            pad_frame, text="X+ ▶", **btn_style, command=lambda: self.jog("X", 1)
        )
        self.btn_x_right.grid(row=1, column=2, sticky="nsew", padx=5, pady=5)
        # Y- (Down)
        self.btn_y_down = tk.Button(
            pad_frame, text="▼ Y-", **btn_style, command=lambda: self.jog("Y", -1)
        )
        self.btn_y_down.grid(row=2, column=1, sticky="nsew", padx=5, pady=5)

        # Z+ (Up)
        self.btn_z_up = tk.Button(
            pad_frame, text="Z+ ▴", **btn_style, command=lambda: self.jog("Z", 1)
        )
        self.btn_z_up.grid(row=0, column=4, sticky="nsew", padx=5, pady=5)
        # Z- (Down)
        self.btn_z_down = tk.Button(
            pad_frame, text="▾ Z-", **btn_style, command=lambda: self.jog("Z", -1)
        )
        self.btn_z_down.grid(row=2, column=4, sticky="nsew", padx=5, pady=5)

        # Spacer between XY and Z
        tk.Frame(pad_frame, bg=BG_CARD, width=20).grid(
            row=0, column=3, rowspan=3, sticky="ns"
        )

        # Increment Selector
        inc_frame = tk.Frame(jog_card, bg=BG_CARD)
        inc_frame.grid(row=2, column=0, sticky="ew", padx=15, pady=15)

        tk.Label(
            inc_frame,
            text="Step Increment (mm):",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9),
        ).pack(anchor="w", pady=(0, 5))

        steps = [100.0, 10.0, 1.0, 0.1, 0.01, 0.001]
        radio_bar = tk.Frame(inc_frame, bg=BG_CARD)
        radio_bar.pack(fill="x")

        for step in steps:
            # Segmented buttons using Radiobuttons with indicatoron=False
            rb = tk.Radiobutton(
                radio_bar,
                text=str(step),
                variable=self.jog_increment,
                value=step,
                indicatoron=False,
                bg=BG_CARD_LIGHT,
                fg=TEXT_PRIMARY,
                selectcolor=COLOR_ACCENT,
                activebackground=BG_CARD_LIGHT,
                activeforeground=BG_MAIN,
                relief="flat",
                bd=0,
                padx=10,
                pady=5,
            )
            # Override selectcolor behavior to swap foreground/background
            # dynamically
            rb.pack(side=tk.LEFT, expand=True, fill="x", padx=1)

        # Manual Move Card
        move_card = ttk.Frame(col1, style="Card.TFrame")
        move_card.grid(row=1, column=0, sticky="nsew")
        move_card.columnconfigure(0, weight=1)
        move_card.rowconfigure(0, weight=0)
        move_card.rowconfigure(1, weight=1)

        ttk.Label(
            move_card, text="MANUAL COORDINATE MOVE", style="CardTitle.TLabel"
        ).grid(row=0, column=0, sticky="w", padx=15, pady=10)

        move_body = tk.Frame(move_card, bg=BG_CARD)
        move_body.grid(row=1, column=0, sticky="nsew", padx=15, pady=(0, 10))
        move_body.columnconfigure((0, 1, 2, 3), weight=1)
        move_body.rowconfigure((0, 1), weight=0)

        # Labels & Entry Fields for X, Y, Z
        input_style = {
            "bg": BG_CARD_LIGHT,
            "fg": TEXT_PRIMARY,
            "insertbackground": TEXT_PRIMARY,
            "disabledbackground": BG_CARD_LIGHT,
            "disabledforeground": TEXT_MUTED,
            "relief": "flat",
            "bd": 0,
        }

        tk.Label(
            move_body,
            text="X Coordinate",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9),
        ).grid(row=0, column=0, sticky="sw", padx=2, pady=2)
        self.ent_move_x = tk.Entry(move_body, **input_style, width=10)
        self.ent_move_x.grid(row=1, column=0, sticky="ew", padx=2, pady=5, ipady=4)

        tk.Label(
            move_body,
            text="Y Coordinate",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9),
        ).grid(row=0, column=1, sticky="sw", padx=2, pady=2)
        self.ent_move_y = tk.Entry(move_body, **input_style, width=10)
        self.ent_move_y.grid(row=1, column=1, sticky="ew", padx=2, pady=5, ipady=4)

        tk.Label(
            move_body,
            text="Z Coordinate",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9),
        ).grid(row=0, column=2, sticky="sw", padx=2, pady=2)
        self.ent_move_z = tk.Entry(move_body, **input_style, width=10)
        self.ent_move_z.grid(row=1, column=2, sticky="ew", padx=2, pady=5, ipady=4)

        # Coordinate System Toggle & Move button
        btn_pane = tk.Frame(move_body, bg=BG_CARD)
        btn_pane.grid(row=0, column=3, rowspan=2, sticky="nsew", padx=5)
        btn_pane.rowconfigure((0, 1), weight=1)

        # CS Mode toggle
        cs_box = tk.Frame(btn_pane, bg=BG_CARD)
        cs_box.pack(fill="x", pady=2)

        rb_wcs = tk.Radiobutton(
            cs_box,
            text="WCS (G90)",
            variable=self.move_coord_system,
            value="WCS",
            indicatoron=False,
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            selectcolor=COLOR_ACCENT,
            relief="flat",
            bd=0,
            font=("Helvetica", 8),
            padx=5,
            pady=2,
        )
        rb_wcs.pack(side=tk.LEFT, fill="x", expand=True, padx=1)

        rb_mpos = tk.Radiobutton(
            cs_box,
            text="Machine (G53)",
            variable=self.move_coord_system,
            value="Machine",
            indicatoron=False,
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            selectcolor=COLOR_ACCENT,
            relief="flat",
            bd=0,
            font=("Helvetica", 8),
            padx=5,
            pady=2,
        )
        rb_mpos.pack(side=tk.LEFT, fill="x", expand=True, padx=1)

        # Move execution button
        self.btn_manual_move = tk.Button(
            btn_pane,
            text="Move To",
            bg=COLOR_SUCCESS,
            fg="#ffffff",
            disabledforeground="#ffffff",
            font=("Helvetica", 10, "bold"),
            relief="flat",
            bd=0,
            command=self.execute_manual_move,
        )
        self.btn_manual_move.pack(fill="both", expand=True, pady=2, ipady=4)

        # ==========================================
        # COLUMN 2: Homing & Offsets (Touch Off)
        # ==========================================
        col2 = tk.Frame(middle_frame, bg=BG_MAIN)
        col2.grid(row=0, column=2, sticky="nsew", padx=5)
        col2.columnconfigure(0, weight=1)
        col2.rowconfigure(0, weight=1)  # Homing & Offsets combined Card

        right_card = ttk.Frame(col2, style="Card.TFrame")
        right_card.grid(row=0, column=0, sticky="nsew")
        right_card.columnconfigure(0, weight=1)
        right_card.rowconfigure((0, 1, 2, 3, 4, 5, 6, 7), weight=0)
        right_card.rowconfigure(8, weight=1)

        # Homing section
        ttk.Label(right_card, text="HOMING ACTIONS", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w", padx=15, pady=10
        )

        homing_pane = tk.Frame(right_card, bg=BG_CARD)
        homing_pane.grid(row=1, column=0, sticky="ew", padx=15)
        homing_pane.columnconfigure((0, 1, 2, 3), weight=1)

        home_btn_style = {
            "bg": BG_CARD_LIGHT,
            "fg": TEXT_PRIMARY,
            "relief": "flat",
            "bd": 0,
            "font": ("Helvetica", 9, "bold"),
        }

        self.btn_home_all = tk.Button(
            homing_pane,
            text="Home All",
            bg=COLOR_ACCENT,
            fg="#ffffff",
            disabledforeground="#ffffff",
            activebackground=COLOR_ACCENT,
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            font=("Helvetica", 9, "bold"),
            command=self.home_all,
        )

        self.btn_home_all.grid(row=0, column=0, sticky="ew", padx=2, pady=5, ipady=4)

        self.btn_home_x = tk.Button(
            homing_pane,
            text="Home X",
            **home_btn_style,
            command=lambda: self.home_axis("X"),
        )
        self.btn_home_x.grid(row=0, column=1, sticky="ew", padx=2, pady=5, ipady=4)

        self.btn_home_y = tk.Button(
            homing_pane,
            text="Home Y",
            **home_btn_style,
            command=lambda: self.home_axis("Y"),
        )
        self.btn_home_y.grid(row=0, column=2, sticky="ew", padx=2, pady=5, ipady=4)

        self.btn_home_z = tk.Button(
            homing_pane,
            text="Home Z",
            **home_btn_style,
            command=lambda: self.home_axis("Z"),
        )
        self.btn_home_z.grid(row=0, column=3, sticky="ew", padx=2, pady=5, ipady=4)

        # Divider
        tk.Frame(right_card, bg=BG_CARD_LIGHT, height=1).grid(
            row=2, column=0, sticky="ew", padx=15, pady=15
        )

        # Coordinate System & Offsets section
        ttk.Label(
            right_card, text="WORK COORDINATE SYSTEM (WCS)", style="CardTitle.TLabel"
        ).grid(row=3, column=0, sticky="w", padx=15, pady=(0, 10))

        wcs_pane = tk.Frame(right_card, bg=BG_CARD)
        wcs_pane.grid(row=4, column=0, sticky="ew", padx=15)
        wcs_pane.columnconfigure(0, weight=1)
        wcs_pane.columnconfigure(1, weight=1)

        # Dropdown to select coordinate system
        tk.Label(
            wcs_pane,
            text="Active WCS",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9),
        ).grid(row=0, column=0, sticky="w", padx=5)

        self.wcs_combo = ttk.Combobox(
            wcs_pane,
            values=[
                "G54 (WCS 1)",
                "G55 (WCS 2)",
                "G56 (WCS 3)",
                "G57 (WCS 4)",
                "G58 (WCS 5)",
                "G59 (WCS 6)",
                "G59.1 (WCS 7)",
                "G59.2 (WCS 8)",
                "G59.3 (WCS 9)",
            ],
            state="readonly",
        )
        self.wcs_combo.current(0)
        self.wcs_combo.grid(row=1, column=0, sticky="ew", padx=5, pady=5)
        self.wcs_combo.bind("<<ComboboxSelected>>", self.on_wcs_change)

        # WCO Offsets section
        ttk.Label(right_card, text="WCS OFFSETS (WCO)", style="CardTitle.TLabel").grid(
            row=5, column=0, sticky="w", padx=15, pady=(15, 5)
        )

        wco_pane = tk.Frame(right_card, bg=BG_CARD)
        wco_pane.grid(row=6, column=0, sticky="ew", padx=15, pady=(0, 10))
        wco_pane.columnconfigure(0, weight=1)
        wco_pane.columnconfigure(1, weight=2)
        wco_pane.columnconfigure(2, weight=2)
        wco_pane.columnconfigure(3, weight=1)

        tk.Label(
            wco_pane,
            text="Axis",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            wco_pane,
            text="Current",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=1, sticky="w", padx=5)
        tk.Label(
            wco_pane,
            text="New WCO Offset",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=2, sticky="w")

        # Row X WCO
        tk.Label(wco_pane, text="X Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=1, column=0, sticky="w"
        )
        self.lbl_wco_val_x = tk.Label(
            wco_pane,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 10, "bold"),
        )
        self.lbl_wco_val_x.grid(row=1, column=1, sticky="w", padx=5)
        self.ent_wco_x = tk.Entry(wco_pane, **input_style, width=8)
        self.ent_wco_x.insert(0, "0.0")
        self.ent_wco_x.grid(row=1, column=2, sticky="ew", padx=5, ipady=2)
        self.btn_wco_x = tk.Button(
            wco_pane,
            text="Set X",
            **home_btn_style,
            command=lambda: self.set_wco_offset("X"),
        )
        self.btn_wco_x.grid(row=1, column=3, sticky="ew", padx=2, pady=2, ipady=2)

        # Row Y WCO
        tk.Label(wco_pane, text="Y Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=2, column=0, sticky="w"
        )
        self.lbl_wco_val_y = tk.Label(
            wco_pane,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 10, "bold"),
        )
        self.lbl_wco_val_y.grid(row=2, column=1, sticky="w", padx=5)
        self.ent_wco_y = tk.Entry(wco_pane, **input_style, width=8)
        self.ent_wco_y.insert(0, "0.0")
        self.ent_wco_y.grid(row=2, column=2, sticky="ew", padx=5, ipady=2)
        self.btn_wco_y = tk.Button(
            wco_pane,
            text="Set Y",
            **home_btn_style,
            command=lambda: self.set_wco_offset("Y"),
        )
        self.btn_wco_y.grid(row=2, column=3, sticky="ew", padx=2, pady=2, ipady=2)

        # Row Z WCO
        tk.Label(wco_pane, text="Z Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=3, column=0, sticky="w"
        )
        self.lbl_wco_val_z = tk.Label(
            wco_pane,
            text="0.000",
            bg=BG_CARD,
            fg=COLOR_ACCENT,
            font=("Liberation Mono", 10, "bold"),
        )
        self.lbl_wco_val_z.grid(row=3, column=1, sticky="w", padx=5)
        self.ent_wco_z = tk.Entry(wco_pane, **input_style, width=8)
        self.ent_wco_z.insert(0, "0.0")
        self.ent_wco_z.grid(row=3, column=2, sticky="ew", padx=5, ipady=2)
        self.btn_wco_z = tk.Button(
            wco_pane,
            text="Set Z",
            **home_btn_style,
            command=lambda: self.set_wco_offset("Z"),
        )
        self.btn_wco_z.grid(row=3, column=3, sticky="ew", padx=2, pady=2, ipady=2)

        # Touch-off section title
        ttk.Label(
            right_card, text="WORK COORDINATE TOUCH-OFF", style="CardTitle.TLabel"
        ).grid(row=7, column=0, sticky="w", padx=15, pady=(15, 5))

        # Zero / Set coordinates
        zero_pane = tk.Frame(right_card, bg=BG_CARD)
        zero_pane.grid(row=8, column=0, sticky="nsew", padx=15, pady=(0, 15))
        zero_pane.columnconfigure(0, weight=1)
        zero_pane.columnconfigure(1, weight=2)
        zero_pane.columnconfigure(2, weight=1)
        zero_pane.rowconfigure((0, 1, 2, 3), weight=0)

        tk.Label(
            zero_pane,
            text="Axis",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            zero_pane,
            text="Touch-Off Value (mm)",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Helvetica", 9, "bold"),
        ).grid(row=0, column=1, sticky="w")

        self.btn_zero_all = tk.Button(
            zero_pane,
            text="Zero All Axes",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            activebackground=BG_CARD_LIGHT,
            activeforeground=COLOR_ACCENT,
            relief="flat",
            bd=0,
            font=("Helvetica", 8, "bold"),
            command=self.zero_all,
        )
        self.btn_zero_all.grid(row=0, column=2, sticky="ew", padx=2, ipady=2)

        # Row X Zero / Touch-off
        tk.Label(zero_pane, text="X Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=1, column=0, sticky="w"
        )
        self.ent_zero_x = tk.Entry(zero_pane, **input_style, width=8)
        self.ent_zero_x.insert(0, "0.0")
        self.ent_zero_x.grid(row=1, column=1, sticky="ew", padx=5, ipady=2)
        self.btn_zero_x = tk.Button(
            zero_pane,
            text="Set X",
            **home_btn_style,
            command=lambda: self.set_axis_offset("X"),
        )
        self.btn_zero_x.grid(row=1, column=2, sticky="ew", padx=2, pady=2, ipady=2)

        # Row Y Zero / Touch-off
        tk.Label(zero_pane, text="Y Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=2, column=0, sticky="w"
        )
        self.ent_zero_y = tk.Entry(zero_pane, **input_style, width=8)
        self.ent_zero_y.insert(0, "0.0")
        self.ent_zero_y.grid(row=2, column=1, sticky="ew", padx=5, ipady=2)
        self.btn_zero_y = tk.Button(
            zero_pane,
            text="Set Y",
            **home_btn_style,
            command=lambda: self.set_axis_offset("Y"),
        )
        self.btn_zero_y.grid(row=2, column=2, sticky="ew", padx=2, pady=2, ipady=2)

        # Row Z Zero / Touch-off
        tk.Label(zero_pane, text="Z Axis", bg=BG_CARD, fg=TEXT_PRIMARY).grid(
            row=3, column=0, sticky="w"
        )
        self.ent_zero_z = tk.Entry(zero_pane, **input_style, width=8)
        self.ent_zero_z.insert(0, "0.0")
        self.ent_zero_z.grid(row=3, column=1, sticky="ew", padx=5, ipady=2)
        self.btn_zero_z = tk.Button(
            zero_pane,
            text="Set Z",
            **home_btn_style,
            command=lambda: self.set_axis_offset("Z"),
        )
        self.btn_zero_z.grid(row=3, column=2, sticky="ew", padx=2, pady=2, ipady=2)

        # --------------------------------------------------------------------
        # BOTTOM PANEL: Safety Controls & Custom G-Code console
        # --------------------------------------------------------------------
        bottom_frame = tk.Frame(self, bg=BG_CARD)
        bottom_frame.grid(row=2, column=0, sticky="ew", padx=10, pady=(5, 10))
        bottom_frame.columnconfigure(0, weight=3)  # Safety override buttons
        bottom_frame.columnconfigure(1, weight=7)  # Interactive console log
        bottom_frame.rowconfigure(0, weight=1)

        # Safety & Overrides Panel
        safety_pane = tk.Frame(bottom_frame, bg=BG_CARD, padx=15, pady=15)
        safety_pane.grid(row=0, column=0, sticky="nsew")
        safety_pane.rowconfigure((0, 1), weight=1)
        safety_pane.columnconfigure((0, 1), weight=1)

        override_btn_style = {
            "relief": "flat",
            "bd": 0,
            "font": ("Helvetica", 10, "bold"),
            "pady": 10,
        }

        self.btn_unlock = tk.Button(
            safety_pane,
            text="🔓 Unlock Alarm",
            bg=COLOR_WARNING,
            fg=BG_MAIN,
            command=self.unlock_alarm,
            **override_btn_style,
        )
        self.btn_unlock.grid(row=0, column=0, sticky="ew", padx=5, pady=5)

        self.btn_reset = tk.Button(
            safety_pane,
            text="↺ Soft Reset",
            bg=COLOR_DANGER,
            fg=TEXT_PRIMARY,
            command=self.soft_reset,
            **override_btn_style,
        )
        self.btn_reset.grid(row=0, column=1, sticky="ew", padx=5, pady=5)

        self.btn_hold = tk.Button(
            safety_pane,
            text="⏸ Feed Hold (Pause)",
            bg=COLOR_MUTED,
            fg=TEXT_PRIMARY,
            command=self.feed_hold,
            **override_btn_style,
        )
        self.btn_hold.grid(row=1, column=0, sticky="ew", padx=5, pady=5)

        self.btn_resume = tk.Button(
            safety_pane,
            text="▶ Resume Cycle",
            bg=COLOR_RUN,
            fg=TEXT_PRIMARY,
            command=self.cycle_resume,
            **override_btn_style,
        )
        self.btn_resume.grid(row=1, column=1, sticky="ew", padx=5, pady=5)

        # Console Panel
        console_pane = tk.Frame(bottom_frame, bg=BG_CARD, padx=15, pady=10)
        console_pane.grid(row=0, column=1, sticky="nsew")
        console_pane.columnconfigure(0, weight=1)
        console_pane.rowconfigure(0, weight=1)  # Log area
        console_pane.rowconfigure(1, weight=0)  # Entry line

        # Scrollable console logger
        self.txt_log = tk.Text(
            console_pane,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            font=("Liberation Mono", 9),
            height=6,
            insertbackground=TEXT_PRIMARY,
            state="disabled",
        )
        self.txt_log.grid(row=0, column=0, sticky="nsew", pady=(0, 5))

        # Tags for colored outputs
        self.txt_log.tag_config("cmd", foreground=COLOR_ACCENT)
        self.txt_log.tag_config("resp", foreground=TEXT_MUTED)
        self.txt_log.tag_config("error", foreground=COLOR_DANGER)
        self.txt_log.tag_config("info", foreground=COLOR_SUCCESS)

        # G-Code entry box
        entry_box = tk.Frame(console_pane, bg=BG_CARD)
        entry_box.grid(row=1, column=0, sticky="ew")
        entry_box.columnconfigure(0, weight=1)
        entry_box.columnconfigure(1, weight=0)

        self.ent_gcode = tk.Entry(entry_box, **input_style)
        self.ent_gcode.grid(row=0, column=0, sticky="ew", ipady=4, padx=(0, 5))
        self.ent_gcode.bind("<Return>", lambda e: self.send_custom_gcode())

        self.btn_send_gcode = tk.Button(
            entry_box,
            text="Send",
            bg=BG_CARD_LIGHT,
            fg=TEXT_PRIMARY,
            font=("Helvetica", 9, "bold"),
            relief="flat",
            bd=0,
            padx=15,
            command=self.send_custom_gcode,
        )
        self.btn_send_gcode.grid(row=0, column=1, sticky="ns")

        # Hover events and pointer cursors setup
        self.btn_home_all.bind(
            "<Enter>",
            lambda e: self.btn_home_all.configure(bg="#ffffff", fg="#000000"),
        )
        self.btn_home_all.bind(
            "<Leave>",
            lambda e: self.btn_home_all.configure(bg=COLOR_ACCENT, fg="#ffffff"),
        )

        def _apply_button_cursors(w: tk.Widget) -> None:
            """Recursively apply cursor style to all buttons.

            Args:
                w: The root widget to start applying cursors from.
            """
            if isinstance(w, (tk.Button, tk.Radiobutton)):
                w.configure(cursor="hand2")
            for child in w.winfo_children():
                _apply_button_cursors(child)

        _apply_button_cursors(self)

        # Initial control states
        self._update_ui_state()

    def log(self, text: str, tag: str = "resp") -> None:
        """Append a message to the scrollable console text area.

        Args:
            text: The message content to log.
            tag: The tags used for syntax coloring.
        """
        self.txt_log.configure(state="normal")
        self.txt_log.insert(tk.END, text + "\n", tag)
        self.txt_log.see(tk.END)
        self.txt_log.configure(state="disabled")

    def refresh_ports(self) -> None:
        """Scan the system for serial interfaces and populate the port selector."""
        self.log("Scanning system for serial ports...", "info")
        ports = []

        # Check dev by-id
        by_id_path = "/dev/serial/by-id"
        if os.path.exists(by_id_path):
            try:
                for file_name in os.listdir(by_id_path):
                    ports.append(os.path.join(by_id_path, file_name))
            except Exception as e:
                self.log(f"Error listing {by_id_path}: {str(e)}", "error")

        # Check standard dev listings
        for p in glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"):
            # Avoid duplicate resolved links
            if p not in ports and os.path.realpath(p) not in [
                os.path.realpath(x) for x in ports
            ]:
                ports.append(p)

        self.port_combo["values"] = ports
        # Defaults to empty as requested by user
        self.port_combo.set("")

        if ports:
            self.log(f"Found {len(ports)} serial port(s).", "info")
        else:
            self.log("No serial ports detected. Please enter port manually.", "error")

    def toggle_connection(self) -> None:
        """Initiate connection or disconnection from the CNC controller."""
        if self.connected:
            self.log("Disconnecting from machine...", "info")
            self.cmd_queue.put(("disconnect", None))
        else:
            port = self.port_combo.get().strip()
            if not port:
                messagebox.showwarning(
                    "Connection Error", "Please select or type a TTY port first."
                )
                return
            self.log(f"Connecting to port '{port}'...", "info")
            self.cmd_queue.put(("connect", port))

    def on_wcs_change(self, event: tk.Event | None = None) -> None:
        """Handle changes in the selected Work Coordinate System.

        Args:
            event: The optional Tkinter event that triggered this callback.
        """
        wcs_str = self.wcs_combo.get()
        # Parse out index (e.g. "G54 (WCS 1)" -> 1)
        try:
            wcs_idx = int(wcs_str.split("WCS ")[1].split(")")[0])
            self.cmd_queue.put(("wcs", wcs_idx))
            self.log(
                f"Switching coordinate system to WCS {wcs_idx} ({wcs_str.split()[0]})...",
                "info",
            )
        except Exception as e:
            self.log(f"Failed to parse WCS index: {str(e)}", "error")

    def jog(self, axis: str, direction: int) -> None:
        """Calculate and dispatch a relative jogging command.

        Args:
            axis: The axis to jog ('X', 'Y', or 'Z').
            direction: The direction of movement (1 for positive, -1 for negative).
        """
        increment = self.jog_increment.get()
        offset = direction * increment
        self.log(f"Jogging: {axis} by {offset:+.3f} mm", "cmd")

        position = [None, None, None]
        axis_idx = {"X": 0, "Y": 1, "Z": 2}[axis]
        position[axis_idx] = offset

        # Jog commands use move on background worker
        # Jogging should not perform z_hop safety to move single axes independently
        self.cmd_queue.put(("move", (position, None, False, ["xyz"], False, False)))

    def execute_manual_move(self) -> None:
        """Formulate absolute linear movement from coordinate text entries."""
        try:
            x_str = self.ent_move_x.get().strip()
            y_str = self.ent_move_y.get().strip()
            z_str = self.ent_move_z.get().strip()

            if not x_str and not y_str and not z_str:
                return

            x = float(x_str) if x_str else None
            y = float(y_str) if y_str else None
            z = float(z_str) if z_str else None

            cs_mode = self.move_coord_system.get()
            self.log(
                f"Manual Move absolute in {cs_mode}: X={x_str}, Y={y_str}, Z={z_str}",
                "cmd",
            )

            position = [x, y, z]

            if cs_mode == "Machine":
                # Build G53 G90 G0 command sequence bypass
                # G53 G90 G0 X... Y... Z...
                parts = ["G53", "G90", "G0"]
                for axis, val in zip(["X", "Y", "Z"], position):
                    if val is not None:
                        parts.append(f"{axis}{val:.4f}")
                cmd = " ".join(parts)
                self.cmd_queue.put(("send_gcode", (cmd, True)))
            else:
                # WCS move via worker thread move task
                # z_hop is set to False for manual move (G90 absolute)
                self.cmd_queue.put(
                    ("move", (position, None, True, ["xyz"], False, False))
                )
        except ValueError:
            messagebox.showerror(
                "Input Error", "Please enter valid numbers for coordinates."
            )

    def set_axis_offset(self, axis: str) -> None:
        """Set a custom coordinate offset (touch off) on a specific axis.

        Args:
            axis: The axis to offset ('X', 'Y', or 'Z').
        """
        try:
            entry = {"X": self.ent_zero_x, "Y": self.ent_zero_y, "Z": self.ent_zero_z}[
                axis
            ]
            value_str = entry.get().strip()
            if not value_str:
                return

            desired_val = float(value_str)
            self.log(
                f"Touching off {axis} axis to {desired_val:.3f} mm in WCS {self.active_wcs}",
                "cmd",
            )

            position = [None, None, None]
            axis_idx = {"X": 0, "Y": 1, "Z": 2}[axis]
            position[axis_idx] = desired_val

            # dispatch to worker to set position mapping
            self.cmd_queue.put(("set_wpos", (position, self.active_wcs)))
        except ValueError:
            messagebox.showerror(
                "Input Error", "Please enter a valid number for the offset."
            )

    def set_wco_offset(self, axis: str) -> None:
        """Set a custom work coordinate offset (WCO) directly for a specific axis.

        Args:
            axis: The axis to set the WCO for ('X', 'Y', or 'Z').
        """
        try:
            entry = {"X": self.ent_wco_x, "Y": self.ent_wco_y, "Z": self.ent_wco_z}[
                axis
            ]
            value_str = entry.get().strip()
            if not value_str:
                return

            desired_val = float(value_str)
            self.log(
                f"Setting WCO offset for {axis} axis to {desired_val:.3f} mm in WCS {self.active_wcs}",
                "cmd",
            )

            offset = [None, None, None]
            axis_idx = {"X": 0, "Y": 1, "Z": 2}[axis]
            offset[axis_idx] = desired_val

            # dispatch to worker to set WCO offset
            self.cmd_queue.put(("set_wco", (offset, self.active_wcs)))
        except ValueError:
            messagebox.showerror(
                "Input Error", "Please enter a valid number for the offset."
            )

    def zero_all(self) -> None:
        """Touch off all axes to zero in the active coordinate system."""
        self.log(f"Zeroing all axes in active WCS {self.active_wcs}", "cmd")
        self.cmd_queue.put(("set_wpos", ([0.0, 0.0, 0.0], self.active_wcs)))

    def home_all(self) -> None:
        """Trigger homing sequence for all axes."""
        self.log("Homing all axes...", "cmd")
        self.cmd_queue.put(("home", None))

    def home_axis(self, axis: str) -> None:
        """Trigger homing sequence for a single axis.

        Args:
            axis: The axis to home ('X', 'Y', or 'Z').
        """
        self.log(f"Homing axis: {axis}...", "cmd")
        self.cmd_queue.put(("home", axis))

    def unlock_alarm(self) -> None:
        """Dispatch unlock alarm sequence."""
        self.log("Unlocking Alarm...", "cmd")
        self.cmd_queue.put(("unlock", None))

    def soft_reset(self) -> None:
        """Send a soft reset immediately, bypassing the command queue."""
        self.log("Sending soft reset (0x18)...", "error")
        # Soft reset bypasses the worker command queue to be instant
        if self.worker.controller:
            try:
                self.worker.controller.send_realtime(b"\x18", wait_ok=False)
            except Exception as e:
                self.log(f"Reset failed: {str(e)}", "error")

    def feed_hold(self) -> None:
        """Send a feed hold to pause the movement immediately."""
        self.log("Pausing feed (Feed Hold)...", "warning")
        if self.worker.controller:
            try:
                self.worker.controller.send_realtime(b"!", wait_ok=False)
            except Exception as e:
                self.log(f"Feed Hold failed: {str(e)}", "error")

    def cycle_resume(self) -> None:
        """Send a cycle start to resume movement."""
        self.log("Resuming feed (Cycle Start)...", "info")
        if self.worker.controller:
            try:
                self.worker.controller.send_realtime(b"~", wait_ok=False)
            except Exception as e:
                self.log(f"Cycle Start failed: {str(e)}", "error")

    def send_custom_gcode(self) -> None:
        """Transmit raw user-typed G-code command."""
        cmd = self.ent_gcode.get().strip()
        if not cmd:
            return
        self.log(cmd, "cmd")
        self.ent_gcode.delete(0, tk.END)
        self.cmd_queue.put(("send_gcode", (cmd, True)))

    def process_status_queue(self) -> None:
        """Process messages from background worker thread and update UI."""
        try:
            while True:
                msg = self.status_queue.get_nowait()
                self._handle_status_msg(msg)
                self.status_queue.task_done()
        except queue.Empty:
            pass

        self.after(50, self.process_status_queue)

    def _handle_status_msg(self, msg: dict[str, Any]) -> None:
        """Handle a status message received from the background worker thread.

        Args:
            msg: A dictionary containing event data and status information.
        """
        event = msg.get("event")

        if event == "task_start":
            task_type = msg.get("task_type")
            if task_type in ["move", "home"]:
                self.running_tasks_count += 1
                if task_type == "move":
                    self.machine_state = "Run"
                elif task_type == "home":
                    self.machine_state = "Home"
                self._update_busy_indicator()
                self._update_state_display()

        elif event == "task_done":
            task_type = msg.get("task_type")
            if task_type in ["move", "home"]:
                self.running_tasks_count = max(0, self.running_tasks_count - 1)
                self.machine_state = "Idle"
                self._update_busy_indicator()
                self._update_state_display()

        elif event == "task_error":
            task_type = msg.get("task_type")
            if task_type in ["move", "home"]:
                self.running_tasks_count = max(0, self.running_tasks_count - 1)
                self.machine_state = "Alarm"
                self._update_busy_indicator()
                self._update_state_display()
            self.log(f"ERROR executing {task_type}: {msg.get('message')}", "error")

        elif event == "connected":
            self.connected = True
            self.lbl_conn_status.configure(text="● CONNECTED", fg=COLOR_SUCCESS)
            self.btn_connect.configure(text="Disconnect", bg=COLOR_DANGER)
            self.log(
                f"Successfully connected to controller on {msg.get('port')}", "info"
            )

            # WCS setup
            self.active_wcs = msg.get("wcs", 1)
            self.wcs_combo.current(self.active_wcs - 1)
            self._update_ui_state()

        elif event == "disconnected":
            self.connected = False
            self.machine_state = "Offline"
            self.running_tasks_count = 0
            self.lbl_conn_status.configure(text="● OFFLINE", fg=COLOR_DANGER)
            self.btn_connect.configure(text="Connect", bg=COLOR_ACCENT)
            self._update_state_display()
            self.lbl_wco_val_x.configure(text="0.000")
            self.lbl_wco_val_y.configure(text="0.000")
            self.lbl_wco_val_z.configure(text="0.000")
            self.log("Disconnected from controller.", "info")
            self._update_busy_indicator()
            self._update_ui_state()

        elif event == "wcs_changed":
            self.active_wcs = msg.get("wcs")
            self.lbl_wcs_info.configure(
                text=f"Active WCS: G{53 + self.active_wcs if self.active_wcs <= 6 else '59.' + str(self.active_wcs - 6)}"
            )

        elif event == "gcode_response":
            lines = msg.get("lines") or []
            for line in lines:
                self.log(line, "resp")
            self.log("ok", "resp")

        elif event == "status":
            self.machine_state = msg.get("state", "Offline")
            self.mpos = msg.get("mpos") or [0.0, 0.0, 0.0]
            self.wco = msg.get("wco") or [0.0, 0.0, 0.0]

            # Calculate Work Coordinate Position (WPos = MPos - WCO)
            wpos = [m - w for m, w in zip(self.mpos, self.wco)]

            # Update coordinate readouts
            self.lbl_wpos_x.configure(text=f"{wpos[0]:.3f}")
            self.lbl_wpos_y.configure(text=f"{wpos[1]:.3f}")
            self.lbl_wpos_z.configure(text=f"{wpos[2]:.3f}")

            self.lbl_mpos_x.configure(text=f"{self.mpos[0]:.3f}")
            self.lbl_mpos_y.configure(text=f"{self.mpos[1]:.3f}")
            self.lbl_mpos_z.configure(text=f"{self.mpos[2]:.3f}")

            # Update WCO sidebar readouts
            self.lbl_wco_val_x.configure(text=f"{self.wco[0]:.3f}")
            self.lbl_wco_val_y.configure(text=f"{self.wco[1]:.3f}")
            self.lbl_wco_val_z.configure(text=f"{self.wco[2]:.3f}")

            # State Banner display
            self.lbl_state_val.configure(text=self.machine_state.upper())
            state_colors = {
                "idle": COLOR_SUCCESS,
                "run": COLOR_RUN,
                "hold": COLOR_WARNING,
                "alarm": COLOR_DANGER,
                "home": COLOR_ACCENT,
                "jog": COLOR_RUN,
            }
            self.lbl_state_val.configure(
                fg=state_colors.get(self.machine_state.lower(), TEXT_PRIMARY)
            )

            # Update Work Coordinate System Label & Offsets
            wcs_names = [
                "",
                "G54",
                "G55",
                "G56",
                "G57",
                "G58",
                "G59",
                "G59.1",
                "G59.2",
                "G59.3",
            ]
            wcs_name = (
                wcs_names[self.active_wcs]
                if self.active_wcs < len(wcs_names)
                else f"WCS {self.active_wcs}"
            )
            self.lbl_wcs_info.configure(text=f"Active WCS: {wcs_name}")
            self.lbl_wco_info.configure(
                text=f"Offsets: [{self.wco[0]:.2f}, {self.wco[1]:.2f}, {self.wco[2]:.2f}]"
            )

            # Update Spindle & Feedrate
            feed = msg.get("feedrate") or 0.0
            spindle = msg.get("spindle") or 0.0
            self.lbl_feed_spindle.configure(
                text=f"Feed: {feed:.0f} mm/m | Spindle: {spindle:.0f} RPM"
            )
            self._update_busy_indicator()

    def _update_busy_indicator(self) -> None:
        """Manage active motion busy status badge."""
        # Active is true if background task count is > 0 OR
        # controller state is run/jog/home
        is_busy = self.running_tasks_count > 0 or self.machine_state.lower() in [
            "run",
            "jog",
            "home",
        ]

        if is_busy:
            self.lbl_motion_indicator.configure(fg=COLOR_WARNING)
        else:
            self.lbl_motion_indicator.configure(fg=BG_CARD)  # Match bg to hide

    def _update_state_display(self) -> None:
        """Update the machine state banner text and color."""
        self.lbl_state_val.configure(text=self.machine_state.upper())
        state_colors = {
            "idle": COLOR_SUCCESS,
            "run": COLOR_RUN,
            "hold": COLOR_WARNING,
            "alarm": COLOR_DANGER,
            "home": COLOR_ACCENT,
            "jog": COLOR_RUN,
            "offline": TEXT_MUTED,
        }
        self.lbl_state_val.configure(
            fg=state_colors.get(self.machine_state.lower(), TEXT_PRIMARY)
        )

    def _update_ui_state(self) -> None:
        """Enable or disable interactive widgets based on connection status."""
        state = "normal" if self.connected else "disabled"

        # Jog buttons
        self.btn_y_up.configure(state=state)
        self.btn_x_left.configure(state=state)
        self.btn_x_right.configure(state=state)
        self.btn_y_down.configure(state=state)
        self.btn_z_up.configure(state=state)
        self.btn_z_down.configure(state=state)

        # Manual moves
        self.btn_manual_move.configure(state=state)
        self.ent_move_x.configure(state=state)
        self.ent_move_y.configure(state=state)
        self.ent_move_z.configure(state=state)

        # Homing & Offsets
        self.btn_home_all.configure(state=state)
        self.btn_home_x.configure(state=state)
        self.btn_home_y.configure(state=state)
        self.btn_home_z.configure(state=state)
        self.btn_wco_x.configure(state=state)
        self.btn_wco_y.configure(state=state)
        self.btn_wco_z.configure(state=state)
        self.ent_wco_x.configure(state=state)
        self.ent_wco_y.configure(state=state)
        self.ent_wco_z.configure(state=state)
        self.btn_zero_all.configure(state=state)
        self.btn_zero_x.configure(state=state)
        self.btn_zero_y.configure(state=state)
        self.btn_zero_z.configure(state=state)
        self.ent_zero_x.configure(state=state)
        self.ent_zero_y.configure(state=state)
        self.ent_zero_z.configure(state=state)
        self.wcs_combo.configure(state="readonly" if self.connected else "disabled")

        # Bottom overrides & Console
        self.btn_unlock.configure(state=state)
        self.btn_reset.configure(state=state)
        self.btn_hold.configure(state=state)
        self.btn_resume.configure(state=state)
        self.btn_send_gcode.configure(state=state)
        self.ent_gcode.configure(state=state)


if __name__ == "__main__":
    app = CNCControllerGUI()
    try:
        app.mainloop()
    finally:
        # Shutdown the worker thread gracefully
        app.worker.shutdown_flag.set()
        app.worker.cmd_queue.put(("disconnect", None))
        app.worker.join(timeout=1.0)
