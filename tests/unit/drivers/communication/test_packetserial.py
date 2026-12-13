# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.serial.packetserial`."""

from __future__ import annotations

import ctypes
import threading
from typing import Any, override

import pytest

from faultsmith.core import NotConnectedError, error_origin
from faultsmith.drivers.communication.serial import (
    RESET_SEQUENCE,
    SIMPLE_ACK,
    PacketDataStruct,
    PacketSerial,
    SerialInterface,
    cobs_decode,
    cobs_encode,
    crc8,
    decode_packet,
    encode_packet,
    parse_command_byte,
    parse_packet_data,
)


class _FakeTransport(SerialInterface):
    """Minimal in-memory :class:`SerialInterface` for :class:`PacketSerial` tests."""

    def __init__(self) -> None:
        super().__init__("/dev/ttyPACKET0", use_rx_thread=False, read_timeout=0.5)
        self.hw_open = False
        self.rx_buf = bytearray()
        self.tx_buf = bytearray()
        self.lock = threading.Lock()

    def push_rx(self, data: bytes) -> None:
        """Append bytes to the fake receive buffer."""
        with self.lock:
            self.rx_buf.extend(data)

    @override
    def _hardware_connect(self) -> None:
        self.hw_open = True

    @override
    def _hardware_disconnect(self) -> None:
        self.hw_open = False

    @override
    def _hardware_is_connected(self) -> bool:
        return self.hw_open

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        with self.lock:
            take = len(self.rx_buf) if num is None else min(num, len(self.rx_buf))
            chunk = bytes(self.rx_buf[:take])
            del self.rx_buf[:take]
            return chunk

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        with self.lock:
            self.tx_buf.extend(data)
        return len(data)

    @override
    def _hardware_in_waiting(self) -> int:
        with self.lock:
            return len(self.rx_buf)

    @override
    def _hardware_out_waiting(self) -> int:
        return 0

    @override
    def _hardware_flush_input(self) -> None:
        with self.lock:
            self.rx_buf.clear()

    @override
    def _hardware_flush_output(self) -> None:
        with self.lock:
            self.tx_buf.clear()


@pytest.fixture
def packet_bus(request: pytest.FixtureRequest) -> tuple[_FakeTransport, PacketSerial]:
    """Return a connected fake transport and ``PacketSerial`` instance.

    Args:
        request: Pytest fixture request used to register cleanup.

    Returns:
        Connected transport and protocol driver pair.
    """
    transport = _FakeTransport()
    transport.connect()
    request.addfinalizer(
        lambda: transport.disconnect() if transport.is_connected else None
    )
    return transport, PacketSerial(transport)


class TestPurePacketCodec:
    """Deterministic unit tests for COBS, CRC-8, and packet framing."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (b"", b""),
            (b"\x00", b"\x01\x01"),
            (b"\x00\x00\x00", b"\x01\x01\x01\x01"),
            (b"\x11\x00\x22", b"\x02\x11\x02\x22"),
            (b"\x11\x22\x33\x44", b"\x05\x11\x22\x33\x44"),
            (bytes(range(1, 255)), b"\xff" + bytes(range(1, 255))),
            (bytes(range(1, 256)), b"\xff" + bytes(range(1, 255)) + b"\x02\xff"),
            (bytes(254) + b"\x01", b"\x01" * 254 + b"\x02\x01"),
            (
                b"\x01" * 253 + b"\x00\x05",
                b"\xfe" + b"\x01" * 253 + b"\x02\x05",
            ),
            (
                b"\x01" * 254 + b"\x00",
                b"\xff" + b"\x01" * 254 + b"\x01\x01",
            ),
            (
                b"\x01" * 254 + b"\x00\x05",
                b"\xff" + b"\x01" * 254 + b"\x01\x02\x05",
            ),
            (
                b"\x01" * 254 + b"\x00\x00",
                b"\xff" + b"\x01" * 254 + b"\x01\x01\x01",
            ),
            (
                b"\x01" * 255 + b"\x00",
                b"\xff" + b"\x01" * 254 + b"\x02\x01\x01",
            ),
            (
                b"\x01" * 508 + b"\x00\x05",
                b"\xff" + b"\x01" * 254 + b"\xff" + b"\x01" * 254 + b"\x01\x02\x05",
            ),
        ],
    )
    def test_cobs_roundtrip_and_known_vectors(
        self, raw: bytes, expected: bytes
    ) -> None:
        """Verify COBS encoding/decoding matches reference vectors and round-trips.

        Args:
            raw: Unencoded payload bytes.
            expected: Expected COBS-encoded byte sequence.
        """
        encoded = cobs_encode(raw)
        assert encoded == expected
        assert 0 not in encoded
        assert cobs_decode(encoded) == raw

    def test_encode_decode_packet_zero_after_full_cobs_block(self) -> None:
        """Verify packet framing round-trips a zero byte after 254 non-zero bytes."""
        for payload in (b"\x01" * 254 + b"\x00", b"\x01" * 254 + b"\x00\x05"):
            frame = encode_packet("k", payload)
            assert decode_packet(frame) == (ord("k"), payload)

    @pytest.mark.parametrize("bad_cobs", [b"\x00\x01", b"\x05\x01\x02"])
    def test_cobs_decode_rejects_malformed_frames(self, bad_cobs: bytes) -> None:
        """Verify zero code bytes and truncated blocks raise ``ValueError``.

        Args:
            bad_cobs: Invalid COBS-encoded input.
        """
        with pytest.raises(ValueError):
            cobs_decode(bad_cobs)

    def test_crc8_matches_known_values(self) -> None:
        """Verify CRC-8 (poly ``0x4D``) produces deterministic expected bytes."""
        assert crc8(b"") == 0x00
        assert crc8(b"abc") == 18
        assert crc8(b"\x01\x02\x03\x04") != crc8(b"\x01\x02\x03\x05")

    def test_parse_command_byte_validation(self) -> None:
        """Verify command byte conversion accepts 1..255 and rejects invalid inputs."""
        assert parse_command_byte("p") == ord("p")
        assert parse_command_byte(255) == 255

        bad_types: tuple[Any, ...] = (True, False, 1.5, b"p")
        for bad_type in bad_types:
            with pytest.raises(TypeError):
                parse_command_byte(bad_type)

        for bad_val in (0, -1, 256, "", "ab", "\u0100"):
            with pytest.raises(ValueError):
                parse_command_byte(bad_val)

    def test_encode_and_decode_signal_empty_and_payload_packets(self) -> None:
        """Verify ``data=None`` vs ``data=b""`` vs arbitrary binary payloads."""
        sig = encode_packet("p")
        assert sig == b"p\x00"
        assert decode_packet(sig) == (ord("p"), None)

        empty_payload = encode_packet("p", b"")
        assert len(empty_payload) == 4  # cmd + cobs([crc8(b"")]) + 0x00
        assert decode_packet(empty_payload) == (ord("p"), b"")

        payload = b"\x00\x01\x00\xff" * 80
        wire = encode_packet(0x42, payload)
        assert wire.endswith(b"\x00")
        assert 0x00 not in wire[:-1]
        assert decode_packet(wire) == (0x42, payload)

    def test_decode_packet_rejects_corrupt_frames(self) -> None:
        """Verify ``decode_packet`` rejects bad framing, empty bodies, and bad CRCs."""
        valid = bytearray(encode_packet("k", b"secret"))
        valid[-2] ^= 0x01  # corrupt COBS/CRC byte
        with pytest.raises(ValueError):
            decode_packet(bytes(valid))

        # Construct a valid COBS block with wrong CRC byte explicitly
        bad_crc_frame = (
            b"k" + cobs_encode(b"hi" + bytes([crc8(b"hi") ^ 0xFF])) + b"\x00"
        )
        with pytest.raises(ValueError, match="CRC mismatch"):
            decode_packet(bad_crc_frame)

        for bad_frame in (b"", b"abc", b"\x00", b"a\x00b\x00", b"k\x01\x00"):
            with pytest.raises(ValueError):
                decode_packet(bad_frame)

    def test_parse_packet_data_struct(self) -> None:
        """Verify ``PacketDataStruct`` and ``parse_packet_data`` unpack bytes."""
        fields = [
            ("buf", ctypes.c_uint8 * 3),
            ("count", ctypes.c_uint16),
            ("tag", ctypes.c_char * 4),
            ("words", ctypes.c_uint16 * 2),
        ]

        class _Sample(PacketDataStruct):
            _fields_ = fields

        raw = (
            bytes([1, 2, 3])
            + (1025).to_bytes(2, "little")
            + b"TAG\x00"
            + ((10).to_bytes(2, "little") + (20).to_bytes(2, "little"))
        )
        parsed = parse_packet_data(raw, fields)
        assert parsed == {
            "buf": b"\x01\x02\x03",
            "count": 1025,
            "tag": b"TAG",
            "words": [10, 20],
        }
        assert _Sample.from_buffer_copy(raw).as_dict() == parsed

        with pytest.raises(ValueError, match="None"):
            parse_packet_data(None, fields)
        with pytest.raises(ValueError, match="too short"):
            parse_packet_data(b"\x01", fields)


class TestPacketSerialDriver:
    """Unit tests for :class:`PacketSerial` transport interactions."""

    def test_properties_and_disconnected_transport(self) -> None:
        """Verify properties and ``NotConnectedError`` propagation."""
        transport = _FakeTransport()
        pkt = PacketSerial(transport, flush_on_err=False)
        assert pkt.interface is transport
        assert pkt.flush_on_err is False
        with pytest.raises(NotConnectedError):
            pkt.send_packet("p")

    def test_send_and_receive_packet_and_ack(
        self, packet_bus: tuple[_FakeTransport, PacketSerial]
    ) -> None:
        """Verify ``send_packet``, ``send_ack``, ``read_packet``, and ``wait_ack``."""
        transport, pkt = packet_bus
        pkt.send_packet("p", b"\x10\x00\x20")
        pkt.send_ack("a")
        assert transport.tx_buf == encode_packet("p", b"\x10\x00\x20") + b"a\x00"

        transport.push_rx(encode_packet("r", b"DATA\x00"))
        assert pkt.read_packet(timeout=0.1) == (ord("r"), b"DATA\x00")

        transport.push_rx(SIMPLE_ACK)
        pkt.wait_ack(timeout=0.1)

        transport.push_rx(b"a\x00")
        pkt.wait_ack("a", timeout=0.1)

    def test_read_packet_detects_reset_sequence_and_empty_frame_error(
        self, packet_bus: tuple[_FakeTransport, PacketSerial]
    ) -> None:
        """Verify reset marker returns ``(0, None)`` and bare 0x00 raises."""
        transport, pkt = packet_bus
        transport.push_rx(RESET_SEQUENCE + b"x\x00")
        assert pkt.read_packet(timeout=0.1) == (0, None)
        assert pkt.read_packet(timeout=0.1) == (ord("x"), None)

        transport.push_rx(b"\x00trailing")
        with pytest.raises(ValueError, match="empty packet"):
            pkt.read_packet(timeout=0.02)
        assert transport.rx_buf == bytearray()  # flushed on error

    def test_read_until_reset_and_error_flushing(
        self, packet_bus: tuple[_FakeTransport, PacketSerial]
    ) -> None:
        """Verify ``read_until_reset`` and buffer flushing on timeouts/violations."""
        transport, pkt = packet_bus
        transport.push_rx(b"junk" + RESET_SEQUENCE)
        pkt.read_until_reset(timeout=0.1)

        transport.push_rx(b"partial")
        with pytest.raises(TimeoutError) as exc_info:
            pkt.read_until_reset(timeout=0.02)
        assert error_origin(exc_info.value) is transport
        assert transport.rx_buf == bytearray()

        transport.push_rx(b"unexpected\x00")
        with pytest.raises(ValueError, match="Protocol violation"):
            pkt.wait_ack(timeout=0.1)
        assert transport.rx_buf == bytearray()

        transport.push_rx(b"incomplete")
        with pytest.raises(TimeoutError):
            pkt.read_packet(timeout=0.02)
        assert transport.rx_buf == bytearray()

        with pytest.raises(TimeoutError):
            pkt.wait_ack("a", timeout=0.02)

        with pytest.raises(ValueError, match="CRC mismatch"):
            transport.push_rx(
                b"k" + cobs_encode(b"x" + bytes([crc8(b"x") ^ 0xFF])) + b"\x00"
            )
            pkt.read_packet(timeout=0.1)
        assert transport.rx_buf == bytearray()

        no_flush_pkt = PacketSerial(transport, flush_on_err=False)
        bad_crc = b"k" + cobs_encode(b"x" + bytes([crc8(b"x") ^ 0xFF])) + b"\x00"
        transport.push_rx(bad_crc + b"next")
        with pytest.raises(ValueError, match="CRC mismatch"):
            no_flush_pkt.read_packet(timeout=0.1)
        assert transport.read_bytes(timeout=0.0) == b"next"
