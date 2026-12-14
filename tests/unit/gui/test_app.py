# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Smoke tests for the window. Skipped on systems without a display."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Iterator

import pytest

from faultsmith.gui.grblhal_stage import worker as w
from faultsmith.gui.grblhal_stage.app import StageApp


@pytest.fixture
def app() -> Iterator[StageApp]:
    """Provide a hidden window whose worker is not running.

    Yields:
        StageApp: Application window.
    """
    try:
        window = StageApp(w.ControllerWorker())
    except tk.TclError as err:
        pytest.skip(f"No display: {err}")
    window.withdraw()
    yield window
    window.destroy()


def _jog_state(app: StageApp) -> str:
    """Return the state of the first jog button.

    Args:
        app: Application window.

    Returns:
        Tk widget state.
    """
    return str(app.motion.controls[0].cget("state"))


def _idle(app: StageApp) -> None:
    """Report an idle stage.

    Args:
        app: Application window.
    """
    app.handle(w.Status("Idle", (3.0, 0.0, 0.0), 0.0, 0.0))


def test_motion_controls_follow_tasks_and_state(app: StageApp) -> None:
    """Verify motion is only offered for a connected, idle and free stage.

    Args:
        app: Application window.
    """
    assert _jog_state(app) == "disabled"
    app.handle(w.Connected("fake"))
    _idle(app)
    assert _jog_state(app) == "normal"

    app.jog(0, 1)
    _idle(app)
    assert _jog_state(app) == "disabled"

    app.handle(w.TaskDone(w.Move((1.0, None, None), absolute=False)))
    assert _jog_state(app) == "disabled"
    _idle(app)
    assert _jog_state(app) == "normal"

    app.handle(w.Status("Alarm", None, 0.0, 0.0))
    assert _jog_state(app) == "disabled"
    assert str(app.setup.homing[0].cget("state")) == "normal"

    app.handle(w.Disconnected())
    assert str(app.setup.homing[0].cget("state")) == "disabled"


def test_readout_uses_the_active_offset(app: StageApp) -> None:
    """Verify work positions are machine positions minus the offset.

    Args:
        app: Application window.
    """
    app.handle(w.Offsets(7, (1.0, 0.0, 0.0)))
    _idle(app)

    assert app.readout.wpos[0].cget("text") == "2.000"
    assert app.readout.wcs.cget("text") == "Active WCS: G59.1"
    assert app.setup.wcs.current() == 6


def test_typed_values_become_tasks(
    app: StageApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify fields are parsed into the submitted tasks.

    Args:
        app: Application window.
        monkeypatch: Pytest patching fixture.
    """
    tasks: list[w.Task] = []
    monkeypatch.setattr(app.worker, "submit", tasks.append)
    app.handle(w.Connected("fake"))
    _idle(app)

    app.motion.targets[1].insert(0, "4.5")
    app.motion.machine.set(True)
    app.move_to()
    app.pending = 0
    _idle(app)
    app.set_offset(2)

    assert tasks == [
        w.Move((None, 4.5, None), machine=True),
        w.SetWorkOffset((None, None, 0.0)),
    ]
