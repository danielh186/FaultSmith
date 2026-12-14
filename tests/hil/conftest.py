# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fixtures and configuration loader for Hardware-in-the-Loop (HIL) tests."""

import os
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from faultsmith.drivers.misc.usb_utils import USBPort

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
class GrblHalHILConfig:
    """Configuration for physical grblHAL CNC controller HIL tests."""

    #: TTY path, bare TTY name, or USB serial ID for the grblHAL controller.
    port: str

    #: Serial baudrate in bits per second.
    baudrate: int = 115200

    #: Opt-in flag allowing homing and physical stage motion during HIL tests.
    allow_motion: bool = False

    #: WCS index (``1..9``) temporarily used for WCS tests and restored afterwards.
    test_wcs: int = 9


@dataclass(frozen=True)
class SCPIHILConfig:
    """Configuration for a physical SCPI instrument in SCPI HIL tests."""

    #: Instrument hostname or IP address for raw TCP / LXI tests (optional).
    host: str = ""

    #: Raw SCPI TCP port number.
    port: int = 5025

    #: Explicit ``/dev/usbtmc*`` path (optional).
    usbtmc_path: str = ""

    #: USB vendor ID for USBTMC auto-discovery (4-char hex, optional).
    usb_vid: str = ""

    #: USB product ID for USBTMC auto-discovery (4-char hex, optional).
    usb_pid: str = ""

    #: USB serial number for USBTMC auto-discovery (optional).
    usb_serial: str = ""

    #: Optional PyVISA resource string (requires ``faultsmith[visa]``).
    visa_resource: str = ""

    #: Optional PyVISA USB resource string (requires ``faultsmith[visa]`` + ``pyusb``).
    visa_usb_resource: str = ""

    #: PyVISA backend selector for VISA HIL tests.
    visa_backend: str = "@py"


def load_hil_toml(config_path: Path = _HIL_CONFIG_PATH) -> dict[str, Any]:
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
    return load_hil_toml()


def _resolve_usb_str(usb_cfg: dict[str, Any], env_key: str, toml_key: str) -> str:
    """Resolve a string option from an environment variable or ``[usb]`` TOML table.

    Empty environment variables are treated as unset so they do not mask a
    configured ``.hil.toml`` value. Non-string TOML values (such as unquoted
    hex integers like ``vid = 0x10c4``) are rejected with
    :class:`pytest.UsageError`.

    Args:
        usb_cfg: Parsed ``[usb]`` table from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the ``[usb]`` TOML table.

    Returns:
        The resolved string value, or ``""`` when unset.

    Raises:
        pytest.UsageError: If ``usb_cfg[toml_key]`` is not a string.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        return env_val
    raw = usb_cfg.get(toml_key, "")
    if not isinstance(raw, str):
        raise pytest.UsageError(
            f"[usb].{toml_key} in .hil.toml must be a quoted string, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_usb_bool(usb_cfg: dict[str, Any], env_key: str, toml_key: str) -> bool:
    """Resolve a boolean option from an environment variable or ``[usb]`` TOML table.

    Args:
        usb_cfg: Parsed ``[usb]`` table from ``.hil.toml``.
        env_key: Environment variable name to check first.
        toml_key: Key name inside the ``[usb]`` TOML table.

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
    raw = usb_cfg.get(toml_key, False)
    if not isinstance(raw, bool):
        raise pytest.UsageError(
            f"[usb].{toml_key} in .hil.toml must be a TOML boolean, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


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


def _resolve_section_str(
    section: dict[str, Any], section_name: str, env_key: str, toml_key: str
) -> str:
    """Resolve a string option from an environment variable or TOML section.

    Args:
        section: Parsed TOML table dictionary.
        section_name: Table name for error reporting.
        env_key: Environment variable name checked first.
        toml_key: Key name in ``section``.

    Returns:
        Resolved string value, or ``""`` when unset.

    Raises:
        pytest.UsageError: If the TOML value is not a string.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        return env_val
    raw = section.get(toml_key, "")
    if not isinstance(raw, str):
        raise pytest.UsageError(
            f"[{section_name}].{toml_key} in .hil.toml must be a quoted string, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_section_bool(
    section: dict[str, Any], section_name: str, env_key: str, toml_key: str
) -> bool:
    """Resolve a boolean option from an environment variable or TOML section.

    Args:
        section: Parsed TOML table dictionary.
        section_name: Table name for error reporting.
        env_key: Environment variable name checked first.
        toml_key: Key name in ``section``.

    Returns:
        Resolved boolean value, defaulting to ``False``.

    Raises:
        pytest.UsageError: If the value is not a valid boolean.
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
    raw = section.get(toml_key, False)
    if not isinstance(raw, bool):
        raise pytest.UsageError(
            f"[{section_name}].{toml_key} in .hil.toml must be a TOML boolean, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


def _resolve_section_int(
    section: dict[str, Any],
    section_name: str,
    env_key: str,
    toml_key: str,
    default: int,
) -> int:
    """Resolve an integer option from an environment variable or TOML section.

    Args:
        section: Parsed TOML table dictionary.
        section_name: Table name for error reporting.
        env_key: Environment variable name checked first.
        toml_key: Key name in ``section``.
        default: Fallback integer when unset.

    Returns:
        Resolved integer value.

    Raises:
        pytest.UsageError: If the value is not a valid integer.
    """
    env_val = os.environ.get(env_key)
    if env_val:
        try:
            return int(env_val.strip())
        except ValueError as err:
            raise pytest.UsageError(
                f"{env_key} must be an integer, got {env_val!r}."
            ) from err
    raw = section.get(toml_key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise pytest.UsageError(
            f"[{section_name}].{toml_key} in .hil.toml must be a TOML integer, "
            f"got {type(raw).__name__} ({raw!r})."
        )
    return raw


@pytest.fixture(scope="session")
def grblhal_hil_config(hil_config: dict[str, Any]) -> GrblHalHILConfig:
    """Resolve grblHAL HIL parameters from environment variables or ``.hil.toml``.

    Skips when neither ``FAULTSMITH_HIL_GRBLHAL_PORT`` nor ``[grblhal].port``
    is configured.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`GrblHalHILConfig`.
    """
    cfg = hil_config.get("grblhal", {})
    port = _resolve_section_str(cfg, "grblhal", "FAULTSMITH_HIL_GRBLHAL_PORT", "port")
    if not port:
        pytest.skip(
            "grblHAL HIL device not configured. Set FAULTSMITH_HIL_GRBLHAL_PORT "
            "or [grblhal].port in .hil.toml."
        )

    baudrate = _resolve_section_int(
        cfg, "grblhal", "FAULTSMITH_HIL_GRBLHAL_BAUDRATE", "baudrate", 115200
    )
    allow_motion = _resolve_section_bool(
        cfg, "grblhal", "FAULTSMITH_HIL_GRBLHAL_ALLOW_MOTION", "allow_motion"
    )
    test_wcs = _resolve_section_int(
        cfg, "grblhal", "FAULTSMITH_HIL_GRBLHAL_TEST_WCS", "test_wcs", 9
    )
    if not 1 <= test_wcs <= 9:
        raise pytest.UsageError(
            f"[grblhal].test_wcs must be between 1 and 9, got {test_wcs}."
        )
    return GrblHalHILConfig(
        port=port,
        baudrate=baudrate,
        allow_motion=allow_motion,
        test_wcs=test_wcs,
    )


@pytest.fixture(scope="session")
def scpi_hil_config(hil_config: dict[str, Any]) -> SCPIHILConfig:
    """Resolve SCPI HIL test parameters from environment variables or ``.hil.toml``.

    Skips the test when neither TCP nor USBTMC connection settings are provided.

    Args:
        hil_config: Parsed ``.hil.toml`` configuration dictionary.

    Returns:
        Populated :class:`SCPIHILConfig`.
    """
    scpi_cfg = hil_config.get("scpi", {})
    host = _resolve_usb_str(scpi_cfg, "FAULTSMITH_HIL_SCPI_HOST", "host")
    port_env = os.environ.get("FAULTSMITH_HIL_SCPI_PORT")
    raw_port = int(port_env) if port_env else scpi_cfg.get("port", 5025)
    if not isinstance(raw_port, int) or isinstance(raw_port, bool):
        raise pytest.UsageError(
            f"[scpi].port in .hil.toml must be an integer, got {raw_port!r}."
        )
    usbtmc_path = _resolve_usb_str(
        scpi_cfg, "FAULTSMITH_HIL_SCPI_USBTMC", "usbtmc_path"
    )
    usb_vid = _resolve_usb_str(scpi_cfg, "FAULTSMITH_HIL_SCPI_USB_VID", "usb_vid")
    usb_pid = _resolve_usb_str(scpi_cfg, "FAULTSMITH_HIL_SCPI_USB_PID", "usb_pid")
    usb_serial = _resolve_usb_str(
        scpi_cfg, "FAULTSMITH_HIL_SCPI_USB_SERIAL", "usb_serial"
    )
    visa_resource = _resolve_usb_str(
        scpi_cfg, "FAULTSMITH_HIL_SCPI_VISA_RESOURCE", "visa_resource"
    )
    visa_usb_resource = _resolve_usb_str(
        scpi_cfg, "FAULTSMITH_HIL_SCPI_VISA_USB_RESOURCE", "visa_usb_resource"
    )
    visa_backend = (
        _resolve_usb_str(scpi_cfg, "FAULTSMITH_HIL_SCPI_VISA_BACKEND", "visa_backend")
        or "@py"
    )
    if not any(
        (
            host,
            usbtmc_path,
            usb_vid,
            usb_pid,
            usb_serial,
            visa_resource,
            visa_usb_resource,
        )
    ):
        pytest.skip(
            "SCPI HIL instrument not configured. Set FAULTSMITH_HIL_SCPI_* "
            "or [scpi] in .hil.toml."
        )
    return SCPIHILConfig(
        host=host,
        port=raw_port,
        usbtmc_path=usbtmc_path,
        usb_vid=usb_vid,
        usb_pid=usb_pid,
        usb_serial=usb_serial,
        visa_resource=visa_resource,
        visa_usb_resource=visa_usb_resource,
        visa_backend=visa_backend,
    )


def wait_for_usbtmc_ready(
    target: USBPort | str,
    *,
    timeout: float = 2.0,
    poll: float = 0.05,
) -> None:
    """Wait briefly for ``/dev/usbtmc*`` to exist and be R/W after driver reattach.

    Args:
        target: :class:`USBPort` or explicit ``/dev/usbtmc*`` path string.
        timeout: Maximum wait time in seconds. Defaults to ``2.0``.
        poll: Poll interval in seconds. Defaults to ``0.05``.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            path = target.usbtmc() if isinstance(target, USBPort) else target
        except LookupError:
            path = ""
        if path and os.access(path, os.R_OK | os.W_OK):
            return
        time.sleep(poll)
