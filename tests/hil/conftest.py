# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fixtures and configuration loader for Hardware-in-the-Loop (HIL) tests."""

import os
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from faultsmith.devices.chipshouter import ChipShouter
from faultsmith.devices.langer_bps204 import LangerBPS204
from faultsmith.drivers.misc.usb_utils import USBDeviceNotFoundError

#: Repository root directory.
_REPO_ROOT: Path = Path(__file__).resolve().parents[2]

#: Optional local HIL configuration file path (gitignored).
_HIL_CONFIG_PATH: Path = _REPO_ROOT / ".hil.toml"


@dataclass(frozen=True)
class USBHILConfig:
    """Configuration for the physical USB test device in ``usb_utils`` HIL tests."""

    #: USB serial identifier string.
    serial_id: str

    #: Expected USB vendor ID (4-character hex, optional).
    vid: str = ""

    #: Expected USB product ID (4-character hex, optional).
    pid: str = ""

    #: Expected upstream USB hub path (optional).
    expected_hub: str = ""

    #: Expected physical port number on the hub (optional).
    expected_port: str = ""

    #: Expected ``/dev/tty*`` path (optional).
    tty: str = ""

    #: Opt-in flag to allow HIL tests to toggle physical USB port power via ``uhubctl``.
    power_switching: bool = False


@dataclass(frozen=True)
class ChipShouterHILConfig:
    """Configuration for the physical ChipSHOUTER device in HIL tests."""

    #: Physical USB port topology string (optional, e.g. ``"3-1.4"``).
    usb_port: str = ""

    #: USB serial ID hint for auto-discovery (optional).
    serial: str = ""

    #: Opt-in flag to allow USB port power-cycle HIL tests via ``uhubctl``.
    power_switching: bool = False

    #: Number of HV pulse-firing endurance iterations (``0`` disables soak test).
    endurance_iterations: int = 0

    #: Voltage setpoint in volts used during the endurance pulse soak test.
    endurance_voltage: float = 350.0


@dataclass(frozen=True)
class LangerBPS204HILConfig:
    """Configuration for the physical Langer BPS 204 device in HIL tests."""

    #: Numeric serial number of the BPS 204 unit (``0`` = first connected unit).
    serial: int = 0

    #: Optional physical USB port topology string (e.g. ``"3-1.4"``).
    usb_port: str = ""

    #: Optional explicit path to ``bps204.so``.
    library_path: str = ""


def _load_hil_toml(config_path: Path = _HIL_CONFIG_PATH) -> dict[str, Any]:
    """Load optional local ``.hil.toml`` file from the repository root.

    Args:
        config_path: Path to the TOML configuration file. Defaults to
            ``<repo>/.hil.toml``.

    Returns:
        Parsed TOML dictionary, or an empty dictionary if no file exists.
    """
    if not config_path.is_file():
        return {}
    with config_path.open("rb") as handle:
        return tomllib.load(handle)


@pytest.fixture(scope="session")
def hil_config() -> dict[str, Any]:
    """Return the parsed local ``.hil.toml`` configuration, if present.

    Returns:
        Dictionary loaded from ``.hil.toml`` or an empty dict.
    """
    return _load_hil_toml()


def _resolve_table_str(
    table_name: str, table_cfg: dict[str, Any], env_key: str, toml_key: str
) -> str:
    """Resolve a string option from an environment variable or TOML table.

    Empty environment variables are treated as unset so they do not mask a
    configured ``.hil.toml`` value. Non-string TOML values (such as unquoted
    hex integers like ``vid = 0x10c4``) are rejected with
    :class:`pytest.UsageError`.

    Args:
        table_name: TOML section name for error reporting (e.g. ``"usb"``).
        table_cfg: Parsed section mapping from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the TOML table.

    Returns:
        The resolved string value, or ``""`` when unset.

    Raises:
        pytest.UsageError: If ``table_cfg[toml_key]`` is not a string.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        return env_val
    raw = table_cfg.get(toml_key, "")
    if not isinstance(raw, str):
        raise pytest.UsageError(
            f"[{table_name}].{toml_key} in .hil.toml must be a quoted string, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_usb_str(usb_cfg: dict[str, Any], env_key: str, toml_key: str) -> str:
    """Resolve a string option from an environment variable or ``[usb]`` TOML table.

    Args:
        usb_cfg: Parsed ``[usb]`` table from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the ``[usb]`` TOML table.

    Returns:
        The resolved string value, or ``""`` when unset.
    """
    return _resolve_table_str("usb", usb_cfg, env_key, toml_key)


def _resolve_table_bool(
    table_name: str, table_cfg: dict[str, Any], env_key: str, toml_key: str
) -> bool:
    """Resolve a boolean option from an environment variable or TOML table.

    Args:
        table_name: TOML section name for error reporting (e.g. ``"usb"``).
        table_cfg: Parsed section mapping from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the TOML table.

    Returns:
        The resolved boolean value, defaulting to ``False`` when unset.

    Raises:
        pytest.UsageError: If the environment variable or TOML value is not a
            valid boolean.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        normalized = env_val.strip().lower()
        if normalized in {"1", "true", "yes"}:
            return True
        if normalized in {"0", "false", "no"}:
            return False
        raise pytest.UsageError(
            f"{env_key} must be a boolean (true/false/1/0/yes/no), got {env_val!r}."
        )
    raw = table_cfg.get(toml_key, False)
    if not isinstance(raw, bool):
        raise pytest.UsageError(
            f"[{table_name}].{toml_key} in .hil.toml must be a TOML boolean, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_table_int(
    table_name: str,
    table_cfg: dict[str, Any],
    env_key: str,
    toml_key: str,
    *,
    default: int = 0,
) -> int:
    """Resolve a non-negative integer option from an env var or TOML table.

    Args:
        table_name: TOML section name for error reporting.
        table_cfg: Parsed section mapping from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the TOML table.
        default: Fallback value when unset. Defaults to ``0``.

    Returns:
        The resolved non-negative integer value.

    Raises:
        pytest.UsageError: If the value is not a valid non-negative integer.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        try:
            parsed = int(env_val.strip())
        except ValueError as err:
            raise pytest.UsageError(
                f"{env_key} must be an integer, got {env_val!r}."
            ) from err
        if parsed < 0:
            raise pytest.UsageError(f"{env_key} must be >= 0, got {parsed}.")
        return parsed
    raw = table_cfg.get(toml_key, default)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise pytest.UsageError(
            f"[{table_name}].{toml_key} in .hil.toml must be a non-negative integer, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_table_float(
    table_name: str,
    table_cfg: dict[str, Any],
    env_key: str,
    toml_key: str,
    *,
    default: float,
) -> float:
    """Resolve a finite float option from an env var or TOML table.

    Args:
        table_name: TOML section name for error reporting.
        table_cfg: Parsed section mapping from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the TOML table.
        default: Fallback value when unset.

    Returns:
        The resolved float value.

    Raises:
        pytest.UsageError: If the value is not a valid number.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        try:
            return float(env_val.strip())
        except ValueError as err:
            raise pytest.UsageError(
                f"{env_key} must be a number, got {env_val!r}."
            ) from err
    raw = table_cfg.get(toml_key, default)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise pytest.UsageError(
            f"[{table_name}].{toml_key} in .hil.toml must be a number, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return float(raw)


def _resolve_usb_bool(usb_cfg: dict[str, Any], env_key: str, toml_key: str) -> bool:
    """Resolve a boolean option from an environment variable or ``[usb]`` TOML table.

    Args:
        usb_cfg: Parsed ``[usb]`` table from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the ``[usb]`` TOML table.

    Returns:
        The resolved boolean value, defaulting to ``False`` when unset.
    """
    return _resolve_table_bool("usb", usb_cfg, env_key, toml_key)


@pytest.fixture(scope="session")
def usb_hil_config(hil_config: dict[str, Any]) -> USBHILConfig:
    """Resolve USB HIL test parameters from environment variables or ``.hil.toml``.

    Skips the test when neither ``FAULTSMITH_HIL_USB_SERIAL`` nor
    ``[usb].serial_id`` in ``.hil.toml`` is configured.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`USBHILConfig`.
    """
    usb_cfg = hil_config.get("usb", {})
    serial_id = _resolve_usb_str(usb_cfg, "FAULTSMITH_HIL_USB_SERIAL", "serial_id")
    if not serial_id:
        pytest.skip(
            "USB HIL device not configured. Set FAULTSMITH_HIL_USB_SERIAL or "
            "[usb].serial_id in .hil.toml."
        )

    return USBHILConfig(
        serial_id=serial_id,
        vid=_resolve_usb_str(usb_cfg, "FAULTSMITH_HIL_USB_VID", "vid"),
        pid=_resolve_usb_str(usb_cfg, "FAULTSMITH_HIL_USB_PID", "pid"),
        expected_hub=_resolve_usb_str(
            usb_cfg, "FAULTSMITH_HIL_USB_HUB", "expected_hub"
        ),
        expected_port=_resolve_usb_str(
            usb_cfg, "FAULTSMITH_HIL_USB_PORT", "expected_port"
        ),
        tty=_resolve_usb_str(usb_cfg, "FAULTSMITH_HIL_USB_TTY", "tty"),
        power_switching=_resolve_usb_bool(
            usb_cfg, "FAULTSMITH_HIL_USB_POWER_SWITCHING", "power_switching"
        ),
    )


@pytest.fixture(scope="session")
def chipshouter_hil_config(hil_config: dict[str, Any]) -> ChipShouterHILConfig:
    """Resolve ChipSHOUTER HIL parameters from env vars or ``.hil.toml``.

    Skips when no ``[chipshouter]`` setting or ``FAULTSMITH_HIL_CHIPSHOUTER_*``
    environment variable is configured.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`ChipShouterHILConfig`.
    """
    cs_cfg = hil_config.get("chipshouter", {})
    usb_port = _resolve_table_str(
        "chipshouter", cs_cfg, "FAULTSMITH_HIL_CHIPSHOUTER_USB_PORT", "usb_port"
    )
    serial = _resolve_table_str(
        "chipshouter", cs_cfg, "FAULTSMITH_HIL_CHIPSHOUTER_SERIAL", "serial"
    )
    if not (usb_port or serial):
        pytest.skip(
            "ChipSHOUTER HIL device not configured. Set "
            "FAULTSMITH_HIL_CHIPSHOUTER_{USB_PORT,SERIAL} or "
            "[chipshouter] in .hil.toml."
        )
    return ChipShouterHILConfig(
        usb_port=usb_port,
        serial=serial,
        power_switching=_resolve_table_bool(
            "chipshouter",
            cs_cfg,
            "FAULTSMITH_HIL_CHIPSHOUTER_POWER_SWITCHING",
            "power_switching",
        ),
        endurance_iterations=_resolve_table_int(
            "chipshouter",
            cs_cfg,
            "FAULTSMITH_HIL_CHIPSHOUTER_ENDURANCE_ITERATIONS",
            "endurance_iterations",
            default=0,
        ),
        endurance_voltage=_resolve_table_float(
            "chipshouter",
            cs_cfg,
            "FAULTSMITH_HIL_CHIPSHOUTER_ENDURANCE_VOLTAGE",
            "endurance_voltage",
            default=350.0,
        ),
    )


@pytest.fixture(scope="module")
def chipshouter(
    chipshouter_hil_config: ChipShouterHILConfig,
) -> Iterator[ChipShouter]:
    """Connect to the configured physical ChipSHOUTER and disarm on teardown.

    Args:
        chipshouter_hil_config: Resolved :class:`ChipShouterHILConfig`.

    Yields:
        ChipShouter: Connected ChipSHOUTER instance.
    """
    try:
        if chipshouter_hil_config.usb_port:
            device = ChipShouter(usb_port=chipshouter_hil_config.usb_port)
        else:
            device = ChipShouter(serial=chipshouter_hil_config.serial)
        device.connect()
    except (FileNotFoundError, USBDeviceNotFoundError, ImportError, OSError) as exc:
        pytest.skip(f"ChipSHOUTER unavailable for HIL test: {exc}")

    try:
        yield device
    finally:
        if device.is_connected:
            device.disconnect()


@pytest.fixture(scope="session")
def langer_bps204_hil_config(hil_config: dict[str, Any]) -> LangerBPS204HILConfig:
    """Resolve Langer BPS 204 HIL parameters from env vars or ``.hil.toml``.

    Skips when neither ``[langer_bps204]`` nor ``FAULTSMITH_HIL_BPS204_*``
    enables or configures a BPS 204 device.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`LangerBPS204HILConfig`.
    """
    bps_cfg = hil_config.get("langer_bps204", {})
    enabled = _resolve_table_bool(
        "langer_bps204", bps_cfg, "FAULTSMITH_HIL_BPS204_ENABLED", "enabled"
    )
    serial = _resolve_table_int(
        "langer_bps204", bps_cfg, "FAULTSMITH_HIL_BPS204_SERIAL", "serial", default=0
    )
    usb_port = _resolve_table_str(
        "langer_bps204", bps_cfg, "FAULTSMITH_HIL_BPS204_USB_PORT", "usb_port"
    )
    library_path = _resolve_table_str(
        "langer_bps204",
        bps_cfg,
        "FAULTSMITH_HIL_BPS204_LIBRARY_PATH",
        "library_path",
    )
    if not (enabled or serial or usb_port or library_path):
        pytest.skip(
            "Langer BPS 204 HIL device not configured. Set "
            "FAULTSMITH_HIL_BPS204_{ENABLED,SERIAL,USB_PORT,LIBRARY_PATH} or "
            "[langer_bps204] in .hil.toml."
        )
    return LangerBPS204HILConfig(
        serial=serial,
        usb_port=usb_port,
        library_path=library_path,
    )


@pytest.fixture(scope="module")
def langer_bps204(
    langer_bps204_hil_config: LangerBPS204HILConfig,
) -> Iterator[LangerBPS204]:
    """Connect to the configured physical Langer BPS 204 and disarm on teardown.

    Args:
        langer_bps204_hil_config: Resolved :class:`LangerBPS204HILConfig`.

    Yields:
        LangerBPS204: Connected Langer BPS 204 instance.
    """
    try:
        device = LangerBPS204(
            serial=langer_bps204_hil_config.serial or None,
            usb_port=langer_bps204_hil_config.usb_port or None,
            library_path=langer_bps204_hil_config.library_path or None,
        )
        device.connect()
    except (FileNotFoundError, USBDeviceNotFoundError, PermissionError, OSError) as exc:
        pytest.skip(f"Langer BPS 204 unavailable for HIL test: {exc}")

    try:
        yield device
    finally:
        # Unconditional: disconnect() is idempotent and must release the
        # process-wide owner even after a lost connection.
        device.disconnect()
