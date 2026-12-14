# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Check the client against a real OpenOCD binary without any hardware.

The binary runs with its ``dummy`` adapter and ``testee`` target. Set
``FAULTSMITH_OPENOCD`` to use a binary that is not on ``PATH``. Only commands
the test target implements are used: ``resume``, ``bp`` and polling after
``halt`` crash it.
"""

import os
import shutil
import socket
import subprocess
from collections.abc import Iterator

import pytest

from faultsmith.drivers.debugging import DebugError, OpenOCD, OpenOCDServer

_EXECUTABLE = os.environ.get("FAULTSMITH_OPENOCD") or shutil.which("openocd")

_CONFIG = (
    "adapter driver dummy",
    "adapter speed 100",
    "jtag newtap chip cpu -irlen 4",
    "target create chip.cpu testee -chain-position chip.cpu",
    # The dummy adapter has no scan chain to examine.
    "proc jtag_init {} {}",
    "init",
)


def _has_dummy_adapter() -> bool:
    """Return whether the binary was built with the ``dummy`` adapter.

    Returns:
        ``True`` if the adapter is listed.
    """
    if _EXECUTABLE is None:
        return False
    listing = subprocess.run(
        [_EXECUTABLE, "-c", "adapter list", "-c", "shutdown"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return "dummy" in listing.stdout + listing.stderr


def _server() -> OpenOCDServer:
    """Build a server with a test target on a free Tcl port.

    Returns:
        The server, not yet started.
    """
    assert _EXECUTABLE is not None
    with socket.create_server(("127.0.0.1", 0)) as sock:
        port = sock.getsockname()[1]
    args = [item for command in _CONFIG for item in ("-c", command)]
    return OpenOCDServer(args, executable=_EXECUTABLE, tcl_port=port)


@pytest.fixture(scope="module")
def target() -> Iterator[OpenOCD]:
    """Yield a client connected to a real server with a test target.

    Yields:
        OpenOCD: The connected client.
    """
    if not _has_dummy_adapter():
        pytest.skip("No OpenOCD with the dummy adapter (see FAULTSMITH_OPENOCD).")
    with OpenOCD(server=_server()) as openocd:
        yield openocd


def test_session(target: OpenOCD) -> None:
    """Version check, target selection and polling work on real replies."""
    assert target.target == "chip.cpu"
    assert target.architecture == "generic"
    assert target.send_command("echo {a b}") == "a b"
    assert target.check_reset() is False


def test_second_server_runs_alongside(target: OpenOCD) -> None:
    """Another instance does not collide on the GDB or telnet port."""
    with OpenOCD(server=_server()) as other:
        assert other.target == target.target


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("no_such_command", "invalid command name"),
        ("error boom", "boom"),
        ("mdw 0", "support read_memory"),
    ],
)
def test_failures_are_reported(target: OpenOCD, command: str, message: str) -> None:
    """Failures raise, whether the text is in the result or only in the log."""
    with pytest.raises(DebugError, match=message):
        target.send_command(command)


def test_missing_register_raises(target: OpenOCD) -> None:
    """Stock 0.12.0 reports this as a successful command, unlike newer builds."""
    with pytest.raises(DebugError, match="not found"):
        target.read_register("pc")


def test_failed_memory_access_raises(target: OpenOCD) -> None:
    """Memory errors are not returned as empty data."""
    with pytest.raises(DebugError, match="failed to read memory"):
        target.read_memory(0, 1)
    with pytest.raises(DebugError, match="failed to write memory"):
        target.write_word(0, 1)
