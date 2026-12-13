# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Serial transport interfaces, implementations, and packet framing."""

from __future__ import annotations

__doc_title__ = "Serial"

from .cwlite import CWLiteSerial as CWLiteSerial
from .linux_tty import LinuxTTY as LinuxTTY
from .packetserial import (
    CRC8_POLY as CRC8_POLY,
)
from .packetserial import (
    FRAME_BYTE as FRAME_BYTE,
)
from .packetserial import (
    RESET_SEQUENCE as RESET_SEQUENCE,
)
from .packetserial import (
    SIMPLE_ACK as SIMPLE_ACK,
)
from .packetserial import (
    CommandType as CommandType,
)
from .packetserial import (
    PacketDataStruct as PacketDataStruct,
)
from .packetserial import (
    PacketSerial as PacketSerial,
)
from .packetserial import (
    cobs_decode as cobs_decode,
)
from .packetserial import (
    cobs_encode as cobs_encode,
)
from .packetserial import (
    crc8 as crc8,
)
from .packetserial import (
    decode_packet as decode_packet,
)
from .packetserial import (
    encode_packet as encode_packet,
)
from .packetserial import (
    parse_command_byte as parse_command_byte,
)
from .packetserial import (
    parse_packet_data as parse_packet_data,
)
from .serial_base import OverflowStrategy as OverflowStrategy
from .serial_base import ParityMode as ParityMode
from .serial_base import SerialError as SerialError
from .serial_base import SerialInterface as SerialInterface
