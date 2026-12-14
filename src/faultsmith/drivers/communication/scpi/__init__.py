# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""SCPI / IEEE 488.2 protocol client and transports for FaultSmith."""

from __future__ import annotations

__doc_title__ = "SCPI"

from .client import SCPIClient as SCPIClient
from .errors import SCPICommandError as SCPICommandError
from .errors import SCPIError as SCPIError
from .errors import SCPIErrorEntry as SCPIErrorEntry
from .protocol import SCPIIdentity as SCPIIdentity
from .protocol import encode_binary_block as encode_binary_block
from .protocol import extract_binary_block as extract_binary_block
from .protocol import parse_binary_block_header as parse_binary_block_header
from .protocol import parse_error_entry as parse_error_entry
from .protocol import parse_idn as parse_idn
from .protocol import parse_scpi_bool as parse_scpi_bool
from .protocol import parse_scpi_float as parse_scpi_float
from .protocol import parse_scpi_float_list as parse_scpi_float_list
from .protocol import parse_scpi_int as parse_scpi_int
from .serial_transport import SCPISerialTransport as SCPISerialTransport
from .socket_transport import DEFAULT_SCPI_PORT as DEFAULT_SCPI_PORT
from .socket_transport import SCPISocketTransport as SCPISocketTransport
from .transport import SCPITransport as SCPITransport
from .transport import SCPITransportKind as SCPITransportKind
from .usbtmc_transport import SCPIUSBTMCTransport as SCPIUSBTMCTransport
from .visa_transport import SCPIVISATransport as SCPIVISATransport
from .visa_transport import list_visa_resources as list_visa_resources
