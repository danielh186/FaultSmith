# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for top-level package metadata and exports."""

import faultsmith


def test_version_is_non_empty_string() -> None:
    """Verify that the package exposes a non-empty ``__version__`` string."""
    assert isinstance(faultsmith.__version__, str)
    assert len(faultsmith.__version__) > 0
