# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Hardware-in-the-loop (HIL) tests for :class:`RigolDHO` across transports."""

from __future__ import annotations

import pytest

from faultsmith.devices.rigol_dho import RigolDHO
from faultsmith.drivers.misc.usb_utils import USBPort
from tests.hil.conftest import SCPIHILConfig, wait_for_usbtmc_ready

pytestmark = pytest.mark.hil


def _build_rigol_device(mode: str, cfg: SCPIHILConfig) -> RigolDHO:
    """Construct a disconnected :class:`RigolDHO` for ``mode`` or skip.

    Args:
        mode: One of ``"tcp"``, ``"usbtmc"``, ``"visa_vxi11"``,
            ``"visa_socket"``, or ``"visa_usb"``.
        cfg: Resolved SCPI HIL configuration.

    Returns:
        Disconnected :class:`RigolDHO` instance.
    """
    if mode == "tcp":
        if not cfg.host:
            pytest.skip("TCP SCPI host not configured.")
        return RigolDHO.from_tcp(cfg.host, port=cfg.port, timeout=3.0)
    if mode == "usbtmc":
        if cfg.usbtmc_path:
            wait_for_usbtmc_ready(cfg.usbtmc_path)
            return RigolDHO.from_usbtmc(cfg.usbtmc_path, timeout=3.0)
        if cfg.usb_vid or cfg.usb_pid or cfg.usb_serial:
            port = USBPort.find(
                vendor_id=cfg.usb_vid or None,
                product_id=cfg.usb_pid or None,
                serial=cfg.usb_serial or None,
            )
            wait_for_usbtmc_ready(port)
            return RigolDHO.from_usbtmc(port, timeout=3.0)
        pytest.skip("USBTMC target not configured.")
    if mode == "visa_vxi11":
        if not cfg.visa_resource:
            pytest.skip("VISA VXI-11 resource not configured.")
        pytest.importorskip("pyvisa")
        return RigolDHO.from_visa(
            cfg.visa_resource, backend=cfg.visa_backend, timeout=3.0
        )
    if mode == "visa_socket":
        if not cfg.host:
            pytest.skip("TCP SCPI host not configured for VISA SOCKET.")
        pytest.importorskip("pyvisa")
        return RigolDHO.from_visa(
            f"TCPIP0::{cfg.host}::{cfg.port}::SOCKET",
            backend=cfg.visa_backend,
            timeout=3.0,
        )
    if mode == "visa_usb":
        if not cfg.visa_usb_resource:
            pytest.skip("VISA USB resource not configured.")
        pytest.importorskip("pyvisa")
        return RigolDHO.from_visa(
            cfg.visa_usb_resource, backend=cfg.visa_backend, timeout=3.0
        )
    raise ValueError(f"Unknown RigolDHO HIL mode: {mode!r}")


@pytest.mark.parametrize(
    "mode",
    ["tcp", "usbtmc", "visa_vxi11", "visa_socket", "visa_usb"],
)
def test_rigol_dho_getters_setters_and_screenshot(
    mode: str, scpi_hil_config: SCPIHILConfig
) -> None:
    """Exercise all :class:`RigolDHO` methods and restore original scope state.

    Args:
        mode: Transport mode under test.
        scpi_hil_config: Resolved SCPI HIL configuration fixture.
    """
    scope = _build_rigol_device(mode, scpi_hil_config)
    with scope:
        assert scope.identity is not None
        assert "RIGOL" in scope.identity.manufacturer.upper()
        assert scope.identity.model.upper().startswith("DHO")

        assert scope.trigger_status in {"TD", "WAIT", "RUN", "AUTO", "STOP"}

        orig_tb = scope.timebase_scale
        orig_ch1_enabled = scope.get_channel_enabled(1)
        orig_ch1_scale = scope.get_channel_scale(1)
        try:
            # Timebase getter/setter round-trip.
            target_tb = 5e-6 if orig_tb != 5e-6 else 2e-6
            scope.timebase_scale = target_tb
            assert scope.timebase_scale == pytest.approx(target_tb, rel=1e-2)

            # Channel 1 enable/disable round-trip.
            scope.set_channel_enabled(1, not orig_ch1_enabled)
            assert scope.get_channel_enabled(1) is (not orig_ch1_enabled)
            scope.set_channel_enabled(1, True)
            assert scope.get_channel_enabled(1) is True

            # Channel 1 vertical scale round-trip.
            target_scale = 0.1 if orig_ch1_scale != 0.1 else 0.05
            scope.set_channel_scale(1, target_scale)
            assert scope.get_channel_scale(1) == pytest.approx(target_scale, rel=1e-2)

            # Binary block screenshot + confirm follow-up query stays aligned.
            png = scope.capture_screenshot(timeout=5.0)
            assert png.startswith(b"\x89PNG\r\n\x1a\n")
            assert len(png) > 1000
            assert scope.timebase_scale == pytest.approx(target_tb, rel=1e-2)

            scope.check_errors()
        finally:
            scope.set_channel_scale(1, orig_ch1_scale)
            scope.set_channel_enabled(1, orig_ch1_enabled)
            scope.timebase_scale = orig_tb
            scope.check_errors()
