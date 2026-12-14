# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Check the firmware C sources against the Python PacketSerial implementation."""

import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

from faultsmith import firmware
from faultsmith.drivers.communication.serial import (
    RESET_SEQUENCE,
    crc8,
    decode_packet,
    encode_packet,
)

_CC = shutil.which("cc")
_CFLAGS = ["-std=c99", "-Wall", "-Wextra", "-Wpedantic", "-Werror"]
_OK, _ERR_ARG, _ERR_FRAME, _ERR_CRC, _ERR_OVERFLOW, _ERR_UNEXPECTED = range(6)

pytestmark = pytest.mark.skipif(_CC is None, reason="no C compiler available")

#: Payloads covering zeros and the 254 byte COBS block boundary.
_PAYLOADS = [
    b"",
    b"\x00",
    b"\x01\x02",
    b"\x11\x00\x22\x00",
    bytes(300),
    *[b"\xaa" * n for n in (252, 253, 254, 255, 508, 509)],
    *[b"\xaa" * n + b"\x00" for n in (253, 254)],
    bytes(range(256)) * 3,
]


@pytest.fixture(scope="module")
def lib(tmp_path_factory: pytest.TempPathFactory) -> ctypes.CDLL:
    """Compile the firmware sources with the test harness and load them.

    Args:
        tmp_path_factory: Pytest factory for temporary directories.

    Returns:
        The loaded shared library.
    """
    include = firmware.get_include()
    output = tmp_path_factory.mktemp("firmware") / "harness.so"
    subprocess.run(
        [
            str(_CC),
            *_CFLAGS,
            "-shared",
            "-fPIC",
            f"-I{include}",
            str(include / "fsmith_packetserial.c"),
            str(Path(__file__).with_name("harness.c")),
            "-o",
            str(output),
        ],
        check=True,
    )
    library = ctypes.CDLL(str(output))
    library.harness_take.restype = ctypes.c_size_t
    library.harness_unread.restype = ctypes.c_size_t
    library.fsmith_crc8.restype = ctypes.c_uint8
    return library


def _sent(lib: ctypes.CDLL) -> bytes:
    """Return and clear the bytes written by the firmware.

    Args:
        lib: Loaded harness library.

    Returns:
        Bytes passed to ``fsmith_putch``.
    """
    out = ctypes.create_string_buffer(2048)
    length = lib.harness_take(out)
    return out.raw[:length]


def _read(
    lib: ctypes.CDLL, wire: bytes, capacity: int = 1024
) -> tuple[int, int, bytes]:
    """Feed ``wire`` to the firmware and read one packet.

    Args:
        lib: Loaded harness library.
        wire: Bytes returned by ``fsmith_getch``.
        capacity: Size of the payload buffer. Defaults to ``1024``.

    Returns:
        Tuple of status, command byte and payload.
    """
    lib.harness_load(wire, ctypes.c_size_t(len(wire)))
    cmd = ctypes.c_uint8()
    buf = ctypes.create_string_buffer(capacity or 1)
    length = ctypes.c_size_t()
    status = lib.fsmith_read_packet(
        ctypes.byref(cmd), buf, ctypes.c_size_t(capacity), ctypes.byref(length)
    )
    return status, cmd.value, buf.raw[: length.value]


@pytest.mark.parametrize("payload", _PAYLOADS)
def test_sent_frames_match_python_encoder(lib: ctypes.CDLL, payload: bytes) -> None:
    """Verify that the firmware encodes data packets exactly like the host."""
    lib.harness_load(b"", ctypes.c_size_t(0))
    status = lib.fsmith_send_packet(ord("d"), payload, ctypes.c_size_t(len(payload)))
    frame = _sent(lib)

    assert status == _OK
    assert frame == encode_packet("d", payload)
    assert decode_packet(frame) == (ord("d"), payload)


@pytest.mark.parametrize("payload", _PAYLOADS)
def test_reads_python_frames(lib: ctypes.CDLL, payload: bytes) -> None:
    """Verify that the firmware decodes data packets built by the host."""
    result = _read(lib, encode_packet("d", payload), capacity=len(payload))

    assert result == (_OK, ord("d"), payload)
    assert lib.harness_unread() == 0


@pytest.mark.parametrize(
    ("wire", "expected_cmd"), [(encode_packet("s"), ord("s")), (b"\x00", 0)]
)
def test_reads_signal_and_simple_ack(
    lib: ctypes.CDLL, wire: bytes, expected_cmd: int
) -> None:
    """Verify signal packets and the generic ACK."""
    assert _read(lib, wire) == (_OK, expected_cmd, b"")


@pytest.mark.parametrize(
    ("wire", "capacity", "expected"),
    [
        (b"d\x05\x01\x00", 8, _ERR_FRAME),
        (b"d\x01\x00", 8, _ERR_FRAME),
        (b"d\x03\x01\x01\x00", 8, _ERR_CRC),
        (encode_packet("d", b"123"), 2, _ERR_OVERFLOW),
    ],
)
def test_broken_frames_are_rejected_and_consumed(
    lib: ctypes.CDLL, wire: bytes, capacity: int, expected: int
) -> None:
    """Verify error codes and that the next frame is still readable."""
    status, _cmd, payload = _read(lib, wire, capacity)

    assert status == expected
    assert payload == b""
    assert lib.harness_unread() == 0


def test_control_frames(lib: ctypes.CDLL) -> None:
    """Verify reset marker, signals, ACKs and the rejected command ``0x00``."""
    lib.harness_load(b"", ctypes.c_size_t(0))
    lib.fsmith_send_reset()
    assert _sent(lib) == RESET_SEQUENCE

    assert lib.fsmith_send_signal(ord("k")) == _OK
    lib.fsmith_send_simple_ack()
    assert _sent(lib) == encode_packet("k") + b"\x00"

    assert lib.fsmith_send_signal(0) == _ERR_ARG
    assert lib.fsmith_send_packet(0, b"", ctypes.c_size_t(0)) == _ERR_ARG
    assert _sent(lib) == b""


@pytest.mark.parametrize(
    ("wire", "awaited", "expected"),
    [
        (encode_packet("r"), ord("r"), _OK),
        (b"\x00", 0, _OK),
        (encode_packet("x"), ord("r"), _ERR_UNEXPECTED),
        (encode_packet("r", b"1"), ord("r"), _ERR_UNEXPECTED),
    ],
)
def test_wait_ack(lib: ctypes.CDLL, wire: bytes, awaited: int, expected: int) -> None:
    """Verify that only the awaited ACK is accepted."""
    lib.harness_load(wire, ctypes.c_size_t(len(wire)))

    assert lib.fsmith_wait_ack(awaited) == expected


def test_crc_matches_python(lib: ctypes.CDLL) -> None:
    """Verify that both implementations compute the same checksum."""
    data = bytes(range(256))

    assert lib.fsmith_crc8(0, data, ctypes.c_size_t(len(data))) == crc8(data)


def test_example_compiles(tmp_path: Path) -> None:
    """Verify that the exported example builds into a program without warnings."""
    files = firmware.export(tmp_path)

    subprocess.run(
        [
            str(_CC),
            *_CFLAGS,
            *[str(path) for path in files if path.suffix == ".c"],
            "-o",
            str(tmp_path / "example"),
        ],
        check=True,
    )
