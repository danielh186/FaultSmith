# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.logging.sqlite_logger`."""

from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Column, Float, Integer

from faultsmith.drivers.logging.sqlite_logger import (
    CampaignMetadata,
    DefaultGlitchData,
    ResultCategory,
    SQLiteLogger,
)


class SampleGlitchData(DefaultGlitchData):
    """Concrete glitch data table for unit testing."""

    #: Glitch voltage in volts.
    voltage = Column(Integer, nullable=False)
    #: Trigger delay in nanoseconds.
    delay = Column(Float, nullable=False)


class IncompatibleGlitchData(DefaultGlitchData):
    """Schema-incompatible table used to test ``extend_existing_db`` validation."""

    __tablename__ = "glitch_data"
    __table_args__ = {"extend_existing": True}

    #: Extra column not present in ``SampleGlitchData``.
    extra_col = Column(Integer, nullable=True)


def test_rejects_invalid_glitch_model(tmp_path: Path) -> None:
    """Verify non-DefaultGlitchData subclasses raise :class:`TypeError`.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    with pytest.raises(TypeError, match="DefaultGlitchData"):
        SQLiteLogger(
            glitch_model=cast(Any, object),
            db_path=str(tmp_path / "invalid.db"),
        )


def test_create_log_categories_metadata_and_data(tmp_path: Path) -> None:
    """Verify creating a DB, registering categories/metadata, and inserting rows.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "campaign.db"
    logger = SQLiteLogger(
        glitch_model=SampleGlitchData,
        result_categories=[
            ResultCategory(
                name="normal", description="Normal execution", color="#00FF00"
            )
        ],
        metadata={"target": "stm32f4", "version": 1},
        db_path=str(db_file),
    )
    try:
        logger.add_category("glitch", "Successful fault", "#FF0000")
        # Duplicate category should be skipped without duplicating in result_categories
        logger.add_category("glitch", "Duplicate", "#FF0000")
        assert len(logger.result_categories) == 2

        logger.add_metadata({"version": 2, "probe": "1mm"})
        meta_rows = {
            row.key: row.value for row in logger.session.query(CampaignMetadata).all()
        }
        assert meta_rows == {"target": "stm32f4", "version": 2, "probe": "1mm"}

        logger.add_data(SampleGlitchData(result="glitch", voltage=250, delay=12.5))
        rows = logger.session.query(SampleGlitchData).all()
        assert len(rows) == 1
        assert rows[0].voltage == 250
        assert rows[0].delay == 12.5
        assert rows[0].result == "glitch"
    finally:
        logger.close()


def test_add_category_validation(tmp_path: Path) -> None:
    """Verify ``add_category`` validates arguments.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    logger = SQLiteLogger(
        glitch_model=SampleGlitchData,
        db_path=str(tmp_path / "cat_val.db"),
    )
    try:
        with pytest.raises(ValueError, match="description is required"):
            logger.add_category("no_desc")
        with pytest.raises(TypeError):
            logger.add_category(cast(Any, 123))
    finally:
        logger.close()


def test_extend_and_overwrite_existing_db(tmp_path: Path) -> None:
    """Verify extending a compatible DB preserves rows and overwrite resets it.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "extend.db"
    logger1 = SQLiteLogger(
        glitch_model=SampleGlitchData,
        result_categories=[ResultCategory(name="ok", description="OK")],
        db_path=str(db_file),
    )
    logger1.add_data(SampleGlitchData(result="ok", voltage=200, delay=5.0))
    logger1.close()

    # Extend preserves existing rows
    logger2 = SQLiteLogger(
        glitch_model=SampleGlitchData,
        db_path=str(db_file),
        extend_existing_db=True,
    )
    assert logger2.session.query(SampleGlitchData).count() == 1
    logger2.close()

    # Overwrite starts fresh
    logger3 = SQLiteLogger(
        glitch_model=SampleGlitchData,
        db_path=str(db_file),
        overwrite_existing_db=True,
    )
    assert logger3.session.query(SampleGlitchData).count() == 0
    logger3.close()
