# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the OpenOCD process handling with a stand-in executable."""

import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from faultsmith.drivers.debugging import DebugError, OpenOCD, OpenOCDServer

_STAND_IN = f"""#!{sys.executable}
import json, os, re, socket, sys, time
port = int(re.search(r"tcl port (\\d+)", sys.argv[2])[1])
if "STAND_IN_ARGV" in os.environ:
    with open(os.environ["STAND_IN_ARGV"], "w") as file:
        json.dump(sys.argv[1:], file)
mode = os.environ.get("STAND_IN", "listen")
print("Error: stand-in starting", flush=True)
if mode == "exit":
    sys.exit(3)
if mode == "listen":
    server = socket.create_server(("127.0.0.1", port))
time.sleep(60)
"""


@pytest.fixture
def executable(tmp_path: Path) -> str:
    """Write a stand-in for the OpenOCD binary.

    Args:
        tmp_path: Temporary directory.

    Returns:
        Its path.
    """
    path = tmp_path / "openocd"
    path.write_text(_STAND_IN)
    path.chmod(0o755)
    return str(path)


def _free_port() -> int:
    """Return a currently unused TCP port.

    Returns:
        The port number.
    """
    with socket.create_server(("127.0.0.1", 0)) as sock:
        return sock.getsockname()[1]


def test_start_and_stop(executable: str) -> None:
    """The process runs while the context is open."""
    server = OpenOCDServer(executable=executable, tcl_port=_free_port())

    with server:
        assert server.is_running
        server.start()

    assert not server.is_running
    server.stop()


@pytest.mark.parametrize(
    ("ports", "gdb", "telnet"),
    [
        ({}, "disabled", "disabled"),
        ({"gdb_port": 3334, "telnet_port": 4445}, 3334, 4445),
    ],
)
def test_port_commands(
    executable: str,
    tmp_path: Path,
    ports: dict[str, Any],
    gdb: int | str,
    telnet: int | str,
) -> None:
    """All three ports are set, in either spelling, before the caller's args."""
    record = tmp_path / "argv.json"
    port = _free_port()
    server = OpenOCDServer(
        ["-f", "board.cfg"],
        executable=executable,
        tcl_port=port,
        env={"STAND_IN_ARGV": str(record)},
        **ports,
    )

    with server:
        argv = json.loads(record.read_text())

    assert argv == [
        "-c",
        f"if {{[catch {{tcl port {port}}}]}} {{tcl_port {port}}}",
        "-c",
        f"if {{[catch {{gdb port {gdb}}}]}} {{gdb_port {gdb}}}",
        "-c",
        f"if {{[catch {{telnet port {telnet}}}]}} {{telnet_port {telnet}}}",
        "-f",
        "board.cfg",
    ]


@pytest.mark.parametrize("name", ["gdb_port", "telnet_port"])
def test_invalid_port_is_rejected(name: str) -> None:
    """Optional ports are validated like the Tcl port."""
    ports: dict[str, Any] = {name: 0}

    with pytest.raises(ValueError, match=name):
        OpenOCDServer(**ports)


@pytest.mark.parametrize(
    ("mode", "message"),
    [("exit", "(?s)exited.*stand-in starting"), ("hang", "did not listen")],
)
def test_failed_start_quotes_output_and_cleans_up(
    executable: str, mode: str, message: str
) -> None:
    """Startup failures report the output and leave no process."""
    server = OpenOCDServer(
        executable=executable,
        tcl_port=_free_port(),
        env={"STAND_IN": mode},
        startup_timeout=1.0,
    )

    with pytest.raises(DebugError, match=message):
        server.start()

    assert not server.is_running


def test_busy_port_is_refused(executable: str) -> None:
    """Another listener on the port is not mistaken for the new process."""
    with socket.create_server(("127.0.0.1", 0)) as other:
        server = OpenOCDServer(executable=executable, tcl_port=other.getsockname()[1])
        with pytest.raises(DebugError, match="already in use"):
            server.start()


def test_missing_executable(tmp_path: Path) -> None:
    """A binary that cannot be run raises :class:`DebugError`."""
    server = OpenOCDServer(executable=str(tmp_path / "nothing"), tcl_port=_free_port())

    with pytest.raises(DebugError, match="Cannot run"):
        server.start()


def test_string_args_are_rejected() -> None:
    """A shell command string is not split into characters."""
    with pytest.raises(TypeError, match="sequence"):
        OpenOCDServer("-f board.cfg")


def test_client_rejects_another_port_than_the_server() -> None:
    """The client cannot start one server and talk to another."""
    server = OpenOCDServer(tcl_port=7777)

    assert OpenOCD(server=server).port == 7777
    assert OpenOCD(port=7777, server=server).port == 7777
    with pytest.raises(ValueError, match="differs"):
        OpenOCD(port=6666, server=server)


def test_client_stops_started_server_when_connect_fails(executable: str) -> None:
    """A server started by ``connect()`` does not outlive the failure."""
    server = OpenOCDServer(executable=executable, tcl_port=_free_port())

    with pytest.raises(TimeoutError):
        OpenOCD(server=server, timeout=0.2).connect()

    assert not server.is_running


def test_running_server_is_stopped_when_the_interpreter_exits(
    executable: str, tmp_path: Path
) -> None:
    """A script that never calls ``stop()`` leaves no process behind."""
    port = _free_port()
    script = tmp_path / "forget.py"
    script.write_text(
        "from faultsmith.drivers.debugging import OpenOCDServer\n"
        f"OpenOCDServer(executable={executable!r}, tcl_port={port}).start()\n"
        "raise RuntimeError('crashed without stop')\n"
    )

    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, timeout=30, check=False
    )

    assert b"crashed without stop" in result.stderr
    with pytest.raises(OSError), socket.create_connection(("127.0.0.1", port), 0.5):
        pass


def test_wait_exit(executable: str) -> None:
    """The exit code is reported once the process has ended."""
    server = OpenOCDServer(
        executable=executable, tcl_port=_free_port(), env={"STAND_IN": "listen"}
    )
    assert server.wait_exit(0.1) is None

    with server:
        assert server.wait_exit(0.1) is None
        assert server._process is not None
        server._process.kill()
        assert server.wait_exit(5.0) == -9
