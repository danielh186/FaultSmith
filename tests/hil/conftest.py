# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fixtures and configuration loader for Hardware-in-the-Loop (HIL) tests."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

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
