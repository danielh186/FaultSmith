# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.testing` and the ``fs_logs`` fixture."""

from __future__ import annotations

import logging

import pytest

from faultsmith.log import LogCapture, fmt, get_logger, record_source


class _DummyDevice:
    """Minimal component class used to exercise ``fs_logs``."""

    def __init__(self, name: str) -> None:
        """Initialize the dummy device.

        Args:
            name: Instance identifier shown in the source label.
        """
        self._logger = get_logger(
            self,
            instance_id=name,
            logger_name="faultsmith.tests.dummy",
            parent=None,
        )

    def run(self) -> None:
        """Emit a small set of structured and free-text log records."""
        self._logger.debug(fmt.Tx(b"ping"))
        self._logger.info(fmt.State("idle", "ready"))
        self._logger.warning(fmt.Safety("HV active"))
        self._logger.info("completed cycle %d", 3)


def test_fs_logs_fixture_assertions(fs_logs: LogCapture) -> None:
    """Verify the ``fs_logs`` fixture filters by source, level, type, and text."""
    dev = _DummyDevice("left")
    dev.run()

    tx_records = fs_logs.assert_logged(
        source="_DummyDevice(left)",
        level="DEBUG",
        message_type=fmt.Tx,
        count=1,
    )
    assert record_source(tx_records[0]) == "_DummyDevice(left)"
    assert isinstance(tx_records[0].msg, fmt.Tx)

    fs_logs.assert_logged(
        source_contains="left",
        level=logging.WARNING,
        message_type=fmt.Safety,
        message_contains="HV active",
    )
    fs_logs.assert_logged(
        message_type=fmt.Text, message_contains="completed cycle 3", count=1
    )
    fs_logs.assert_not_logged(level="ERROR")

    with pytest.raises(AssertionError, match="Expected at least 1 matching"):
        fs_logs.assert_logged(message_type=fmt.Table)

    with pytest.raises(AssertionError, match="Expected exactly 0 matching"):
        fs_logs.assert_not_logged(message_type=fmt.Safety)

    fs_logs.clear()
    assert fs_logs.records == []


def test_standalone_log_capture_context_manager() -> None:
    """Verify ``LogCapture`` works standalone and restores the logger level."""
    logger = logging.getLogger("faultsmith.tests.standalone")
    logger.setLevel(logging.ERROR)

    with LogCapture(logger_name="faultsmith.tests.standalone", level="DEBUG") as logs:
        logger.debug("captured debug")
        logger.info(fmt.Divider("Phase 1"))

    assert logger.level == logging.ERROR
    logs.assert_logged(level="DEBUG", message_contains="captured debug", count=1)
    logs.assert_logged(message_type=fmt.Divider, count=1)
    logs.clear()
    assert logs.records == []
    with pytest.raises(AssertionError, match="no records captured"):
        logs.assert_logged(level="INFO")
