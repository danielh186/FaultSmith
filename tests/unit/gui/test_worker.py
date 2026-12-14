# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Tests for :mod:`faultsmith.gui.grblhal_stage.worker`."""

from __future__ import annotations

import queue

import pytest

from faultsmith.devices.grblhal_controller import GrblHalController
from faultsmith.drivers.communication.serial import SerialError
from faultsmith.gui.grblhal_stage import worker as w
from tests.fakes.grbl_serial import FakeGrblSerial


def _worker(fake: FakeGrblSerial) -> w.ControllerWorker:
    """Build an unstarted worker on a fake controller.

    Args:
        fake: Simulated firmware.

    Returns:
        Worker whose tasks are run by calling :meth:`step`.
    """

    def factory(port: str) -> GrblHalController:
        return GrblHalController(
            fake,
            boot_delay=0.0,
            wake_delay=0.0,
            reset_delay=0.0,
            poll_interval=0.001,
            command_timeout=0.2,
        )

    return w.ControllerWorker(factory, poll_interval=0.0, reset_settle=0.0)


def _drain(worker: w.ControllerWorker) -> list[w.Event]:
    """Collect all pending events.

    Args:
        worker: Worker to read from.

    Returns:
        Events in order.
    """
    events: list[w.Event] = []
    while True:
        try:
            events.append(worker.events.get_nowait())
        except queue.Empty:
            return events


def _run(worker: w.ControllerWorker, task: w.Task) -> list[w.Event]:
    """Execute one task.

    Args:
        worker: Worker to use.
        task: Request to execute.

    Returns:
        Events the task produced.
    """
    worker.submit(task)
    assert worker.step()
    return _drain(worker)


@pytest.fixture
def fake() -> FakeGrblSerial:
    """Provide a simulated controller.

    Returns:
        Idle, homed firmware simulator.
    """
    return FakeGrblSerial()


@pytest.fixture
def worker(fake: FakeGrblSerial) -> w.ControllerWorker:
    """Provide a connected worker.

    Args:
        fake: Simulated firmware.

    Returns:
        Connected worker with no pending events.
    """
    instance = _worker(fake)
    _run(instance, w.Connect("fake"))
    return instance


def _sent(fake: FakeGrblSerial) -> list[str]:
    """Return all command lines written so far.

    Args:
        fake: Simulated firmware.

    Returns:
        Written payloads as stripped text.
    """
    return [data.decode("latin-1").strip() for data in fake._tx_log]


def test_connect_reports_offsets_without_changing_them(fake: FakeGrblSerial) -> None:
    """Verify connecting reads the active offset and writes no settings.

    Args:
        fake: Simulated firmware.
    """
    fake.active_wcs = 2
    fake.wcos[2] = [1.0, 2.0, 3.0]

    events = _run(_worker(fake), w.Connect("fake"))

    assert events == [
        w.Offsets(2, (1.0, 2.0, 3.0)),
        w.Connected("fake"),
        w.TaskDone(w.Connect("fake")),
    ]
    assert not any(line.startswith("G10") for line in _sent(fake))


def test_relative_move_and_machine_move(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify machine moves ignore the offset and leave the WCS selected.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    fake.wcos[1] = [5.0, 0.0, 0.0]

    _run(worker, w.Move((2.0, None, None), absolute=False))
    assert fake.mpos == pytest.approx([2.0, 0.0, 0.0])

    move = w.Move((10.0, None, None), machine=True)
    assert _run(worker, move) == [w.TaskDone(move)]
    assert fake.mpos == pytest.approx([10.0, 0.0, 0.0])
    assert any(line.startswith("G53 G90 G0 X10") for line in _sent(fake))
    assert worker._controller is not None
    assert worker._controller.active_coordinate_system == 1


def test_failed_machine_move_restores_the_wcs(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify an unhomed stage rejects the move and keeps its WCS.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    fake.homed = False

    (done,) = _run(worker, w.Move((1.0, None, None), machine=True))

    assert isinstance(done, w.TaskDone)
    assert done.error is not None
    assert "homed" in done.error
    assert worker._controller is not None
    assert worker._controller.active_coordinate_system == 1


@pytest.mark.parametrize(
    ("task", "command"),
    [
        (w.Home(), "$H"),
        (w.Home("X"), "$HX"),
        (w.Unlock(), "$X"),
        (w.SelectWcs(3), "G56"),
        (w.SetWorkPosition((0.0, None, None)), "G10 L2 P1 X0.0000"),
        (w.SetWorkOffset((None, 4.0, None)), "G10 L2 P1 Y4.0000"),
    ],
)
def test_task_sends_command(
    worker: w.ControllerWorker, fake: FakeGrblSerial, task: w.Task, command: str
) -> None:
    """Verify each task reaches the controller.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
        task: Request to execute.
        command: Line expected on the wire.
    """
    events = _run(worker, task)

    assert events[-1] == w.TaskDone(task)
    assert command in _sent(fake)


def test_console_command_reports_reply_and_refreshes_offsets(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify a typed WCS change shows up with the next idle poll.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    task = w.SendGcode("G55")

    assert _run(worker, task) == [w.GcodeReply(()), w.TaskDone(task)]
    worker.step()

    assert w.Offsets(2, (0.0, 0.0, 0.0)) in _drain(worker)


def test_emergency_stop_discards_queued_tasks(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify a queued move never runs after a stop.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    move = w.Move((5.0, None, None))
    worker.submit(move)

    worker.emergency_stop()
    worker.step()

    events = _drain(worker)
    assert events[-1] == w.TaskDone(move, discarded=True)
    assert fake.reset_count == 1
    assert fake.mpos == [0.0, 0.0, 0.0]
    assert not any(line.startswith("G10") for line in _sent(fake))


def test_command_after_emergency_stop_succeeds(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify the restart banner is not taken for the next command's reply.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    worker.emergency_stop()

    assert _run(worker, w.Unlock())[-1] == w.TaskDone(w.Unlock())


def test_abort_during_homing(worker: w.ControllerWorker, fake: FakeGrblSerial) -> None:
    """Verify a restart during homing is reported without waiting.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    fake.next_gcode_error = "GrblHAL 1.1f ['$' for help]"

    (done,) = _run(worker, w.Home())

    assert isinstance(done, w.TaskDone)
    assert done.error is not None
    assert "restarted" in done.error


def test_realtime_commands(worker: w.ControllerWorker, fake: FakeGrblSerial) -> None:
    """Verify hold and resume are written immediately.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    worker.feed_hold()
    assert fake.grbl_state == "Hold:0"
    worker.resume()
    assert fake.grbl_state == "Idle"


def test_realtime_commands_without_connection(fake: FakeGrblSerial) -> None:
    """Verify real-time methods do nothing while disconnected.

    Args:
        fake: Simulated firmware.
    """
    idle = _worker(fake)
    idle.emergency_stop()
    idle.feed_hold()
    idle.resume()

    assert fake._tx_log == []
    (done,) = _run(idle, w.Unlock())
    assert done == w.TaskDone(w.Unlock(), error="Not connected.")


def test_poll_timeout_is_reported_once(
    worker: w.ControllerWorker, fake: FakeGrblSerial
) -> None:
    """Verify a silent controller stays connected and is reported once.

    Args:
        worker: Connected worker.
        fake: Simulated firmware.
    """
    fake.suppress_responses = True
    worker.step()
    worker.step()

    (failure,) = _drain(worker)
    assert isinstance(failure, w.PollFailed)

    fake.suppress_responses = False
    worker.step()
    assert isinstance(_drain(worker)[0], w.Status)


def test_broken_link_disconnects(
    worker: w.ControllerWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a serial fault closes the connection.

    Args:
        worker: Connected worker.
        monkeypatch: Pytest patching fixture.
    """

    def unplugged(self: GrblHalController) -> None:
        raise SerialError("device removed")

    monkeypatch.setattr(GrblHalController, "get_status", unplugged)
    worker.step()

    assert _drain(worker) == [w.PollFailed("device removed"), w.Disconnected()]


def test_shutdown_ends_the_thread(fake: FakeGrblSerial) -> None:
    """Verify the queued disconnect runs before the thread ends.

    Args:
        fake: Simulated firmware.
    """
    instance = _worker(fake)
    instance.start()
    instance.submit(w.Connect("fake"))
    instance.shutdown(timeout=5.0)

    assert not instance.is_alive()
    assert w.Disconnected() in _drain(instance)
