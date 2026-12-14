# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.logging.sqlite_logger`."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Column, Float, Integer, String, inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError, StatementError
from sqlalchemy.orm import Mapped, mapped_column

from faultsmith.core import error_origin
from faultsmith.drivers.logging import (
    DefaultGlitchData,
    ExistingDBPolicy,
    ResultCategory,
    SchemaCompatibilityError,
    SQLiteLogger,
)
from faultsmith.log import LogCapture


class SampleGlitchData(DefaultGlitchData):
    """Concrete glitch data table using SQLAlchemy 2.0 typed mappings."""

    #: Glitch voltage in volts.
    voltage: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Trigger delay in nanoseconds.
    delay: Mapped[float] = mapped_column(Float, nullable=False)


class SeparateTableGlitchData(DefaultGlitchData):
    """Concrete model with a distinct table name to verify scoped creation."""

    __tablename__ = "separate_glitch_data"

    #: Arbitrary measurement column.
    power: Mapped[float] = mapped_column(Float, nullable=False)


class LegacyColumnGlitchData(DefaultGlitchData):
    """Concrete model using legacy ``Column(...)`` syntax."""

    __tablename__ = "legacy_glitch_data"

    #: Pulse width in nanoseconds.
    width = Column(Integer, nullable=False)


class DefaultedGlitchData(DefaultGlitchData):
    """Model with nullable, scalar-default, and server-default columns."""

    __tablename__ = "defaulted_glitch_data"

    #: Original voltage column.
    voltage: Mapped[int] = mapped_column(Integer, nullable=False)

    #: Nullable notes column.
    notes: Mapped[str | None] = mapped_column(String, nullable=True)

    #: Column with a scalar Python default.
    retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    #: Column with a string server default.
    tag: Mapped[str] = mapped_column(String, nullable=False, server_default="v2")

    #: Column with a SQL expression server default.
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("2")
    )


class AbstractCustomGlitch(DefaultGlitchData):
    """Intermediate abstract base class used to test validation."""

    __abstract__ = True


def _create_raw_table(db_file: Path, table_name: str, columns_sql: str) -> None:
    """Create a raw SQLite table directly via :mod:`sqlite3` for schema tests.

    Args:
        db_file: Path to the SQLite database file.
        table_name: Name of the table to create.
        columns_sql: Column definition list inside ``CREATE TABLE (...)``.
    """
    with sqlite3.connect(db_file) as conn:
        conn.execute(f"CREATE TABLE {table_name} ({columns_sql})")
        conn.commit()


def test_rejects_invalid_glitch_model_and_init_args(tmp_path: Path) -> None:
    """Verify constructor validates ``glitch_model``, policy, and timing args.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "invalid.db"

    with pytest.raises(TypeError, match="DefaultGlitchData"):
        SQLiteLogger(glitch_model=cast(Any, object), db_path=db_file)

    with pytest.raises(TypeError, match="DefaultGlitchData"):
        SQLiteLogger(glitch_model=cast(Any, "not_a_class"), db_path=db_file)

    with pytest.raises(TypeError, match="concrete subclass"):
        SQLiteLogger(glitch_model=DefaultGlitchData, db_path=db_file)

    with pytest.raises(TypeError, match="concrete subclass"):
        SQLiteLogger(glitch_model=AbstractCustomGlitch, db_path=db_file)

    with pytest.raises(TypeError, match="ExistingDBPolicy"):
        SQLiteLogger(
            glitch_model=SampleGlitchData,
            db_path=db_file,
            existing_db=cast(Any, "extend"),
        )

    with pytest.raises(ValueError, match="busy_timeout"):
        SQLiteLogger(glitch_model=SampleGlitchData, db_path=":memory:", busy_timeout=-1)

    with pytest.raises(ValueError, match="max_retries"):
        SQLiteLogger(glitch_model=SampleGlitchData, db_path=":memory:", max_retries=0)

    with pytest.raises(ValueError, match="retry_delay"):
        SQLiteLogger(
            glitch_model=SampleGlitchData, db_path=":memory:", retry_delay=-0.1
        )


def test_in_memory_database_and_pragmas() -> None:
    """Verify ``":memory:"`` support, PRAGMA configuration, and scoped tables."""
    with SQLiteLogger(
        SampleGlitchData,
        result_categories=[ResultCategory(name="ok", description="Normal")],
        db_path=":memory:",
        busy_timeout=2.5,
    ) as exp:
        assert exp.db_path == ":memory:"
        assert exp.glitch_model is SampleGlitchData
        assert not exp.is_closed

        with exp._engine.connect() as conn:
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar()
            timeout_ms = conn.execute(text("PRAGMA busy_timeout")).scalar()
        assert fk == 1
        assert timeout_ms == 2500

        table_names = set(inspect(exp._engine).get_table_names())
        assert table_names == {"campaign_metadata", "result_categories", "glitch_data"}
        assert "separate_glitch_data" not in table_names

        exp.add_data(SampleGlitchData(result="ok", voltage=200, delay=10.0))
        assert len(exp.get_data()) == 1

    assert exp.is_closed


def test_file_database_pragmas_and_parent_dir_creation(tmp_path: Path) -> None:
    """Verify file-backed DBs create parent directories and enable WAL mode.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "nested" / "dir" / "campaign.db"
    with SQLiteLogger(SampleGlitchData, db_path=db_file) as exp:
        assert db_file.exists()
        assert exp.db_path == db_file
        with exp._engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar()
        assert str(journal_mode).lower() == "wal"


def test_categories_metadata_and_data_crud(tmp_path: Path) -> None:
    """Verify category registration, metadata upsert, inserts, and queries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "campaign.db"
    with SQLiteLogger(
        SampleGlitchData,
        result_categories=[
            ResultCategory(
                name="normal", description="Normal execution", color="#00FF00"
            )
        ],
        metadata={"target": "stm32f4", "version": 1},
        db_path=db_file,
    ) as exp:
        assert exp.add_category("glitch", "Successful fault", "#FF0000") is True
        assert exp.add_category("glitch", "Duplicate", "#FF0000") is False
        assert len(exp.result_categories) == 2

        # Property returns a copy so external mutation does not corrupt internal state
        cats_copy = exp.result_categories
        cats_copy.clear()
        assert len(exp.result_categories) == 2
        assert [c.name for c in exp.get_categories()] == ["glitch", "normal"]

        exp.add_metadata({})
        exp.add_metadata({"version": 2, "probe": "1mm"})
        assert exp.get_metadata() == {"target": "stm32f4", "version": 2, "probe": "1mm"}

        exp.add_data(SampleGlitchData(result="glitch", voltage=250, delay=12.5))
        exp.add_data(SampleGlitchData(result=None, voltage=180, delay=5.0))
        exp.add_data_many([])
        exp.add_data_many(
            [
                SampleGlitchData(result="normal", voltage=150, delay=1.0),
                SampleGlitchData(result="glitch", voltage=260, delay=13.0),
            ]
        )

        all_rows = exp.get_data()
        assert len(all_rows) == 4
        assert len(exp.get_data(result="glitch")) == 2
        assert len(exp.get_data(result="normal")) == 1
        assert all_rows[0].voltage == 250
        assert all_rows[0].timestamp is not None

        glitch_rows = exp.get_data(result="glitch", limit=1, offset=1)
        assert len(glitch_rows) == 1
        assert glitch_rows[0].voltage == 260


def test_foreign_key_enforcement_rejects_unknown_result() -> None:
    """Verify unregistered result categories trigger :class:`IntegrityError`."""
    with SQLiteLogger(SampleGlitchData, db_path=":memory:") as exp:
        with pytest.raises(IntegrityError) as exc_info:
            exp.add_data(
                SampleGlitchData(result="unregistered", voltage=200, delay=1.0)
            )
        assert error_origin(exc_info.value) is exp
        assert len(exp.get_data()) == 0


def test_validation_errors_for_categories_data_and_queries() -> None:
    """Verify argument validation on category, data, and query methods."""
    with SQLiteLogger(SampleGlitchData, db_path=":memory:") as exp:
        with pytest.raises(ValueError, match="description is required"):
            exp.add_category("no_desc")
        with pytest.raises(TypeError, match="ResultCategory"):
            exp.add_category(cast(Any, 123))

        wrong_row = SeparateTableGlitchData(result=None, power=1.5)
        with pytest.raises(TypeError, match="SampleGlitchData"):
            exp.add_data(cast(Any, wrong_row))
        with pytest.raises(TypeError, match="SampleGlitchData"):
            exp.add_data_many(cast(Any, [wrong_row]))

        with pytest.raises(ValueError, match="limit"):
            exp.get_data(limit=0)
        with pytest.raises(ValueError, match="offset"):
            exp.get_data(offset=-1)


def test_existing_db_policies(tmp_path: Path, fs_logs: LogCapture) -> None:
    """Verify AUTO_INCREMENT, FAIL, EXTEND, and OVERWRITE policies.

    Args:
        tmp_path: Pytest temporary directory fixture.
        fs_logs: FaultSmith log capture fixture.
    """
    db_file = tmp_path / "campaign.db"
    with SQLiteLogger(
        SampleGlitchData,
        result_categories=[ResultCategory(name="ok", description="OK")],
        metadata={"run": 1},
        db_path=db_file,
    ) as exp1:
        exp1.add_data(SampleGlitchData(result="ok", voltage=200, delay=5.0))

    # FAIL policy refuses to touch existing file
    with pytest.raises(FileExistsError):
        SQLiteLogger(
            SampleGlitchData,
            db_path=db_file,
            existing_db=ExistingDBPolicy.FAIL,
        )

    # AUTO_INCREMENT chooses campaign_1.db, then campaign_2.db
    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        existing_db=ExistingDBPolicy.AUTO_INCREMENT,
    ) as exp_inc1:
        assert exp_inc1.db_path == tmp_path / "campaign_1.db"
        assert len(exp_inc1.get_data()) == 0

    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        existing_db=ExistingDBPolicy.AUTO_INCREMENT,
    ) as exp_inc2:
        assert exp_inc2.db_path == tmp_path / "campaign_2.db"

    assert any("auto-incremented" in r.getMessage() for r in fs_logs.records)

    # EXTEND preserves rows, metadata, and reloads existing categories
    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        existing_db=ExistingDBPolicy.EXTEND,
    ) as exp_ext:
        assert len(exp_ext.get_data()) == 1
        assert exp_ext.get_metadata() == {"run": 1}
        assert [c.name for c in exp_ext.result_categories] == ["ok"]

    # OVERWRITE removes main DB and any stale WAL/SHM sidecars
    wal_file = tmp_path / "campaign.db-wal"
    shm_file = tmp_path / "campaign.db-shm"
    wal_file.write_bytes(b"stale")
    shm_file.write_bytes(b"stale")

    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        existing_db=ExistingDBPolicy.OVERWRITE,
    ) as exp_over:
        assert len(exp_over.get_data()) == 0
        assert exp_over.get_metadata() == {}


def test_extend_empty_existing_db_creates_missing_table(tmp_path: Path) -> None:
    """Verify EXTEND succeeds when the file exists but the glitch table does not.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "empty.db"
    sqlite3.connect(db_file).close()

    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        existing_db=ExistingDBPolicy.EXTEND,
    ) as exp:
        assert len(exp.get_data()) == 0
        exp.add_data(SampleGlitchData(result=None, voltage=100, delay=1.0))
        assert len(exp.get_data()) == 1


_ID = "id INTEGER NOT NULL PRIMARY KEY, timestamp DATETIME NOT NULL, "
_RESULT = "result VARCHAR, "
_VALUES = "voltage INTEGER NOT NULL, delay FLOAT NOT NULL"
_KEY = ", FOREIGN KEY(result) REFERENCES result_categories (name)"


@pytest.mark.parametrize(
    ("columns_sql", "column"),
    [
        (_ID + _RESULT + _VALUES + ", legacy_col INTEGER" + _KEY, "legacy_col"),
        (_ID + _RESULT + "voltage INTEGER NOT NULL" + _KEY, "delay"),
        (_ID + _RESULT + _VALUES.replace("FLOAT", "VARCHAR") + _KEY, "delay"),
        (
            _ID + _RESULT + _VALUES.replace("INTEGER NOT NULL", "INTEGER") + _KEY,
            "voltage",
        ),
        (_ID + _RESULT + _VALUES, "result"),
    ],
    ids=["extra", "missing", "type", "nullability", "foreign_key"],
)
def test_extend_rejects_mismatched_table(
    tmp_path: Path, columns_sql: str, column: str
) -> None:
    """Verify EXTEND rejects a table that differs from the model in any way.

    Args:
        tmp_path: Pytest temporary directory fixture.
        columns_sql: Column definitions of the pre-existing table.
        column: Name of the differing column expected in the error.
    """
    db_file = tmp_path / "mismatch.db"
    _create_raw_table(db_file, "glitch_data", columns_sql)

    with pytest.raises(SchemaCompatibilityError, match=rf"{column} \(database: "):
        SQLiteLogger(
            SampleGlitchData,
            db_path=db_file,
            existing_db=ExistingDBPolicy.EXTEND,
        )


def test_extend_accepts_table_written_by_the_same_model(tmp_path: Path) -> None:
    """Verify a database can be reopened with the model that created it.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "same.db"
    for voltage in (100, 200):
        with SQLiteLogger(
            DefaultedGlitchData,
            db_path=db_file,
            existing_db=ExistingDBPolicy.EXTEND,
        ) as exp:
            exp.add_data(DefaultedGlitchData(result=None, voltage=voltage))
            rows = exp.get_data()

    assert [row.voltage for row in rows] == [100, 200]


def test_commit_retries_transient_lock_and_reraises_on_exhaustion(
    monkeypatch: pytest.MonkeyPatch, fs_logs: LogCapture
) -> None:
    """Verify transient SQLite lock errors are retried and then re-raised.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        fs_logs: FaultSmith log capture fixture.
    """
    with SQLiteLogger(
        SampleGlitchData,
        db_path=":memory:",
        max_retries=3,
        retry_delay=0.0,
    ) as exp:
        real_commit = exp._session.commit
        attempts = {"count": 0}

        def flaky_commit() -> None:
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise OperationalError("INSERT", {}, Exception("database is locked"))
            real_commit()

        monkeypatch.setattr(exp._session, "commit", flaky_commit)
        exp.add_data(SampleGlitchData(result=None, voltage=210, delay=3.0))
        assert attempts["count"] == 3
        assert len(exp.get_data()) == 1
        assert any(r.levelno == logging.WARNING for r in fs_logs.records)

        # Exhausted lock retries re-raise with origin attribution
        def always_locked() -> None:
            raise OperationalError("INSERT", {}, Exception("database is locked"))

        monkeypatch.setattr(exp._session, "commit", always_locked)
        with pytest.raises(OperationalError) as exc_info:
            exp.add_data(SampleGlitchData(result=None, voltage=220, delay=4.0))
        assert error_origin(exc_info.value) is exp

        # Non-lock OperationalError fails immediately without retrying
        calls = {"count": 0}

        def disk_full() -> None:
            calls["count"] += 1
            raise OperationalError("INSERT", {}, Exception("database or disk is full"))

        monkeypatch.setattr(exp._session, "commit", disk_full)
        with pytest.raises(OperationalError):
            exp.add_data(SampleGlitchData(result=None, voltage=230, delay=5.0))
        assert calls["count"] == 1


def test_closed_logger_guards_and_idempotent_close() -> None:
    """Verify calling methods after :meth:`SQLiteLogger.close` raises RuntimeError."""
    exp = SQLiteLogger(SampleGlitchData, db_path=":memory:")
    exp.close()
    exp.close()  # Idempotent
    assert exp.is_closed

    with pytest.raises(RuntimeError, match="closed"):
        with exp:
            pass
    with pytest.raises(RuntimeError, match="closed"):
        exp.add_metadata({"k": "v"})
    with pytest.raises(RuntimeError, match="closed"):
        exp.get_metadata()
    with pytest.raises(RuntimeError, match="closed"):
        exp.add_category("ok", "OK")
    with pytest.raises(RuntimeError, match="closed"):
        exp.get_categories()
    with pytest.raises(RuntimeError, match="closed"):
        exp.add_data(SampleGlitchData(result=None, voltage=100, delay=1.0))
    with pytest.raises(RuntimeError, match="closed"):
        exp.add_data_many([SampleGlitchData(result=None, voltage=100, delay=1.0)])
    with pytest.raises(RuntimeError, match="closed"):
        exp.get_data()


def test_legacy_column_model_subclass_works() -> None:
    """Verify subclasses using SQLAlchemy 1.x ``Column(...)`` still work."""
    with SQLiteLogger(LegacyColumnGlitchData, db_path=":memory:") as exp:
        exp.add_data(LegacyColumnGlitchData(result=None, width=42))
        rows = exp.get_data()
        assert len(rows) == 1
        assert rows[0].width == 42


def test_failed_metadata_or_category_write_keeps_session_usable() -> None:
    """Verify a rejected metadata or category write does not break later writes."""
    with SQLiteLogger(SampleGlitchData, db_path=":memory:") as exp:
        with pytest.raises(StatementError) as exc_info:
            exp.add_metadata({"probe": "1mm", "bad": object()})
        assert error_origin(exc_info.value) is exp
        assert exp.get_metadata() == {}

        with pytest.raises(IntegrityError):
            exp.add_category(ResultCategory(name="broken", description=cast(Any, None)))
        assert exp.result_categories == []

        exp.add_data(SampleGlitchData(result=None, voltage=200, delay=1.0))
        assert len(exp.get_data()) == 1


def test_logged_objects_stay_readable_after_commit_and_close() -> None:
    """Verify rows and categories keep their values after later commits and close."""
    with SQLiteLogger(
        DefaultedGlitchData,
        result_categories=[ResultCategory(name="ok", description="OK")],
        db_path=":memory:",
    ) as exp:
        added = DefaultedGlitchData(result="ok", voltage=200)
        exp.add_data(added)
        queried = exp.get_data()[0]
        categories = exp.result_categories
        exp.add_data(DefaultedGlitchData(result="ok", voltage=210))

    for row in (added, queried):
        assert (row.id, row.result, row.voltage) == (1, "ok", 200)
        assert (row.notes, row.retries, row.tag, row.version) == (None, 0, "v2", 2)
        assert row.timestamp is not None
    assert (categories[0].name, categories[0].color) == ("ok", "#FFFFFF")


def test_queries_return_current_values_after_external_change(tmp_path: Path) -> None:
    """Verify reads reflect changes another connection made to held objects.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    db_file = tmp_path / "campaign.db"
    with SQLiteLogger(
        SampleGlitchData,
        result_categories=[ResultCategory(name="ok", description="OK")],
        db_path=db_file,
    ) as exp:
        row = SampleGlitchData(result="ok", voltage=200, delay=1.0)
        exp.add_data(row)
        category = exp.get_categories()[0]

        with sqlite3.connect(db_file) as conn:
            conn.execute("UPDATE glitch_data SET voltage = 999")
            conn.execute("UPDATE result_categories SET description = 'edited'")
            conn.commit()

        assert exp.get_data()[0].voltage == 999
        assert exp.get_categories()[0].description == "edited"
        assert (row.voltage, category.description) == (999, "edited")


@pytest.mark.parametrize(
    "failing_write",
    [
        lambda exp: exp.add_data(SampleGlitchData(result="nope", voltage=1, delay=1.0)),
        lambda exp: exp.add_metadata({"bad": object()}),
        lambda exp: exp.add_category(
            ResultCategory(name="x", description=cast(Any, None))
        ),
    ],
    ids=["add_data", "add_metadata", "add_category"],
)
def test_held_objects_stay_readable_after_failed_write(
    failing_write: Callable[[SQLiteLogger[SampleGlitchData]], object],
) -> None:
    """Verify a rolled-back write does not invalidate objects already handed out.

    Args:
        failing_write: Call that the database or serializer rejects.
    """
    with SQLiteLogger(
        SampleGlitchData,
        result_categories=[ResultCategory(name="ok", description="OK")],
        db_path=":memory:",
    ) as exp:
        added = SampleGlitchData(result="ok", voltage=200, delay=1.0)
        exp.add_data(added)
        queried = exp.get_data()[0]
        categories = exp.result_categories

        with pytest.raises((IntegrityError, StatementError)):
            failing_write(exp)

    assert (added.voltage, queried.voltage, categories[0].name) == (200, 200, "ok")


def test_write_retries_real_lock_without_invalidating_objects(
    tmp_path: Path, fs_logs: LogCapture
) -> None:
    """Verify a write blocked by another connection succeeds once it is released.

    Args:
        tmp_path: Pytest temporary directory fixture.
        fs_logs: FaultSmith log capture fixture.
    """
    db_file = tmp_path / "locked.db"
    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        busy_timeout=0,
        max_retries=100,
        retry_delay=0.02,
    ) as exp:
        first = SampleGlitchData(result=None, voltage=100, delay=1.0)
        exp.add_data(first)

        other = sqlite3.connect(db_file, check_same_thread=False, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.2, lambda: other.execute("COMMIT"))
        release.start()
        try:
            exp.add_data(SampleGlitchData(result=None, voltage=200, delay=2.0))
        finally:
            release.join()
            other.close()

    # No query in between: it would reload ``first`` and hide an expired state
    assert first.voltage == 100
    assert any("Database locked" in r.getMessage() for r in fs_logs.records)
    with sqlite3.connect(db_file) as conn:
        stored = conn.execute("SELECT voltage FROM glitch_data ORDER BY id")
        assert stored.fetchall() == [(100,), (200,)]


def test_editing_a_returned_row_does_not_change_the_database() -> None:
    """Verify returned rows are snapshots and are never written back implicitly."""
    with SQLiteLogger(SampleGlitchData, db_path=":memory:") as exp:
        exp.add_data(SampleGlitchData(result=None, voltage=100, delay=1.0))

        exp.get_data()[0].voltage = 777
        assert exp.get_data()[0].voltage == 100

        row = exp.get_data()[0]
        row.voltage = 888
        exp.add_data(SampleGlitchData(result=None, voltage=200, delay=2.0))
        assert [r.voltage for r in exp.get_data()] == [100, 200]


def test_adding_a_saved_row_again_updates_it_and_warns(
    fs_logs: LogCapture,
) -> None:
    """Verify re-adding a saved row object overwrites that row with a warning.

    Args:
        fs_logs: FaultSmith log capture fixture.
    """
    with SQLiteLogger(SampleGlitchData, db_path=":memory:") as exp:
        row = SampleGlitchData(result="nope", voltage=100, delay=1.0)
        with pytest.raises(IntegrityError):
            exp.add_data(row)
        row.result = None
        exp.add_data(row)
        # A retried row was never saved, so neither call above warns
        assert not [r for r in fs_logs.records if r.levelno == logging.WARNING]

        row.voltage = 200
        exp.add_data(row)
        assert [r.voltage for r in exp.get_data()] == [200]

        exp.add_data_many([row, SampleGlitchData(result=None, voltage=300, delay=1.0)])
        assert [r.voltage for r in exp.get_data()] == [200, 300]

    warnings = [r.getMessage() for r in fs_logs.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert all("id(s) [1]" in message for message in warnings)


def test_models_sharing_a_table_name_log_to_separate_databases(
    tmp_path: Path,
) -> None:
    """Verify two models with the default table name work side by side.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """

    class VoltageGlitch(DefaultGlitchData):
        """Model using the default table name."""

        #: Glitch voltage in volts.
        voltage: Mapped[int] = mapped_column()

    class EmfiGlitch(DefaultGlitchData):
        """Second model using the default table name."""

        #: Coil power in percent.
        power: Mapped[int] = mapped_column()

    assert VoltageGlitch.__tablename__ == EmfiGlitch.__tablename__ == "glitch_data"

    categories = [ResultCategory(name="ok", description="OK")]
    with (
        SQLiteLogger(VoltageGlitch, categories, db_path=tmp_path / "v.db") as voltage,
        SQLiteLogger(EmfiGlitch, db_path=tmp_path / "e.db") as emfi,
    ):
        voltage.add_data(VoltageGlitch(result="ok", voltage=1))
        emfi.add_data(EmfiGlitch(result=None, power=2))
        with pytest.raises(IntegrityError):
            voltage.add_data(VoltageGlitch(result="unknown", voltage=3))

        assert [row.voltage for row in voltage.get_data()] == [1]
        assert [row.power for row in emfi.get_data()] == [2]

    with pytest.raises(SchemaCompatibilityError, match="power"):
        SQLiteLogger(
            EmfiGlitch, db_path=tmp_path / "v.db", existing_db=ExistingDBPolicy.EXTEND
        )


@pytest.mark.filterwarnings("ignore:This declarative base already contains a class")
def test_model_class_can_be_defined_again() -> None:
    """Verify redefining a model, as a re-run notebook cell does, works."""
    for _ in range(2):

        class NotebookGlitch(DefaultGlitchData):
            """Model defined twice under the same name."""

            #: Glitch voltage in volts.
            voltage: Mapped[int] = mapped_column()

        with SQLiteLogger(NotebookGlitch, db_path=":memory:") as exp:
            exp.add_data(NotebookGlitch(result=None, voltage=1))
            assert len(exp.get_data()) == 1


def test_category_objects_can_be_shared_between_loggers(tmp_path: Path) -> None:
    """Verify the same category objects are stored in every logger's database.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    categories = [ResultCategory(name="ok", description="OK")]
    with (
        SQLiteLogger(SampleGlitchData, categories, db_path=tmp_path / "a.db") as a,
        SQLiteLogger(SampleGlitchData, categories, db_path=tmp_path / "b.db") as b,
    ):
        for exp in (a, b):
            exp.add_data(SampleGlitchData(result="ok", voltage=1, delay=1.0))
            assert [(c.name, c.color) for c in exp.get_categories()] == [
                ("ok", "#FFFFFF")
            ]


@pytest.mark.parametrize(
    ("write", "query", "expected"),
    [
        (
            lambda exp: exp.add_metadata({"probe": "1mm"}),
            "SELECT key FROM campaign_metadata",
            "probe",
        ),
        (
            lambda exp: exp.add_category("reset", "Target reset"),
            "SELECT name FROM result_categories",
            "reset",
        ),
    ],
    ids=["add_metadata", "add_category"],
)
def test_metadata_and_category_writes_retry_real_lock(
    tmp_path: Path,
    fs_logs: LogCapture,
    write: Callable[[SQLiteLogger[SampleGlitchData]], object],
    query: str,
    expected: str,
) -> None:
    """Verify metadata and category writes wait for another writer to finish.

    Args:
        tmp_path: Pytest temporary directory fixture.
        fs_logs: FaultSmith log capture fixture.
        write: Logger call performed while the database is locked.
        query: SQL selecting the written value.
        expected: Value the write must have stored.
    """
    db_file = tmp_path / "locked.db"
    with SQLiteLogger(
        SampleGlitchData,
        db_path=db_file,
        busy_timeout=0,
        max_retries=100,
        retry_delay=0.02,
    ) as exp:
        other = sqlite3.connect(db_file, check_same_thread=False, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.2, lambda: other.execute("COMMIT"))
        release.start()
        try:
            write(exp)
        finally:
            release.join()
            other.close()

    assert any("Database locked" in r.getMessage() for r in fs_logs.records)
    with sqlite3.connect(db_file) as conn:
        assert conn.execute(query).fetchall() == [(expected,)]


@pytest.mark.parametrize("name", ["run?1.db", "run#1.db"])
def test_database_path_with_url_characters(tmp_path: Path, name: str) -> None:
    """Verify characters with a meaning in URLs stay part of the file name.

    Args:
        tmp_path: Pytest temporary directory fixture.
        name: Database file name under test.
    """
    db_file = tmp_path / name
    with SQLiteLogger(SampleGlitchData, db_path=db_file) as exp:
        exp.add_data(SampleGlitchData(result=None, voltage=1, delay=1.0))

    assert sorted(p.name for p in tmp_path.iterdir()) == [name]
