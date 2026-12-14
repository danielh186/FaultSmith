# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-loop (HIL) tests for SCPI transports and :class:`SCPIClient`."""

from __future__ import annotations

import pytest

from faultsmith.devices.abstract import (
    SCPIDevice,
    TCPConnectable,
    USBTMCConnectable,
)
from faultsmith.drivers.communication.scpi import (
    SCPIClient,
    SCPICommandError,
    SCPIIdentity,
    SCPISocketTransport,
    SCPITransport,
    SCPIUSBTMCTransport,
    SCPIVISATransport,
)
from faultsmith.drivers.misc.usb_utils import USBPort
from tests.hil.conftest import SCPIHILConfig, wait_for_usbtmc_ready

pytestmark = pytest.mark.hil


class _GenericDualSCPIDevice(SCPIDevice, TCPConnectable, USBTMCConnectable):
    """Minimal dual-interface :class:`SCPIDevice` for HIL verification."""


def _resolve_usbtmc_target(cfg: SCPIHILConfig) -> USBPort | str | None:
    """Resolve the USBTMC target from ``cfg``, or ``None`` if unconfigured.

    Args:
        cfg: Resolved SCPI HIL configuration.

    Returns:
        :class:`USBPort`, explicit ``/dev/usbtmc*`` path, or ``None``.
    """
    if cfg.usbtmc_path:
        return cfg.usbtmc_path
    if cfg.usb_vid or cfg.usb_pid or cfg.usb_serial:
        return USBPort.find(
            vendor_id=cfg.usb_vid or None,
            product_id=cfg.usb_pid or None,
            serial=cfg.usb_serial or None,
        )
    return None


def _build_transport(mode: str, cfg: SCPIHILConfig) -> SCPITransport:
    """Build a disconnected :class:`SCPITransport` for ``mode`` or skip.

    Args:
        mode: One of ``"tcp"``, ``"usbtmc"``, ``"visa_network"``,
            ``"visa_socket"``, or ``"visa_usb"``.
        cfg: Resolved SCPI HIL configuration.

    Returns:
        Configured disconnected transport.
    """
    if mode == "tcp":
        if not cfg.host:
            pytest.skip("TCP SCPI host not configured.")
        return SCPISocketTransport(cfg.host, cfg.port, timeout=3.0)
    if mode == "usbtmc":
        target = _resolve_usbtmc_target(cfg)
        if target is None:
            pytest.skip("USBTMC SCPI device not configured.")
        wait_for_usbtmc_ready(target)
        return SCPIUSBTMCTransport(target, timeout=3.0)
    if mode == "visa_network":
        if not cfg.visa_resource:
            pytest.skip("VISA network resource string not configured.")
        pytest.importorskip("pyvisa")
        return SCPIVISATransport(
            cfg.visa_resource, backend=cfg.visa_backend, timeout=3.0
        )
    if mode == "visa_socket":
        if not cfg.host:
            pytest.skip("TCP SCPI host not configured for VISA SOCKET.")
        pytest.importorskip("pyvisa")
        return SCPIVISATransport(
            f"TCPIP0::{cfg.host}::{cfg.port}::SOCKET",
            backend=cfg.visa_backend,
            timeout=3.0,
        )
    if mode == "visa_usb":
        if not cfg.visa_usb_resource:
            pytest.skip("VISA USB resource string not configured.")
        pytest.importorskip("pyvisa")
        return SCPIVISATransport(
            cfg.visa_usb_resource, backend=cfg.visa_backend, timeout=3.0
        )
    raise ValueError(f"Unknown transport mode: {mode!r}")


def _exercise_scpi_client(transport: SCPITransport) -> SCPIIdentity:
    """Run core :class:`SCPIClient` checks on ``transport`` and return identity.

    Args:
        transport: Disconnected SCPI transport to verify.

    Returns:
        Verified :class:`SCPIIdentity` of the instrument.
    """
    with SCPIClient(transport) as scpi:
        idn = scpi.identify()
        assert idn.manufacturer
        assert idn.model
        assert scpi.query_int("*OPC?") in {0, 1}

        # Live timeout update while connected.
        scpi.timeout = 4.0
        assert scpi.timeout == 4.0

        # Clear any pre-existing error queue entries, then confirm clean queue.
        scpi.clear_status()
        scpi.check_errors()

        # Deliberately send an invalid command and confirm error-queue handling.
        scpi.write(":FAULTSMITH:NONEXISTENT:CMD")
        with pytest.raises(SCPICommandError) as exc_info:
            scpi.check_errors()
        assert exc_info.value.errors[0].is_error is True
        scpi.clear_status()
        scpi.check_errors()
    return idn


@pytest.mark.parametrize(
    "mode",
    ["tcp", "usbtmc", "visa_network", "visa_socket", "visa_usb"],
)
def test_scpi_transport_client_operations(
    mode: str, scpi_hil_config: SCPIHILConfig
) -> None:
    """Verify :class:`SCPIClient` operations across every configured transport.

    Args:
        mode: Transport mode under test.
        scpi_hil_config: Resolved SCPI HIL configuration fixture.
    """
    transport = _build_transport(mode, scpi_hil_config)
    idn = _exercise_scpi_client(transport)

    # Also verify SCPIDevice lifecycle wrapper on the same transport.
    dev = _GenericDualSCPIDevice(_build_transport(mode, scpi_hil_config))
    with dev:
        assert dev.identity is not None
        assert dev.identity.raw == idn.raw
        dev.check_errors()


def test_scpi_transports_match_same_instrument(
    scpi_hil_config: SCPIHILConfig,
) -> None:
    """Verify all configured transports report identical ``*IDN?`` strings.

    Args:
        scpi_hil_config: Resolved SCPI HIL configuration fixture.
    """
    identities: dict[str, SCPIIdentity] = {}
    for mode in ("tcp", "usbtmc", "visa_network", "visa_socket", "visa_usb"):
        try:
            transport = _build_transport(mode, scpi_hil_config)
        except pytest.skip.Exception:
            continue
        with SCPIClient(transport) as scpi:
            identities[mode] = scpi.identify()

    if len(identities) < 2:
        pytest.skip("At least two transports must be configured for comparison.")

    reference = next(iter(identities.values()))
    for mode, idn in identities.items():
        assert idn == reference, f"{mode} reported {idn!r}, expected {reference!r}"
