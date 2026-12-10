# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared fixtures isolating global stdlib logging state across log tests."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restore_logging_state() -> Iterator[None]:
    """Restore handlers, level, and propagation of the root and faultsmith loggers."""
    loggers = [logging.getLogger(), logging.getLogger("faultsmith")]
    saved = [(lg, list(lg.handlers), lg.level, lg.propagate) for lg in loggers]
    try:
        yield
    finally:
        for logger, handlers, level, propagate in saved:
            logger.handlers[:] = handlers
            logger.setLevel(level)
            logger.propagate = propagate
