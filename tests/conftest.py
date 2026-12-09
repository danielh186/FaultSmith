# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Root pytest configuration for FaultSmith.

Provides the ``--run-hil`` CLI option, automatically marks every test inside
``tests/hil/`` with ``@pytest.mark.hil``, and skips HIL tests by default so
that ``pytest`` and CI pipelines never fail when hardware is not connected.
"""

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_HIL_DIR = (Path(__file__).parent / "hil").resolve()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register custom pytest command-line options.

    Args:
        parser: The pytest argument parser.
    """
    parser.addoption(
        "--run-hil",
        action="store_true",
        default=False,
        help="Run hardware-in-the-loop (HIL) tests that require connected devices.",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Auto-mark tests under ``tests/hil/`` and skip HIL tests unless enabled.

    Args:
        config: The active pytest configuration.
        items: The list of collected test items.
    """
    run_hil = bool(config.getoption("--run-hil"))
    skip_hil = pytest.mark.skip(reason="HIL test: pass --run-hil to run")

    for item in items:
        item_path = Path(item.path).resolve()
        if _HIL_DIR in item_path.parents or item_path == _HIL_DIR:
            item.add_marker(pytest.mark.hil)

        if item.get_closest_marker("hil") is not None and not run_hil:
            item.add_marker(skip_hil)
