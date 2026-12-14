# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the OpenOCD client against a fake Tcl RPC server."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from faultsmith.core import NotConnectedError, error_origin
from faultsmith.drivers.debugging import DebugError, OpenOCD, TargetState
from tests.fakes.openocd_tcl import Answer, FakeOpenOCD


@pytest.fixture
def server() -> Iterator[FakeOpenOCD]:
    """Yield a listening fake server.

    Yields:
        FakeOpenOCD: The fake, whose ``answers`` a test may extend.
    """
    with FakeOpenOCD() as fake:
        yield fake


@pytest.fixture
def client(server: FakeOpenOCD) -> Iterator[OpenOCD]:
    """Yield a client connected to ``server``.

    Args:
        server: Fake server.

    Yields:
        OpenOCD: The connected client, with the connect commands cleared.
    """
    with OpenOCD(port=server.port, timeout=2.0) as openocd:
        server.commands.clear()
        yield openocd


# ---------------------------------- Connect --------------------------------- #


def test_connect_selects_target_and_disables_polling(server: FakeOpenOCD) -> None:
    """Connecting queries the target and turns background polling off."""
    with OpenOCD(port=server.port, target="chip.cpu") as openocd:
        assert openocd.target == "chip.cpu"
        assert openocd.architecture == "riscv"

    assert "targets chip.cpu" in server.commands
    assert "poll off" in server.commands
    assert "poll on" not in server.commands
    assert not openocd.is_connected


def test_disconnect_restores_polling(server: FakeOpenOCD) -> None:
    """Polling that was on before connecting is switched on again."""
    server.answers["poll"] = Answer("background polling: on")

    with OpenOCD(port=server.port):
        pass

    assert server.commands[-1] == "poll on"


@pytest.mark.parametrize(
    ("kind", "architecture"),
    [
        ("cortex_m", "cortex_m"),
        ("hla_target", "cortex_m"),
        ("riscv", "riscv"),
        ("xtensa", "generic"),
    ],
)
def test_architecture_detection(
    server: FakeOpenOCD, kind: str, architecture: str
) -> None:
    """The target type decides the architecture."""
    server.answers["chip.cpu cget -type"] = Answer(kind)
    server.answers["riscv dmi_read 0x11"] = Answer("not a riscv target", status=1)

    with OpenOCD(port=server.port) as openocd:
        assert openocd.architecture == architecture


@pytest.mark.parametrize(
    ("command", "answer", "message"),
    [
        ("version", Answer("Open On-Chip Debugger 0.11.0"), "too old"),
        ("target current", Answer(""), "no current target"),
        ("target current", Answer(status=1, result="boom"), "boom"),
    ],
)
def test_failed_connect_stays_disconnected(
    server: FakeOpenOCD, command: str, answer: Answer, message: str
) -> None:
    """A rejected session leaves no open connection."""
    server.answers[command] = answer
    openocd = OpenOCD(port=server.port)

    with pytest.raises(DebugError, match=message):
        openocd.connect()

    assert not openocd.is_connected
    assert openocd.target == ""


def test_connect_without_server_raises() -> None:
    """A closed port is reported as :class:`DebugError`."""
    with FakeOpenOCD() as fake:
        port = fake.port

    with pytest.raises(DebugError, match="Cannot connect"):
        OpenOCD(port=port).connect()


def test_commands_require_connection() -> None:
    """Calls before ``connect()`` raise :class:`NotConnectedError`."""
    with pytest.raises(NotConnectedError):
        OpenOCD().halt()


def test_invalid_architecture_is_rejected() -> None:
    """A misspelled architecture does not silently disable reset checks."""
    with pytest.raises(ValueError, match="architecture"):
        OpenOCD(architecture="arm")  # ty: ignore[invalid-argument-type] - on purpose


def test_unlisted_type_with_debug_module_is_riscv(server: FakeOpenOCD) -> None:
    """A type missing from the name list is recognized by its Debug Module."""
    server.answers["chip.cpu cget -type"] = Answer("newchip")

    with OpenOCD(port=server.port) as openocd:
        assert openocd.architecture == "riscv"


@pytest.mark.parametrize("kind", ["riscv", "esp32c3", "esp32h2", "esp32p4"])
def test_known_riscv_type_does_not_depend_on_the_target(
    server: FakeOpenOCD, kind: str
) -> None:
    """A listed type is recognized even while the target cannot be read."""
    server.answers["chip.cpu cget -type"] = Answer(kind)
    server.answers["riscv dmi_read 0x11"] = Answer("no answer", status=1)

    with OpenOCD(port=server.port) as openocd:
        assert openocd.architecture == "riscv"

    assert "riscv dmi_read 0x11" not in server.commands


# --------------------------------- Transport -------------------------------- #


def test_failed_command_raises_with_result_and_log(
    server: FakeOpenOCD, client: OpenOCD
) -> None:
    """A non-zero status raises and names both messages."""
    server.answers["halt"] = Answer("result text", "log text", 1)

    with pytest.raises(DebugError, match="(?s)result text.*log text") as excinfo:
        client.halt()

    assert error_origin(excinfo.value) is client
    assert client.is_connected


@pytest.mark.parametrize(
    ("answer", "error"),
    [(None, TimeoutError), ("close", DebugError)],
)
def test_broken_exchange_disconnects(
    server: FakeOpenOCD, answer: object, error: type[OSError]
) -> None:
    """A timeout or lost link closes the connection instead of desyncing."""
    server.answers["halt"] = answer
    openocd = OpenOCD(port=server.port, timeout=0.3)
    openocd.connect()

    with pytest.raises(error):
        openocd.halt()

    assert not openocd.is_connected


def test_polling_is_restored_after_a_lost_connection(server: FakeOpenOCD) -> None:
    """A timeout does not leave a shared server with polling off."""
    server.answers["poll"] = Answer("background polling: on")
    server.answers["halt"] = None
    openocd = OpenOCD(port=server.port, timeout=0.3)
    openocd.connect()
    with pytest.raises(TimeoutError):
        openocd.halt()
    server.commands.clear()

    openocd.disconnect()
    openocd.disconnect()

    assert server.commands == ["poll on"]
    assert not openocd.is_connected


def test_polling_is_restored_after_a_reconnect(server: FakeOpenOCD) -> None:
    """The state from before the first connection is kept."""
    server.answers["poll"] = [
        Answer("background polling: on"),
        Answer("background polling: off"),
    ]
    server.answers["halt"] = None
    openocd = OpenOCD(port=server.port, timeout=0.3)
    openocd.connect()
    with pytest.raises(TimeoutError):
        openocd.halt()

    openocd.connect()
    openocd.disconnect()

    assert server.commands[-1] == "poll on"


# --------------------------------- Execution -------------------------------- #


def test_get_state_polls_first(server: FakeOpenOCD, client: OpenOCD) -> None:
    """The state is read after an explicit poll."""
    assert client.get_state() is TargetState.HALTED
    assert client.is_halted
    assert server.commands[:2] == ["poll", "chip.cpu curstate"]


@pytest.mark.parametrize(
    ("states", "expected", "polls"),
    [
        (["running", "running", "halted"], TargetState.HALTED, 3),
        (["running"], TargetState.RUNNING, 5),
    ],
)
def test_get_state_polls_until_a_halt_shows(
    server: FakeOpenOCD,
    client: OpenOCD,
    states: list[str],
    expected: TargetState,
    polls: int,
) -> None:
    """A halt that needs several polls to surface is not reported as running."""
    server.answers["chip.cpu curstate"] = [Answer(state) for state in states]

    assert client.get_state() is expected
    assert server.commands.count("poll") == polls


def test_unknown_state_raises(server: FakeOpenOCD, client: OpenOCD) -> None:
    """An unexpected state string is not guessed."""
    server.answers["chip.cpu curstate"] = Answer("sleeping")

    with pytest.raises(DebugError, match="Unknown target state"):
        client.get_state()


@pytest.mark.parametrize(
    ("call", "command"),
    [
        (lambda t: t.resume(), "resume"),
        (lambda t: t.resume(0x100), "resume 0x100"),
        (lambda t: t.step(), "step"),
        (lambda t: t.wait_for_halt(0.5), "wait_halt 500"),
        (lambda t: t.write_register("a0", 255), "reg a0 0xff"),
        (lambda t: t.set_breakpoint(0x100), "bp 0x100 2 hw"),
        (lambda t: t.set_breakpoint(0x100, hardware=False, length=4), "bp 0x100 4"),
        (lambda t: t.remove_breakpoint(0x100), "rbp 0x100"),
        (lambda t: t.remove_all_breakpoints(), "rbp all"),
    ],
)
def test_command_lines(
    server: FakeOpenOCD,
    client: OpenOCD,
    call: Callable[[OpenOCD], None],
    command: str,
) -> None:
    """Methods send the expected OpenOCD command."""
    call(client)

    assert server.commands == [command]


@pytest.mark.parametrize(
    ("state", "error"), [("running", TimeoutError), ("halted", DebugError)]
)
def test_wait_for_halt_failure(
    server: FakeOpenOCD, client: OpenOCD, state: str, error: type[OSError]
) -> None:
    """Only a target that is still running counts as a timeout."""
    server.answers["wait_halt 100"] = Answer("failed", status=1)
    server.answers["chip.cpu curstate"] = Answer(state)

    with pytest.raises(error):
        client.wait_for_halt(0.1)


@pytest.mark.parametrize(
    "call",
    [
        lambda t: t.reset("soft"),
        lambda t: t.read_register("pc; shutdown"),
        lambda t: t.read_memory(0, 1, width=12),
        lambda t: t.write_memory(0, b"abc"),
        lambda t: t.write_word(0, 256, width=8),
    ],
)
def test_invalid_arguments_send_nothing(
    server: FakeOpenOCD, client: OpenOCD, call: Callable[[OpenOCD], None]
) -> None:
    """Bad arguments raise before any command is sent."""
    with pytest.raises(ValueError):
        call(client)

    assert server.commands == []


# --------------------------- Registers and memory --------------------------- #


def test_read_register(server: FakeOpenOCD, client: OpenOCD) -> None:
    """The register value is parsed from the reply."""
    server.answers["reg pc"] = Answer("pc (/32): 0x42000000")

    assert client.read_register("pc") == 0x42000000


def test_read_memory_is_little_endian(server: FakeOpenOCD, client: OpenOCD) -> None:
    """Elements are returned as target-order bytes."""
    server.answers["read_memory 0x100 32 2"] = Answer("0x11223344 0x1")

    assert client.read_memory(0x100, 2) == bytes.fromhex("44332211 01000000")


def test_read_memory_splits_large_reads(server: FakeOpenOCD, client: OpenOCD) -> None:
    """Reads are transferred in chunks."""
    server.answers["read_memory 0x0 8 1024"] = Answer(" ".join(["0xaa"] * 1024))
    server.answers["read_memory 0x400 8 1"] = Answer("0xbb")

    assert client.read_memory(0, 1025, width=8) == b"\xaa" * 1024 + b"\xbb"


@pytest.mark.parametrize("reply", ["0x1", "0x1 zz", "0x1 0x100000000"])
def test_read_memory_rejects_bad_data(
    server: FakeOpenOCD, client: OpenOCD, reply: str
) -> None:
    """Short or malformed data raises instead of being returned."""
    server.answers["read_memory 0x0 32 2"] = Answer(reply)

    with pytest.raises(DebugError):
        client.read_memory(0, 2)


def test_write_memory_and_words(server: FakeOpenOCD, client: OpenOCD) -> None:
    """Bytes are sent as little-endian elements."""
    client.write_memory(0x100, bytes.fromhex("44332211 01000000"))
    client.write_word(0x200, 0xBEEF, width=16)

    assert server.commands == [
        "write_memory 0x100 32 {0x11223344 0x1}",
        "write_memory 0x200 16 {0xbeef}",
    ]


def test_write_memory_requires_bytes(client: OpenOCD) -> None:
    """Strings are not converted implicitly."""
    with pytest.raises(TypeError, match="bytes-like"):
        client.write_memory(0, "abcd")  # ty: ignore[invalid-argument-type] - on purpose


_BANKS = "#0 : chip.flash (x) at 0x08000000, size 0x00100000, buswidth 0"


def test_program_flash_verifies_raw_binary_with_bank_compare(
    server: FakeOpenOCD, client: OpenOCD, tmp_path: Path
) -> None:
    """A raw binary is programmed, then compared through ``verify_bank``."""
    server.answers["flash banks"] = Answer(_BANKS)
    image = tmp_path / "fw image.bin"
    image.write_bytes(b"\x00")

    client.program_flash(image, address=0x08008000)

    commands = [c for c in server.commands if c.startswith(("program", "flash "))]
    assert commands == [
        f"program {{{image}}} 0x8008000",
        "flash banks",
        f"flash verify_bank 0 {{{image}}} 0x8000",
    ]
    assert "reset init" in server.commands


@pytest.mark.parametrize(
    ("name", "content", "verify", "command"),
    [
        ("fw.elf", b"\x7fELF", True, "program {{{image}}} verify"),
        ("fw.hex", b":00", True, "program {{{image}}} verify"),
        ("fw.elf", b"\x7fELF", False, "program {{{image}}}"),
    ],
)
def test_program_flash_other_images(
    server: FakeOpenOCD,
    client: OpenOCD,
    tmp_path: Path,
    name: str,
    content: bytes,
    verify: bool,
    command: str,
) -> None:
    """Addressed images use ``program``'s own verify; ``verify=False`` none."""
    image = tmp_path / name
    image.write_bytes(content)

    client.program_flash(image, verify=verify)

    assert server.commands[0] == command.format(image=image)
    assert "flash banks" not in server.commands


@pytest.mark.parametrize(
    ("name", "content", "address", "message"),
    [
        ("fw.elf", b"\x7fELF", 0x08000000, "own load addresses"),
        ("fw.hex", b":00", 0, "own load addresses"),
        ("fw.bin", b"\x00", None, "needs an address"),
    ],
)
def test_program_flash_rejects_wrong_address(
    server: FakeOpenOCD,
    client: OpenOCD,
    tmp_path: Path,
    name: str,
    content: bytes,
    address: int | None,
    message: str,
) -> None:
    """Nothing is erased if the address does not fit the image."""
    image = tmp_path / name
    image.write_bytes(content)

    with pytest.raises(ValueError, match=message):
        client.program_flash(image, address=address)

    assert server.commands == []


def test_verify_flash_probes_unsized_banks(
    server: FakeOpenOCD, client: OpenOCD, tmp_path: Path
) -> None:
    """A bank of unknown size is probed before it is searched."""
    server.answers["flash banks"] = [
        Answer("#0 : chip.flash (x) at 0x08000000, size 0x00000000"),
        Answer(_BANKS),
    ]
    image = tmp_path / "fw.bin"
    image.write_bytes(b"\x00")

    client.verify_flash(image, address=0x08000000)

    assert "flash probe 0" in server.commands
    assert server.commands[-1] == f"flash verify_bank 0 {{{image}}} 0x0"


@pytest.mark.parametrize(
    ("address", "answer", "message"),
    [
        (0x10, Answer(), "No flash bank"),
        (0x08000000, Answer("contents differ", status=1), "contents differ"),
    ],
)
def test_verify_flash_failure(
    server: FakeOpenOCD,
    client: OpenOCD,
    tmp_path: Path,
    address: int,
    answer: Answer,
    message: str,
) -> None:
    """A mismatch or an address outside every bank raises."""
    image = tmp_path / "fw.bin"
    image.write_bytes(b"\x00")
    server.answers["flash banks"] = Answer(_BANKS)
    server.answers[f"flash verify_bank 0 {{{image}}} 0x0"] = answer

    with pytest.raises(DebugError, match=message):
        client.verify_flash(image, address=address)


def test_verify_flash_rejects_addressed_images(
    server: FakeOpenOCD, client: OpenOCD, tmp_path: Path
) -> None:
    """An ELF file cannot be compared byte by byte."""
    image = tmp_path / "fw.elf"
    image.write_bytes(b"\x7fELF")

    with pytest.raises(ValueError, match="raw binaries"):
        client.verify_flash(image, address=0)

    assert server.commands == []


def test_program_flash_missing_file(client: OpenOCD, tmp_path: Path) -> None:
    """A missing image raises before anything is erased."""
    with pytest.raises(FileNotFoundError):
        client.program_flash(tmp_path / "missing.elf")


def test_get_breakpoints(server: FakeOpenOCD, client: OpenOCD) -> None:
    """The listing is parsed."""
    server.answers["bp"] = Answer(
        "Hardware breakpoint(IVA): addr=0x00000100, len=0x2, num=0"
    )

    assert [bp.address for bp in client.get_breakpoints()] == [0x100]


# ------------------------------ Reset detection ----------------------------- #


def test_no_reset(client: OpenOCD) -> None:
    """A quiet log and clear register mean no reset."""
    client.clear_reset()

    assert client.check_reset() is False


@pytest.mark.parametrize(
    "message",
    [
        "[chip.cpu] Hart unexpectedly reset!",
        "[chip.cpu] external reset detected",
    ],
)
def test_reset_from_any_command_log_is_latched(
    server: FakeOpenOCD, client: OpenOCD, message: str
) -> None:
    """A message seen during an unrelated command is not lost."""
    server.answers["rbp all"] = Answer(log=message)

    client.remove_all_breakpoints()

    assert client.check_reset() is True
    assert client.check_reset() is True
    client.clear_reset()
    assert client.check_reset() is False


def test_riscv_reset_flag_is_read_and_acknowledged(
    server: FakeOpenOCD, client: OpenOCD
) -> None:
    """``dmstatus`` reports the reset and ``dmcontrol`` acknowledges it."""
    server.answers["riscv dmi_read 0x11"] = [Answer("0xc0c82"), Answer("0xc82")]
    server.answers["riscv dmi_read 0x10"] = Answer("0x10001")

    assert client.check_reset() is True
    assert "riscv dmi_write 0x10 0x10010001" in server.commands


def test_cortex_m_reset_flag(server: FakeOpenOCD) -> None:
    """``DHCSR.S_RESET_ST`` reports the reset."""
    server.answers["chip.cpu cget -type"] = Answer("cortex_m")
    server.answers["read_memory 0xe000edf0 32 1"] = [
        Answer("0x02030003"),
        Answer("0x00030003"),
    ]

    with OpenOCD(port=server.port) as openocd:
        assert openocd.check_reset() is True


def test_unreachable_target_raises(server: FakeOpenOCD, client: OpenOCD) -> None:
    """A check that cannot run never reports "no reset"."""
    server.answers["poll"] = Answer("polling failed", status=1)

    with pytest.raises(DebugError, match="polling failed"):
        client.check_reset(timeout=0.1)


def test_check_reset_retries(server: FakeOpenOCD, client: OpenOCD) -> None:
    """A transient poll failure is retried."""
    server.answers["poll"] = [Answer("gone", status=1), Answer()]

    assert client.check_reset() is False


@pytest.mark.parametrize("seen_before", [False, True])
def test_own_reset_is_not_reported(
    server: FakeOpenOCD, client: OpenOCD, seen_before: bool
) -> None:
    """``reset()`` neither sets nor clears the latch."""
    message = Answer(log="[chip.cpu] external reset detected")
    if seen_before:
        server.answers["rbp all"] = message
        client.remove_all_breakpoints()
    server.answers["reset run"] = message
    server.answers["poll"] = [message, Answer()]

    client.reset()

    assert client.check_reset() is seen_before


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        ("reset run", Answer("failed", "external reset detected", 1)),
        ("poll", Answer(status=1, result="gone")),
    ],
)
def test_failed_own_reset_is_not_latched(
    server: FakeOpenOCD, command: str, answer: Answer
) -> None:
    """A reset that raises does not count as a reset of the target."""
    server.answers["reset run"] = Answer(log="[chip.cpu] external reset detected")
    with OpenOCD(port=server.port, timeout=0.2) as openocd:
        server.answers[command] = answer
        with pytest.raises(DebugError):
            openocd.reset()
        server.answers["poll"] = Answer()

        assert openocd.check_reset() is False


@pytest.mark.parametrize(
    "log",
    [
        "[chip.cpu] polling failed!",
        "Polling target chip.cpu failed, trying to reexamine",
        "dtmcs scan failed on TAP",
        "libusb_bulk_write error: LIBUSB_ERROR_NO_DEVICE",
    ],
)
def test_poll_that_only_logs_a_failure_is_not_trusted(
    server: FakeOpenOCD, client: OpenOCD, log: str
) -> None:
    """A successful status with a failure in the log is retried, then raises."""
    server.answers["poll"] = Answer(log=log)

    with pytest.raises(DebugError, match="Cannot poll"):
        client.check_reset(timeout=0.1)


def test_reset_reported_after_a_failed_poll_is_returned_at_once(
    server: FakeOpenOCD, client: OpenOCD
) -> None:
    """The first check after a lost link already reports the reset."""
    server.answers["poll"] = [
        Answer(log="[chip.cpu] polling failed!"),
        Answer(log="[chip.cpu] Hart unexpectedly reset!"),
    ]

    assert client.check_reset() is True


def test_get_state_waits_for_a_successful_poll(
    server: FakeOpenOCD, client: OpenOCD
) -> None:
    """A stale state is not returned while the target is unreachable."""
    server.answers["poll"] = [Answer(log="[chip.cpu] polling failed!"), Answer()]

    assert client.get_state() is TargetState.HALTED
    assert server.commands == ["poll", "poll", "chip.cpu curstate"]
