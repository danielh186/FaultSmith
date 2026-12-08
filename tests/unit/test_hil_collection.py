# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for root pytest HIL collection hooks."""

from pathlib import Path
from typing import Any

import pytest

from tests.conftest import _HIL_DIR, pytest_collection_modifyitems

_REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeConfig:
    """Minimal pytest Config stub exposing ``getoption``."""

    #: Whether ``--run-hil`` is enabled.
    _run_hil: bool

    def __init__(self, run_hil: bool) -> None:
        """Initialize the fake configuration.

        Args:
            run_hil: Simulated value of the ``--run-hil`` flag.
        """
        self._run_hil = run_hil

    def getoption(self, name: str) -> bool:
        """Return the simulated option value.

        Args:
            name: Option name queried by the hook.

        Returns:
            The simulated boolean flag value.
        """
        assert name == "--run-hil"
        return self._run_hil


class _FakeItem:
    """Minimal pytest Item stub tracking path, keywords, and markers."""

    #: Filesystem path of the test module.
    path: Path

    #: Active keyword dictionary mirroring pytest's ``Item.keywords``.
    keywords: dict[str, Any]

    #: Markers attached explicitly or via ``add_marker``.
    _markers: dict[str, pytest.Mark | pytest.MarkDecorator]

    def __init__(
        self,
        path: Path,
        markers: list[str] | None = None,
        extra_keywords: list[str] | None = None,
    ) -> None:
        """Initialize the fake collected test item.

        Args:
            path: Path to the test file.
            markers: Optional initial marker names. Defaults to None.
            extra_keywords: Optional non-marker keyword names (such as parent
                node names). Defaults to None.
        """
        self.path = path
        self._markers = {name: getattr(pytest.mark, name) for name in (markers or [])}
        self.keywords = {name: True for name in (markers or [])}
        for keyword in extra_keywords or []:
            self.keywords[keyword] = True

    def add_marker(self, marker: pytest.Mark | pytest.MarkDecorator) -> None:
        """Record an added marker and update ``keywords``.

        Args:
            marker: Pytest mark or mark decorator to apply.
        """
        self._markers[marker.name] = marker
        self.keywords[marker.name] = True

    def get_closest_marker(
        self, name: str
    ) -> pytest.Mark | pytest.MarkDecorator | None:
        """Return the attached marker with the given name, if present.

        Args:
            name: Marker name to look up.

        Returns:
            The matching marker or None.
        """
        return self._markers.get(name)


def test_hil_directory_items_are_auto_marked_and_skipped_by_default() -> None:
    """Verify tests under ``tests/hil/`` get marked ``hil`` and skipped."""
    hil_item = _FakeItem(_HIL_DIR / "test_example_hil.py")
    unit_item = _FakeItem(Path(__file__))
    config = _FakeConfig(run_hil=False)

    pytest_collection_modifyitems(
        config,  # ty: ignore[invalid-argument-type] - fake Config stub
        [hil_item, unit_item],  # ty: ignore[invalid-argument-type] - fake Item stubs
    )

    assert hil_item.get_closest_marker("hil") is not None
    assert hil_item.get_closest_marker("skip") is not None
    assert unit_item.get_closest_marker("hil") is None
    assert unit_item.get_closest_marker("skip") is None


def test_hil_items_are_not_skipped_when_run_hil_is_enabled() -> None:
    """Verify ``--run-hil`` prevents skipping both directory and marked HIL items."""
    hil_item = _FakeItem(_HIL_DIR / "test_example_hil.py")
    marked_item = _FakeItem(Path(__file__), markers=["hil"])
    config = _FakeConfig(run_hil=True)

    pytest_collection_modifyitems(
        config,  # ty: ignore[invalid-argument-type] - fake Config stub
        [hil_item, marked_item],  # ty: ignore[invalid-argument-type] - fake Item stubs
    )

    assert hil_item.get_closest_marker("hil") is not None
    assert hil_item.get_closest_marker("skip") is None
    assert marked_item.get_closest_marker("skip") is None


def test_explicit_hil_marker_outside_hil_dir_is_skipped_by_default() -> None:
    """Verify ``@pytest.mark.hil`` outside ``tests/hil/`` is skipped by default."""
    marked_item = _FakeItem(Path(__file__), markers=["hil"])
    config = _FakeConfig(run_hil=False)

    pytest_collection_modifyitems(
        config,  # ty: ignore[invalid-argument-type] - fake Config stub
        [marked_item],  # ty: ignore[invalid-argument-type] - fake Item stubs
    )

    assert marked_item.get_closest_marker("skip") is not None


def test_non_hil_item_with_hil_keyword_is_not_skipped() -> None:
    """Verify a node whose keywords include ``"hil"`` without the marker runs."""
    unit_item = _FakeItem(Path(__file__), extra_keywords=["hil"])
    config = _FakeConfig(run_hil=False)

    pytest_collection_modifyitems(
        config,  # ty: ignore[invalid-argument-type] - fake Config stub
        [unit_item],  # ty: ignore[invalid-argument-type] - fake Item stubs
    )

    assert unit_item.get_closest_marker("skip") is None


def test_pytester_unmarked_hil_package_runs_without_flag(
    pytester: pytest.Pytester,
) -> None:
    """Verify real pytest does not skip an unmarked test inside a ``hil/`` folder.

    Args:
        pytester: Pytest's built-in plugin testing harness.
    """
    pytester.syspathinsert(str(_REPO_ROOT))
    pytester.makeconftest(
        "from tests.conftest import pytest_addoption, pytest_collection_modifyitems\n"
    )
    hil_pkg = pytester.mkpydir("hil")
    (hil_pkg / "test_parser.py").write_text(
        "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )

    result = pytester.runpytest_inprocess()
    result.assert_outcomes(passed=1)


def test_pytester_marked_hil_test_respects_run_hil_flag(
    pytester: pytest.Pytester,
) -> None:
    """Verify real pytest skips ``@pytest.mark.hil`` by default and runs with flag.

    Args:
        pytester: Pytest's built-in plugin testing harness.
    """
    pytester.syspathinsert(str(_REPO_ROOT))
    pytester.makeconftest(
        "from tests.conftest import pytest_addoption, pytest_collection_modifyitems\n"
    )
    pytester.makeini("[pytest]\nmarkers =\n    hil: HIL test\n")
    pytester.makepyfile(
        test_marked=(
            "import pytest\n\n"
            "@pytest.mark.hil\n"
            "def test_hardware() -> None:\n"
            "    assert True\n"
        )
    )

    default_result = pytester.runpytest_inprocess()
    default_result.assert_outcomes(skipped=1)

    enabled_result = pytester.runpytest_inprocess("--run-hil")
    enabled_result.assert_outcomes(passed=1)
