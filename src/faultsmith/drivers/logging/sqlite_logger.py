# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""SQLite-backed logger for fault-injection campaign results."""

from __future__ import annotations

__doc_title__ = "SQLite Logger"

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from sqlalchemy import (
    JSON,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    inspect,
    select,
)
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from faultsmith.core import (
    tag_errors,
    validate_int,
    validate_non_negative_finite,
    validate_positive_int,
)
from faultsmith.log import SourceLogger, get_logger


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for experiment logging models."""


class CampaignMetadata(Base):
    """Key-value metadata entry describing a fault-injection campaign."""

    __tablename__ = "campaign_metadata"

    #: Unique metadata key name.
    key: Mapped[str] = mapped_column(String, primary_key=True)

    #: JSON-serializable metadata value.
    value: Mapped[Any] = mapped_column(JSON, nullable=False)


class ResultCategory(Base):
    """Classification category for fault-injection experiment outcomes."""

    __tablename__ = "result_categories"

    #: Unique category identifier referenced by :attr:`DefaultGlitchData.result`.
    name: Mapped[str] = mapped_column(String, primary_key=True)

    #: Human-readable description of the outcome category.
    description: Mapped[str] = mapped_column(String, nullable=False)

    #: Hex color string used for plotting and UI display.
    color: Mapped[str] = mapped_column(String, default="#FFFFFF", nullable=False)


class DefaultGlitchData(Base):
    """Abstract base table for per-attempt fault-injection records.

    Subclass this model to define campaign-specific parameter and measurement
    columns. Subclasses inherit ``__tablename__ = "glitch_data"`` unless they
    override it.

    Each concrete subclass gets its own :class:`~sqlalchemy.MetaData`, so
    several models can use the same table name in different databases. The
    ``result_categories`` table is copied into it, which means a
    ``ForeignKey`` to any other table does not resolve.
    """

    __tablename__ = "glitch_data"
    __abstract__ = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Give each concrete subclass a separate table registry.

        SQLAlchemy rejects a table name that is defined twice in one
        ``MetaData``, even if the tables belong to different databases.

        Args:
            **kwargs: Class keyword arguments forwarded to SQLAlchemy.
        """
        if not cls.__dict__.get("__abstract__", False):
            cls.metadata = MetaData()
            # Target of the ``result`` foreign key
            _table_of(ResultCategory).to_metadata(cls.metadata)
        super().__init_subclass__(**kwargs)

    #: Auto-incrementing primary key for each logged attempt.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    #: UTC timestamp recorded when the row is persisted. SQLite stores no time
    #: zone, so loaded values are naive. Pass UTC if you set it yourself.
    timestamp: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    #: Outcome category name referencing :attr:`ResultCategory.name`.
    result: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("result_categories.name"),
        nullable=True,
    )


class ExistingDBPolicy(StrEnum):
    """Strategy applied when the target SQLite database file already exists."""

    #: Choose a unique ``<stem>_<n><suffix>`` filename alongside the existing file.
    AUTO_INCREMENT = "auto_increment"

    #: Open the existing database after verifying schema compatibility.
    EXTEND = "extend"

    #: Delete the existing database (and WAL sidecars) and start fresh.
    OVERWRITE = "overwrite"

    #: Raise :class:`FileExistsError` rather than modifying or renaming files.
    FAIL = "fail"


class SchemaCompatibilityError(ValueError):
    """Raised when an existing database schema does not match the glitch model."""


def _is_locked_error(err: OperationalError) -> bool:
    """Return ``True`` if ``err`` indicates a transient SQLite lock contention.

    Args:
        err: SQLAlchemy operational error raised during a write.

    Returns:
        ``True`` when the underlying SQLite error message reports a locked
        database or table.
    """
    msg = str(err).lower()
    return "database is locked" in msg or "database table is locked" in msg


def _remove_db_files(path: Path) -> None:
    """Remove a SQLite database file and any ``-wal`` / ``-shm`` sidecars.

    Args:
        path: Path to the main SQLite database file.
    """
    path.unlink()
    for suffix in ("-wal", "-shm"):
        path.with_name(f"{path.name}{suffix}").unlink(missing_ok=True)


def _next_available_path(path: Path) -> Path:
    """Return the first non-existent ``<stem>_<n><suffix>`` sibling of ``path``.

    Args:
        path: Requested database file path that already exists.

    Returns:
        A non-existent sibling path with a numeric suffix.
    """
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _validate_glitch_model(glitch_model: object) -> None:
    """Validate that ``glitch_model`` is a concrete :class:`DefaultGlitchData` class.

    Args:
        glitch_model: Candidate model class supplied by the caller.

    Raises:
        TypeError: If ``glitch_model`` is not a concrete subclass of
            :class:`DefaultGlitchData`.
    """
    if not isinstance(glitch_model, type) or not issubclass(
        glitch_model, DefaultGlitchData
    ):
        raise TypeError("glitch_model must be a subclass of DefaultGlitchData.")
    if glitch_model is DefaultGlitchData or glitch_model.__dict__.get(
        "__abstract__", False
    ):
        raise TypeError(
            "glitch_model must be a concrete subclass of DefaultGlitchData, "
            "not an abstract base class."
        )


def _describe_columns(engine: Engine, table_name: str) -> dict[str, str]:
    """Return a comparable description of each column of a table.

    Args:
        engine: Engine connected to the database that holds the table.
        table_name: Name of an existing table.

    Returns:
        Mapping of column names to their type, nullability and referenced
        column.
    """
    inspector = inspect(engine)
    columns = {
        col["name"]: f"{col['type']} {'NULL' if col['nullable'] else 'NOT NULL'}"
        for col in inspector.get_columns(table_name)
    }
    for key in inspector.get_foreign_keys(table_name):
        for name, referred in zip(
            key["constrained_columns"], key["referred_columns"], strict=True
        ):
            columns[name] += f" REFERENCES {key['referred_table']}.{referred}"
    return columns


def _table_of(model: type[Base]) -> Table:
    """Return the underlying SQLAlchemy :class:`~sqlalchemy.Table` of ``model``.

    Args:
        model: Concrete mapped SQLAlchemy model class.

    Returns:
        The mapped :class:`~sqlalchemy.Table` instance.

    Raises:
        TypeError: If ``model`` is not mapped to a concrete table.
    """
    table = model.__table__
    if not isinstance(table, Table):
        raise TypeError(f"{model.__name__} is not mapped to a SQLAlchemy Table.")
    return table


class SQLiteLogger[T: DefaultGlitchData]:
    """SQLite-backed logger for fault-injection campaign results.

    Stores campaign-level key-value metadata (:class:`CampaignMetadata`),
    registered outcome categories (:class:`ResultCategory`), and per-attempt
    rows using a caller-defined subclass of :class:`DefaultGlitchData`.

    Every SQLite connection enables ``PRAGMA foreign_keys=ON`` and a native
    ``busy_timeout``. File-backed databases also enable ``PRAGMA journal_mode=WAL``
    so external analysis tools can read while a campaign is running.

    Examples:
        .. code-block:: python

            from sqlalchemy.orm import Mapped, mapped_column

            from faultsmith.drivers.logging import (
                DefaultGlitchData,
                ResultCategory,
                SQLiteLogger,
            )


            class MyGlitch(DefaultGlitchData):
                voltage: Mapped[int] = mapped_column(nullable=False)
                delay: Mapped[float] = mapped_column(nullable=False)


            with SQLiteLogger(
                MyGlitch,
                result_categories=[
                    ResultCategory(name="ok", description="Normal execution"),
                ],
                db_path=":memory:",
            ) as exp:
                exp.add_data(MyGlitch(result="ok", voltage=200, delay=12.5))
    """

    #: Concrete glitch-data model class managed by this logger.
    _glitch_model: type[T]

    #: Resolved database path, or ``":memory:"`` for an in-memory database.
    _db_path: Path | str

    #: Whether this logger is backed by an in-memory SQLite database.
    _is_memory: bool

    #: SQLite busy timeout in milliseconds.
    _busy_timeout_ms: int

    #: Maximum number of write attempts on transient lock contention.
    _max_retries: int

    #: Delay in seconds between lock-contention retries.
    _retry_delay: float

    #: Underlying SQLAlchemy engine.
    _engine: Engine

    #: Active SQLAlchemy ORM session.
    _session: Session

    #: Registered result categories synchronized with the database.
    _result_categories: list[ResultCategory]

    #: Whether :meth:`close` has been called.
    _closed: bool

    #: Structured logger for this experiment database instance.
    _logger: SourceLogger

    def __init__(
        self,
        glitch_model: type[T],
        result_categories: Sequence[ResultCategory] | None = None,
        metadata: Mapping[str, Any] | None = None,
        db_path: str | Path = "fi_results.db",
        *,
        existing_db: ExistingDBPolicy = ExistingDBPolicy.AUTO_INCREMENT,
        busy_timeout: float = 5.0,
        max_retries: int = 5,
        retry_delay: float = 0.25,
    ) -> None:
        """Initialize the SQLite campaign logger.

        Args:
            glitch_model: Concrete subclass of :class:`DefaultGlitchData` used
                to store per-attempt glitch records.
            result_categories: Optional sequence of :class:`ResultCategory`
                objects to register on startup. Defaults to ``None``.
            metadata: Optional key-value pairs persisted to the campaign
                metadata table. Defaults to ``None``.
            db_path: Path to the SQLite database file, or ``":memory:"`` for an
                in-memory database. Defaults to ``"fi_results.db"``.
            existing_db: Policy applied when ``db_path`` already exists on disk.
                Defaults to :attr:`ExistingDBPolicy.AUTO_INCREMENT`.
            busy_timeout: SQLite ``PRAGMA busy_timeout`` duration in seconds.
                Defaults to ``5.0``.
            max_retries: Maximum number of write attempts when SQLite reports
                transient lock contention. Defaults to ``5``.
            retry_delay: Delay in seconds between lock-contention retries.
                Defaults to ``0.25``.

        Raises:
            TypeError: If ``glitch_model`` is not a concrete subclass of
                :class:`DefaultGlitchData`, or if ``existing_db`` is not an
                :class:`ExistingDBPolicy`.
            FileExistsError: If ``db_path`` exists and ``existing_db`` is
                :attr:`ExistingDBPolicy.FAIL`.
            OSError: If an existing database file cannot be removed when
                ``existing_db`` is :attr:`ExistingDBPolicy.OVERWRITE`.
            SchemaCompatibilityError: If ``existing_db`` is
                :attr:`ExistingDBPolicy.EXTEND` and the existing glitch table
                does not match ``glitch_model``.
        """
        _validate_glitch_model(glitch_model)
        if not isinstance(existing_db, ExistingDBPolicy):
            raise TypeError(
                f"existing_db must be an ExistingDBPolicy, got "
                f"{type(existing_db).__name__}."
            )

        timeout_s = validate_non_negative_finite(busy_timeout, "busy_timeout")
        self._busy_timeout_ms = int(round(timeout_s * 1000))
        self._max_retries = validate_positive_int(max_retries, "max_retries")
        self._retry_delay = validate_non_negative_finite(retry_delay, "retry_delay")

        self._glitch_model = glitch_model
        self._result_categories = []
        self._closed = False

        raw_path = str(db_path)
        self._is_memory = raw_path == ":memory:"
        extending = False

        if self._is_memory:
            self._db_path = ":memory:"
            self._logger = get_logger(self, instance_id=":memory:")
        else:
            resolved = Path(db_path).expanduser()
            self._logger = get_logger(self, instance_id=str(resolved))
            if resolved.exists():
                if existing_db is ExistingDBPolicy.FAIL:
                    raise FileExistsError(f"Database already exists: {resolved}")
                if existing_db is ExistingDBPolicy.OVERWRITE:
                    _remove_db_files(resolved)
                    self._logger.info("Overwrote existing database at %s", resolved)
                elif existing_db is ExistingDBPolicy.AUTO_INCREMENT:
                    resolved = _next_available_path(resolved)
                    self._logger = get_logger(self, instance_id=str(resolved))
                    self._logger.info(
                        "Database file exists; using auto-incremented path %s",
                        resolved,
                    )
                else:
                    extending = True

            resolved.parent.mkdir(parents=True, exist_ok=True)
            self._db_path = resolved

        # URL.create keeps a "?" in the path from being read as a URL query
        url = URL.create("sqlite", database=str(self._db_path))
        self._engine = create_engine(url)
        self._install_sqlite_pragmas()

        try:
            if extending:
                self._verify_schema()

            tables = [_table_of(CampaignMetadata), _table_of(ResultCategory)]
            Base.metadata.create_all(self._engine, tables=tables)
            glitch_table = _table_of(self._glitch_model)
            glitch_table.metadata.create_all(self._engine, tables=[glitch_table])

            # Objects handed to the caller are snapshots: commits do not expire
            # them, edits are never flushed by queries, and every write first
            # releases them so that a rollback cannot expire them.
            session_factory = sessionmaker(
                bind=self._engine, expire_on_commit=False, autoflush=False
            )
            self._session = session_factory()

            if extending:
                self._result_categories = list(
                    self._session.scalars(
                        select(ResultCategory).order_by(ResultCategory.name)
                    )
                )

            if result_categories:
                for cat in result_categories:
                    self.add_category(cat)

            if metadata:
                self.add_metadata(metadata)
        except BaseException:
            self.close()
            raise

    @property
    def db_path(self) -> Path | str:
        """Resolved database path, or ``":memory:"`` for an in-memory database."""
        return self._db_path

    @property
    def glitch_model(self) -> type[T]:
        """Concrete :class:`DefaultGlitchData` subclass used by this logger."""
        return self._glitch_model

    @property
    def is_closed(self) -> bool:
        """Whether :meth:`close` has been called on this logger."""
        return self._closed

    @property
    def result_categories(self) -> list[ResultCategory]:
        """Copy of the registered :class:`ResultCategory` objects."""
        return list(self._result_categories)

    def __enter__(self) -> Self:
        """Enter the context manager and return this logger.

        Returns:
            This :class:`SQLiteLogger` instance.

        Raises:
            RuntimeError: If the logger has already been closed.
        """
        self._ensure_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close the logger when leaving a ``with`` block.

        Args:
            exc_type: Exception class raised inside the block, if any.
            exc_val: Exception instance raised inside the block, if any.
            exc_tb: Traceback of the exception, if any.
        """
        self.close()

    def _ensure_open(self) -> None:
        """Raise :class:`RuntimeError` if the logger has been closed.

        Raises:
            RuntimeError: If :meth:`close` was already called.
        """
        if self._closed:
            raise RuntimeError("SQLiteLogger is closed.")

    def _install_sqlite_pragmas(self) -> None:
        """Register SQLite connection PRAGMAs on the SQLAlchemy engine."""
        busy_ms = self._busy_timeout_ms
        is_memory = self._is_memory

        @event.listens_for(self._engine, "connect")
        def _on_connect(dbapi_connection: Any, _connection_record: Any) -> None:
            """Apply the PRAGMAs to a newly opened connection.

            Args:
                dbapi_connection: Raw :mod:`sqlite3` connection.
                _connection_record: Pool record of the connection (unused).
            """
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute(f"PRAGMA busy_timeout={busy_ms}")
                if not is_memory:
                    cursor.execute("PRAGMA journal_mode=WAL")
            finally:
                cursor.close()

    def _verify_schema(self) -> None:
        """Check that an existing glitch table matches ``glitch_model``.

        The existing table is compared with the one this logger would create:
        column names, types, nullability and foreign keys must be equal. A
        database without the table passes, because the table is then created.

        Raises:
            SchemaCompatibilityError: If any column differs.
        """
        table = _table_of(self._glitch_model)
        if not inspect(self._engine).has_table(table.name):
            return

        reference = create_engine("sqlite://")
        try:
            table.metadata.create_all(reference)
            expected = _describe_columns(reference, table.name)
        finally:
            reference.dispose()
        existing = _describe_columns(self._engine, table.name)

        differences = [
            f"{name} (database: {existing.get(name, 'missing')}, "
            f"model: {expected.get(name, 'missing')})"
            for name in sorted(existing.keys() | expected.keys())
            if existing.get(name) != expected.get(name)
        ]
        if differences:
            raise SchemaCompatibilityError(
                f"Existing database table {table.name!r} does not match "
                f"{self._glitch_model.__name__}: {'; '.join(differences)}."
            )

    def _commit_with_retry(self, pending_rows: Sequence[Any]) -> None:
        """Commit ``pending_rows`` in one transaction, warning about saved ones.

        Args:
            pending_rows: ORM instances to add.
        """
        saved_ids = [
            state.identity[0]
            for row in pending_rows
            if (state := inspect(row)).has_identity
        ]
        if saved_ids:
            self._logger.warning(
                "Row(s) with id(s) %s already exist in the db and will be overwritten.",
                saved_ids,
            )

        self._write_with_retry(lambda: self._session.add_all(pending_rows))

    def _write_with_retry[R](self, stage: Callable[[], R]) -> R:
        """Stage changes and commit them, retrying transient SQLite locks.

        Previously returned objects are released from the session first, so a
        rollback cannot expire them. A failed attempt is always rolled back;
        without that, every later write raises SQLAlchemy's
        :class:`~sqlalchemy.exc.PendingRollbackError`.

        * **Transient lock contention** (``"database is locked"`` or
          ``"database table is locked"``): retried up to :attr:`_max_retries`
          total attempts with a :attr:`_retry_delay` second sleep between
          attempts, logging a ``WARNING`` on each retry. This acts as a
          fallback when contention outlasts SQLite's ``PRAGMA busy_timeout``.
        * **Non-lock operational errors** (for example, disk full or read-only
          database) and **exhausted lock retries**: logged at ``ERROR`` and
          re-raised immediately.
        * **All other exceptions** (such as :class:`~sqlalchemy.exc.IntegrityError`
          from foreign-key or ``NOT NULL`` violations): logged at ``ERROR`` and
          re-raised without retrying.

        Args:
            stage: Adds or changes objects in the session without committing.
                It is called again on every attempt.

        Returns:
            The value returned by ``stage``.

        Raises:
            OperationalError: If lock retries are exhausted or a non-lock
                operational error occurs.
            Exception: Any other error raised by ``stage`` or the commit (for
                example, :class:`~sqlalchemy.exc.IntegrityError`).
        """
        attempt = 1
        while True:
            try:
                self._session.expunge_all()
                result = stage()
                self._session.commit()
                return result
            except OperationalError as err:
                self._session.rollback()
                if _is_locked_error(err) and attempt < self._max_retries:
                    self._logger.warning(
                        "Database locked on write (attempt %d/%d); retrying in %.2fs",
                        attempt,
                        self._max_retries,
                        self._retry_delay,
                    )
                    time.sleep(self._retry_delay)
                    attempt += 1
                    continue
                self._logger.error(
                    "Failed to commit to database after %d attempt(s): %s",
                    attempt,
                    err,
                )
                raise
            except BaseException as err:
                self._session.rollback()
                self._logger.error("Database write failed: %s", err)
                raise

    @tag_errors
    def add_metadata(self, params: Mapping[str, Any]) -> None:
        """Add or update static key-value parameters in campaign metadata.

        Existing keys are updated in place; new keys are inserted.

        Args:
            params: Mapping of metadata keys to JSON-serializable values.

        Raises:
            RuntimeError: If the logger has been closed.
        """
        self._ensure_open()
        if not params:
            return

        def _upsert() -> None:
            """Add new keys to the session and update existing ones."""
            for key, value in params.items():
                record = self._session.get(CampaignMetadata, key)
                if record is not None:
                    record.value = value
                else:
                    self._session.add(CampaignMetadata(key=key, value=value))

        self._write_with_retry(_upsert)
        self._logger.info("Updated %d campaign metadata entr(ies)", len(params))

    @tag_errors
    def get_metadata(self) -> dict[str, Any]:
        """Return all persisted campaign metadata as a dictionary.

        Returns:
            Mapping of metadata keys to their stored values.

        Raises:
            RuntimeError: If the logger has been closed.
        """
        self._ensure_open()
        rows = self._session.scalars(
            select(CampaignMetadata).order_by(CampaignMetadata.key)
        )
        return {row.key: row.value for row in rows}

    @tag_errors
    def add_category(
        self,
        category_or_name: ResultCategory | str,
        description: str | None = None,
        color: str = "#FFFFFF",
    ) -> bool:
        """Register a result category in the database and :attr:`result_categories`.

        Accepts either a pre-built :class:`ResultCategory` instance or
        ``(name, description, color)`` arguments:

        .. code-block:: python

            exp.add_category(ResultCategory(name="ok", description="Normal"))
            exp.add_category("glitch", "Successful fault", "#FF0000")

        If a category with the same name already exists in the database, it is
        left unchanged and ``False`` is returned.

        Args:
            category_or_name: A :class:`ResultCategory` instance, or a category
                name string.
            description: Human-readable description; required when
                ``category_or_name`` is a string. Defaults to ``None``.
            color: Hex color string used for UI display. Defaults to
                ``"#FFFFFF"``.

        Returns:
            ``True`` if the category was newly inserted, ``False`` if it
            already existed.

        Raises:
            RuntimeError: If the logger has been closed.
            ValueError: If ``category_or_name`` is a string and ``description``
                is ``None``.
            TypeError: If ``category_or_name`` is neither a
                :class:`ResultCategory` nor a ``str``.
        """
        self._ensure_open()

        if isinstance(category_or_name, ResultCategory):
            # Store a copy: a saved instance stays bound to its own database
            new_cat = ResultCategory(
                name=category_or_name.name,
                description=category_or_name.description,
                color=category_or_name.color,
            )
        elif isinstance(category_or_name, str):
            if description is None:
                raise ValueError(
                    "A description is required when adding a category by name."
                )
            new_cat = ResultCategory(
                name=category_or_name, description=description, color=color
            )
        else:
            raise TypeError(
                "First argument must be a ResultCategory object or a name string."
            )

        def _insert_if_new() -> bool:
            """Add the category to the session unless its name is taken.

            Returns:
                ``True`` if the category was added.
            """
            if self._session.get(ResultCategory, new_cat.name) is not None:
                return False
            self._session.add(new_cat)
            return True

        if not self._write_with_retry(_insert_if_new):
            self._logger.debug("Category %r already exists; skipping", new_cat.name)
            return False
        self._result_categories.append(new_cat)
        self._logger.info("Added result category %r", new_cat.name)
        return True

    @tag_errors
    def get_categories(self) -> list[ResultCategory]:
        """Return all result categories stored in the database, ordered by name.

        Returns:
            List of :class:`ResultCategory` rows.

        Raises:
            RuntimeError: If the logger has been closed.
        """
        self._ensure_open()
        stmt = select(ResultCategory).order_by(ResultCategory.name)
        return list(
            self._session.scalars(stmt, execution_options={"populate_existing": True})
        )

    @tag_errors
    def add_data(self, data_row: T) -> None:
        """Persist a single glitch data row to the database.

        Create a new object for each attempt. Adding an already saved object
        again updates its row and logs a ``WARNING``.

        Args:
            data_row: Populated instance of :attr:`glitch_model`.

        Raises:
            RuntimeError: If the logger has been closed.
            TypeError: If ``data_row`` is not an instance of
                :attr:`glitch_model`.
        """
        self._ensure_open()
        if not isinstance(data_row, self._glitch_model):
            raise TypeError(
                f"data_row must be an instance of {self._glitch_model.__name__}, "
                f"got {type(data_row).__name__}."
            )
        self._commit_with_retry([data_row])

    @tag_errors
    def add_data_many(self, data_rows: Sequence[T]) -> None:
        """Persist multiple glitch data rows in a single transaction.

        Args:
            data_rows: Sequence of populated instances of :attr:`glitch_model`.

        Raises:
            RuntimeError: If the logger has been closed.
            TypeError: If any item in ``data_rows`` is not an instance of
                :attr:`glitch_model`.
        """
        self._ensure_open()
        if not data_rows:
            return
        for row in data_rows:
            if not isinstance(row, self._glitch_model):
                raise TypeError(
                    f"All data_rows must be instances of "
                    f"{self._glitch_model.__name__}, got {type(row).__name__}."
                )
        self._commit_with_retry(data_rows)

    @tag_errors
    def get_data(
        self,
        *,
        result: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[T]:
        """Query logged glitch data rows ordered by primary key ``id``.

        The returned rows are snapshots: changing their attributes does not
        change the database.

        Args:
            result: Optional result category name to filter by. Defaults to
                ``None`` (all categories).
            limit: Optional maximum number of rows to return. Defaults to
                ``None`` (no limit).
            offset: Number of leading rows to skip. Defaults to ``0``.

        Returns:
            List of matching :attr:`glitch_model` instances.

        Raises:
            RuntimeError: If the logger has been closed.
            ValueError: If ``limit`` is not positive or ``offset`` is negative.
            TypeError: If ``limit`` or ``offset`` is not an integer.
        """
        self._ensure_open()
        validated_offset = validate_int(offset, "offset", min_value=0)
        validated_limit = (
            validate_positive_int(limit, "limit") if limit is not None else None
        )

        stmt = select(self._glitch_model).order_by(self._glitch_model.id)
        if result is not None:
            stmt = stmt.where(self._glitch_model.result == result)
        if validated_offset:
            stmt = stmt.offset(validated_offset)
        if validated_limit is not None:
            stmt = stmt.limit(validated_limit)

        return list(
            self._session.scalars(stmt, execution_options={"populate_existing": True})
        )

    def close(self) -> None:
        """Close the SQLAlchemy session and dispose the database engine.

        Safe to call multiple times.
        """
        if self._closed:
            return
        self._closed = True
        session = getattr(self, "_session", None)
        if session is not None:
            session.close()
        engine = getattr(self, "_engine", None)
        if engine is not None:
            engine.dispose()


__all__ = [
    "Base",
    "CampaignMetadata",
    "DefaultGlitchData",
    "ExistingDBPolicy",
    "ResultCategory",
    "SQLiteLogger",
    "SchemaCompatibilityError",
]
