# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Test the OpenOCD driver background auto-polling and thread safety features."""

import time
from unittest.mock import MagicMock, patch

from faultsmith.drivers.debugging.openocd import OpenOCD


def test_auto_polling() -> None:
    """Test that background auto-polling calls poll periodically."""
    with patch("socket.socket") as mock_socket_cls:
        mock_socket = MagicMock()
        mock_socket_cls.return_value = mock_socket

        driver = OpenOCD(architecture="generic")
        driver._socket = mock_socket

        poll_count = 0

        def mock_poll() -> str:
            nonlocal poll_count
            poll_count += 1
            return "mocked poll"

        driver.poll = mock_poll

        assert not driver.auto_polling_enabled

        driver.auto_polling_enabled = True
        assert driver.auto_polling_enabled

        # Wait a brief moment to allow the background thread to run multiple times
        time.sleep(0.3)

        driver.auto_polling_enabled = False
        assert not driver.auto_polling_enabled

        # Verify that poll was indeed called
        assert poll_count > 0

        # Wait another moment and verify that poll is no longer being called
        last_count = poll_count
        time.sleep(0.2)
        assert poll_count == last_count


def test_lock() -> None:
    """Test that the public lock is accessible and synchronizes execution."""
    driver = OpenOCD(architecture="generic")
    lock = driver.lock
    assert lock is not None

    with lock:
        assert lock.locked()
