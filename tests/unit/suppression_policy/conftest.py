# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fixtures for the suppression policy tests."""

from pathlib import Path

import pytest

from tests.unit.suppression_policy.helpers import git


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create an empty git repository with a committer identity.

    Args:
        tmp_path: Pytest's per-test temporary directory.

    Returns:
        The repository directory.
    """
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path
