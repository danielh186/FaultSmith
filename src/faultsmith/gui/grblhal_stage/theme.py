# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Dark colour theme and widget factories shared by the panels."""

from __future__ import annotations

__doc_title__ = "Theme"

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

BG_MAIN = "#121212"  # Dark charcoal background
BG_CARD = "#1E1E1E"  # Cards and frames
BG_FIELD = "#292929"  # Buttons and input fields
TEXT_PRIMARY = "#F3F4F6"
TEXT_MUTED = "#9CA3AF"
ACCENT = "#0DC4FF"  # Neon cyan
SUCCESS = "#10B981"
WARNING = "#F59E0B"
DANGER = "#EF4444"
RUN = "#3B82F6"
NEUTRAL = "#4B5563"
WHITE = "#FFFFFF"

#: Banner colour per GRBL state.
STATE_COLORS: dict[str, str] = {
    "Idle": SUCCESS,
    "Run": RUN,
    "Jog": RUN,
    "Hold": WARNING,
    "Door": WARNING,
    "Alarm": DANGER,
    "Home": ACCENT,
    "Offline": TEXT_MUTED,
}

FONT_FAMILY = "Helvetica"
MONO_FAMILY = "Liberation Mono"


def font(size: int, *, bold: bool = False) -> tuple[str, int, str]:
    """Return the interface font.

    Args:
        size: Point size.
        bold: Whether to use the bold weight.

    Returns:
        Tk font description.
    """
    return (FONT_FAMILY, size, "bold" if bold else "normal")


def apply_ttk_style(root: tk.Misc) -> None:
    """Configure the ``ttk`` widgets used by the application.

    Args:
        root: Application window.
    """
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Card.TFrame", background=BG_CARD, relief="flat")
    style.configure(
        "CardTitle.TLabel",
        background=BG_CARD,
        foreground=ACCENT,
        font=font(11, bold=True),
    )
    style.configure(
        "TCombobox",
        fieldbackground=BG_FIELD,
        background=BG_CARD,
        foreground=TEXT_PRIMARY,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", BG_FIELD)],
        foreground=[("readonly", TEXT_PRIMARY)],
    )


def button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], object],
    *,
    bg: str = BG_FIELD,
    fg: str = TEXT_PRIMARY,
    size: int = 9,
) -> tk.Button:
    """Create a flat button.

    Args:
        parent: Containing widget.
        text: Caption.
        command: Called on click.
        bg: Background colour.
        fg: Text colour.
        size: Font size.

    Returns:
        The unplaced button.
    """
    return tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=bg,
        activeforeground=fg,
        disabledforeground=TEXT_MUTED,
        font=font(size, bold=True),
        relief="flat",
        bd=0,
        cursor="hand2",
    )


def entry(parent: tk.Misc, *, width: int = 8) -> tk.Entry:
    """Create a flat input field.

    Args:
        parent: Containing widget.
        width: Width in characters.

    Returns:
        The unplaced entry.
    """
    return tk.Entry(
        parent,
        width=width,
        bg=BG_FIELD,
        fg=TEXT_PRIMARY,
        insertbackground=TEXT_PRIMARY,
        disabledbackground=BG_FIELD,
        disabledforeground=TEXT_MUTED,
        relief="flat",
        bd=0,
    )


def label(
    parent: tk.Misc,
    text: str,
    *,
    fg: str = TEXT_PRIMARY,
    bg: str = BG_CARD,
    size: int = 9,
    bold: bool = False,
) -> tk.Label:
    """Create a text label.

    Args:
        parent: Containing widget.
        text: Caption.
        fg: Text colour.
        bg: Background colour.
        size: Font size.
        bold: Whether to use the bold weight.

    Returns:
        The unplaced label.
    """
    return tk.Label(parent, text=text, fg=fg, bg=bg, font=font(size, bold=bold))
