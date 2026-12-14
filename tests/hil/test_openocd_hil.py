# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-loop tests for the OpenOCD driver.

Configure ``[openocd]`` in ``.hil.toml``, with one ``[openocd.targets.<name>]``
table per board to run every test on several targets. The tests halt and reset
the targets. Flash is only written when ``flash`` is configured. The test
program in ``tests/hil/firmware`` is meant to be flashed: with its ``elf``
configured, the tests also check that it runs.
"""

import os
import shlex
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import serial

from faultsmith.drivers.debugging import (
    DebugError,
    OpenOCD,
    OpenOCDServer,
    TargetState,
)
from tests.hil.conftest import load_hil_toml

pytestmark = pytest.mark.openocd

#: Time for the firmware to boot after a reset.
_BOOT_SECONDS: float = 1.0


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Run every test once per configured target.

    ``FAULTSMITH_HIL_OPENOCD_ARGS`` selects a single target and replaces the
    ``[openocd.targets.<name>]`` tables.

    Args:
        metafunc: The test function being collected.
    """
    if "openocd_config" not in metafunc.fixturenames:
        return
    targets: list[str] = []
    if not os.environ.get("FAULTSMITH_HIL_OPENOCD_ARGS"):
        targets = list(load_hil_toml().get("openocd", {}).get("targets", {}))
    metafunc.parametrize(
        "openocd_config",
        targets or [None],
        ids=targets or ["default"],
        indirect=True,
        scope="module",
    )


@pytest.fixture(scope="module")
def openocd_config(
    request: pytest.FixtureRequest, hil_config: dict[str, Any]
) -> dict[str, Any]:
    """Resolve the settings of one target and their environment overrides.

    A ``[openocd.targets.<name>]`` table inherits the keys of ``[openocd]``.

    Args:
        request: Carries the target name, or ``None`` without target tables.
        hil_config: Parsed ``.hil.toml``.

    Returns:
        Settings with at least a non-empty ``args`` list.
    """
    config = dict(hil_config.get("openocd", {}))
    targets = config.pop("targets", {})
    if request.param is not None:
        config.update(targets[request.param])
    if args := os.environ.get("FAULTSMITH_HIL_OPENOCD_ARGS"):
        config["args"] = shlex.split(args)
    if executable := os.environ.get("FAULTSMITH_HIL_OPENOCD_EXECUTABLE"):
        config["executable"] = executable
    if address := os.environ.get("FAULTSMITH_HIL_OPENOCD_RAM_ADDRESS"):
        config["ram_address"] = int(address, 0)
    if not config.get("args"):
        pytest.skip("OpenOCD HIL not configured: set [openocd].args in .hil.toml.")
    return config


@pytest.fixture(scope="module")
def target(openocd_config: dict[str, Any]) -> Iterator[OpenOCD]:
    """Yield a connected client and leave the target running afterwards.

    Args:
        openocd_config: Resolved settings.

    Yields:
        OpenOCD: The connected client.
    """
    server = OpenOCDServer(
        openocd_config["args"],
        executable=openocd_config.get("executable", "openocd"),
    )
    with OpenOCD(server=server) as openocd:
        try:
            yield openocd
        finally:
            openocd.remove_all_breakpoints()
            openocd.reset("run")


def test_halt_step_resume(target: OpenOCD) -> None:
    """The execution state follows the flow control commands."""
    target.reset("halt")
    assert target.get_state() is TargetState.HALTED
    target.step()
    target.wait_for_halt(1.0)
    target.resume()
    assert target.get_state() is TargetState.RUNNING
    with pytest.raises(TimeoutError):
        target.wait_for_halt(0.2)
    target.halt()
    assert target.is_halted


def test_register_and_breakpoint(target: OpenOCD) -> None:
    """A register is read and a hardware breakpoint round-trips."""
    target.halt()
    address = target.read_register("pc")

    target.set_breakpoint(address)
    assert [bp.address for bp in target.get_breakpoints()] == [address]
    target.remove_breakpoint(address)
    assert target.get_breakpoints() == []


def test_breakpoint_hit(target: OpenOCD) -> None:
    """A hardware breakpoint halts the target at its address."""
    target.reset("halt")
    start = target.read_register("pc")
    target.step()
    target.wait_for_halt(1.0)
    address = target.read_register("pc")
    assert address != start

    target.reset("halt")
    target.set_breakpoint(address)
    try:
        target.resume()
        target.wait_for_halt(5.0)
        assert target.read_register("pc") == address
    finally:
        target.remove_breakpoint(address)


def test_register_write(target: OpenOCD) -> None:
    """A written register reads back and is restored."""
    target.reset("halt")
    original = target.read_register("pc")
    try:
        target.write_register("pc", original + 4)
        assert target.read_register("pc") == original + 4
    finally:
        target.write_register("pc", original)


def _pulse_reset_line(port: str) -> None:
    """Reset an ESP32 board through the RTS line of its serial port.

    Args:
        port: Serial device of the board.
    """
    link = serial.serial_for_url(port, do_not_open=True)
    link.dtr = False
    link.rts = False
    link.open()
    try:
        link.rts = True
        time.sleep(0.1)
        link.rts = False
    finally:
        link.close()


def test_reset_detection(target: OpenOCD, openocd_config: dict[str, Any]) -> None:
    """A reset the target performs is detected, the client's own is not."""
    target.reset("run")
    time.sleep(_BOOT_SECONDS)
    target.clear_reset(timeout=5.0)
    assert target.check_reset(timeout=5.0) is False
    target.reset("run")
    assert target.check_reset(timeout=5.0) is False

    trigger = openocd_config.get("reset_write")
    port = openocd_config.get("reset_serial")
    if trigger is None and port is None:
        pytest.skip("Set [openocd].reset_write or reset_serial to test a real reset.")
    time.sleep(_BOOT_SECONDS)
    if port is not None:
        _pulse_reset_line(port)
    elif trigger is not None:
        address, bits = trigger
        target.write_word(address, target.read_word(address) | bits)
    time.sleep(_BOOT_SECONDS)
    assert target.check_reset(timeout=5.0) is True


def test_flash_and_verify(
    target: OpenOCD, openocd_config: dict[str, Any], tmp_path: Path
) -> None:
    """Images are programmed over other data and compared."""
    images = openocd_config.get("flash")
    if not images:
        pytest.skip("Set [openocd].flash to enable the flash test (overwrites).")
    path, address = images[-1]
    original = Path(path).read_bytes()

    # Other data first, so that programming the images has to change the flash.
    noise = tmp_path / "noise.bin"
    noise.write_bytes(os.urandom(len(original)))
    target.program_flash(noise, address=address)
    target.verify_flash(noise, address=address)
    with pytest.raises(DebugError, match="differ"):
        target.verify_flash(path, address=address)

    for image, offset in images:
        target.program_flash(image, address=offset)
        target.verify_flash(image, address=offset)
    assert target.get_state() is TargetState.HALTED
    with pytest.raises(DebugError, match="differ"):
        target.verify_flash(noise, address=address)

    changed = bytearray(original)
    changed[len(changed) // 2] ^= 0x01
    wrong = tmp_path / "changed.bin"
    wrong.write_bytes(changed)
    with pytest.raises(DebugError, match="differ"):
        target.verify_flash(wrong, address=address)


def _symbol_address(nm: str, elf: str, name: str) -> int:
    """Look up the address of a symbol in an ELF file.

    Args:
        nm: ``nm`` executable of the target's toolchain.
        elf: ELF file.
        name: Symbol name.

    Returns:
        The address.

    Raises:
        LookupError: If ``elf`` has no such symbol.
    """
    output = subprocess.run(
        [nm, elf], check=True, capture_output=True, text=True
    ).stdout
    for line in output.splitlines():
        fields = line.split()
        if fields[-1:] == [name]:
            return int(fields[0], 16)
    raise LookupError(f"No symbol {name!r} in {elf}.")


def test_flashed_firmware_runs(target: OpenOCD, openocd_config: dict[str, Any]) -> None:
    """The programmed test firmware boots and executes its main loop."""
    images = openocd_config.get("flash")
    elf = openocd_config.get("elf")
    if not images or not elf:
        pytest.skip("Set [openocd].flash and elf to run the flashed test firmware.")
    nm = openocd_config.get("nm", "riscv32-esp-elf-nm")
    tick = _symbol_address(nm, elf, "faultsmith_tick")
    counter = _symbol_address(nm, elf, "faultsmith_counter")
    for image, offset in images:
        target.program_flash(image, address=offset)

    target.reset("halt")
    target.set_breakpoint(tick)
    try:
        target.resume()
        target.wait_for_halt(10.0)
        assert target.read_register("pc") == tick
        assert target.read_word(counter) == 0
        target.resume()
        target.wait_for_halt(5.0)
        assert target.read_word(counter) == 1
    finally:
        target.remove_breakpoint(tick)


def test_memory_round_trip(target: OpenOCD, openocd_config: dict[str, Any]) -> None:
    """A RAM word is written, read back and restored."""
    address = openocd_config.get("ram_address")
    if address is None:
        pytest.skip("Set [openocd].ram_address to enable the memory write test.")
    target.halt()
    original = target.read_word(address)
    try:
        target.write_word(address, original ^ 0xFFFFFFFF)
        assert target.read_word(address) == original ^ 0xFFFFFFFF
    finally:
        target.write_word(address, original)


def test_memory_block_round_trip(
    target: OpenOCD, openocd_config: dict[str, Any]
) -> None:
    """A byte-wide block is written, read back and restored."""
    address = openocd_config.get("ram_address")
    if address is None:
        pytest.skip("Set [openocd].ram_address to enable the memory write test.")
    target.halt()
    original = target.read_memory(address, 64, width=8)
    pattern = bytes((37 * index + 1) % 256 for index in range(64))
    try:
        target.write_memory(address, pattern, width=8)
        assert target.read_memory(address, 64, width=8) == pattern
        assert target.read_word(address) == int.from_bytes(pattern[:4], "little")
    finally:
        target.write_memory(address, original, width=8)
