"""SQLite-backed logger for fault injection campaign results."""

# ---------------------------------------------------------------------------- #
#                                 SQLite Logger                                #
# ---------------------------------------------------------------------------- #
import os
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    create_engine,
    inspect,
)
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()


class CampaignMetadata(Base):
    __tablename__ = "campaign_metadata"

    key = Column(String, primary_key=True)
    value = Column(JSON, nullable=False)


class ResultCategory(Base):
    __tablename__ = "result_categories"

    name = Column(String, primary_key=True)
    description = Column(String, nullable=False)
    color = Column(String, default="#FFFFFF")


class DefaultGlitchData(Base):
    __tablename__ = "glitch_data"
    __abstract__ = True

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    result = Column(String, ForeignKey("result_categories.name"))


class SQLiteLogger:
    """SQLite-backed logger for fault injection campaigns."""

    #: The result categories registered with this logger instance.
    #: Populated on initialisation from the ``result_categories`` argument and
    #: updated automatically whenever :meth:`add_category` successfully
    #: persists a new category to the database.
    result_categories: list[ResultCategory]

    def __init__(
        self,
        glitch_model: type[DefaultGlitchData],
        result_categories: list[ResultCategory] | None = None,
        metadata: dict[str, Any] | None = None,
        db_path: str = "fi_results.db",
        extend_existing_db: bool = False,
        overwrite_existing_db: bool = False,
    ) -> None:
        """Initialize the SQLiteLogger.

        Args:
            glitch_model: The SQLAlchemy model class used to store glitch
                results. Must be a subclass of :class:`DefaultGlitchData`.
            result_categories: An optional list of :class:`ResultCategory`
                objects to register on creation. Defaults to ``None``.
            metadata: Optional key-value pairs written to the campaign
                metadata table. Defaults to ``None``.
            db_path: Path to the SQLite database file. Defaults to
                ``"fi_results.db"``.
            extend_existing_db: When ``True``, opens an existing database
                and verifies schema compatibility instead of creating a new
                one. Defaults to ``False``.
            overwrite_existing_db: When ``True``, silently removes an
                existing database file before creating a fresh one.
                Defaults to ``False``.

        Raises:
            TypeError: If ``glitch_model`` does not inherit from
                :class:`DefaultGlitchData`.
            OSError: If an existing database file cannot be removed when
                ``overwrite_existing_db`` is ``True``.
            ValueError: If the existing database schema is incompatible
                when ``extend_existing_db`` is ``True``.
        """
        if result_categories is None:
            result_categories = []

        self.result_categories: list[ResultCategory] = []

        if not issubclass(glitch_model, DefaultGlitchData):
            raise TypeError("glitch_model must inherit from DefaultGlitchData.")
        self.glitch_model = glitch_model

        # Handle file pre-existence conflicts
        db_exists = os.path.exists(db_path)
        if db_exists:
            if overwrite_existing_db:
                try:
                    os.remove(db_path)
                    db_exists = False  # Reset flag since file is gone now
                    print(f"INFO: Existing database at '{db_path}' was overwritten.")
                except OSError as e:
                    raise OSError(f"Could not overwrite existing database file: {e}")
            elif not extend_existing_db:
                # Neither override is set, so find a unique auto-incremented filename
                base_name, extension = os.path.splitext(db_path)
                counter = 1

                while os.path.exists(db_path):
                    db_path = f"{base_name}_{counter}{extension}"
                    counter += 1

                db_exists = False  # The newly selected file path does not exist yet
                print(
                    f"INFO: File conflicted. Using auto-incremented filename: '{db_path}'"
                )

        self.db_path = db_path

        # Initialize the database engine
        self.engine = create_engine(f"sqlite:///{self.db_path}")

        # Verify schema compatibility if extending
        if db_exists and extend_existing_db:
            self._verify_compatibility()

        # Generate tables (will only create them if they do not exist)
        Base.metadata.create_all(self.engine)

        Session = sessionmaker(bind=self.engine)
        self.session = Session()

        # Populate default result categories if provided
        for cat in result_categories:
            self.add_category(cat)

        # Populate metadata table if provided
        if metadata:
            self.add_metadata(metadata)

    def _verify_compatibility(self) -> None:
        """Inspect the existing database and verify schema compatibility.

        Ensures the existing table schema exactly matches the provided
        ``glitch_model``. Called automatically when ``extend_existing_db``
        is ``True``.

        Raises:
            ValueError: If the existing table has columns absent from the
                model, or if the model defines columns absent from the table.
        """
        inspector = inspect(self.engine)
        table_name = self.glitch_model.__tablename__

        if not inspector.has_table(table_name):
            # If the table doesn't exist yet, there is nothing to conflict with
            return

        # Map out the columns
        existing_columns = {col["name"] for col in inspector.get_columns(table_name)}
        model_columns = {col.name for col in self.glitch_model.__table__.columns}

        # Check if the DB has columns the Python model is missing
        missing_in_model = existing_columns - model_columns
        if missing_in_model:
            raise ValueError(
                f"Compatibility Error: Existing database table '{table_name}' has columns "
                f"missing from your model: {missing_in_model}."
            )

        # Check if the Python model has columns the DB is missing
        missing_in_db = model_columns - existing_columns
        if missing_in_db:
            raise ValueError(
                f"Compatibility Error: Your model has new columns missing "
                f"from the existing database table '{table_name}': {missing_in_db}."
            )
            # TODO: write migration function (new params either have to be nullable -> set all existing rows to NULL for the new collumns, or user has to provide default values for new columns)
        print("INFO: Database schema verification passed successfully.")

    def add_metadata(self, params: dict[str, Any]) -> None:
        """Add or merge static parameters into the campaign metadata table.

        Existing keys are updated in-place; new keys are appended.

        Args:
            params: A dictionary of key-value pairs to persist as campaign
                metadata.
        """
        if not params:
            return

        for k, v in params.items():
            config_record = (
                self.session.query(CampaignMetadata)
                .filter(CampaignMetadata.key == k)
                .first()
            )
            if config_record:
                config_record.value = v
            else:
                new_record = CampaignMetadata(key=k, value=v)
                self.session.add(new_record)

        self.session.commit()
        print("INFO: Experiment configuration metadata updated.")

    def add_category(
        self,
        category_or_name: ResultCategory | str,
        description: str | None = None,
        color: str = "#FFFFFF",
    ) -> None:
        """Add a result category to the database and to :attr:`result_categories`.

        Accepts either a pre-built :class:`ResultCategory` object or
        individual string arguments:

        .. code-block:: python

            # Object form
            logger.add_category(ResultCategory(name="ok", description="..."))

            # Keyword form
            logger.add_category("ok", "Normal execution", "#00FF00")

        If the category already exists in the database it is silently skipped
        and :attr:`result_categories` is **not** updated.

        Args:
            category_or_name: A :class:`ResultCategory` instance, or a
                category name string when using the keyword form.
            description: Human-readable description; required when
                ``category_or_name`` is a string. Defaults to ``None``.
            color: Hex colour string used for UI display. Defaults to
                ``"#FFFFFF"``.

        Raises:
            ValueError: If ``category_or_name`` is a string and
                ``description`` is not provided.
            TypeError: If ``category_or_name`` is neither a
                :class:`ResultCategory` nor a string.
        """
        # Determine how the method was called based on the first argument
        if isinstance(category_or_name, ResultCategory):
            # The user passed a pre-built ResultCategory object
            new_cat = category_or_name

        elif isinstance(category_or_name, str):
            # The user passed individual string arguments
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

        # Check if the category already exists to prevent duplicate key errors
        existing = (
            self.session.query(ResultCategory).filter_by(name=new_cat.name).first()
        )

        if not existing:
            self.session.add(new_cat)
            self.session.commit()
            self.result_categories.append(new_cat)
            print(f"INFO: Added new category '{new_cat.name}'.")
        else:
            print(f"INFO: Category '{new_cat.name}' already exists. Skipping.")

    def add_data(self, data_row: DefaultGlitchData) -> None:
        """Add a new glitch data entry to the database.

        Args:
            data_row: A populated instance of the configured
                ``glitch_model`` to persist.
        """
        import time
        from sqlalchemy.exc import OperationalError

        for attempt in range(5):
            try:
                self.session.add(data_row)
                self.session.commit()
                return
            except OperationalError as e:
                self.session.rollback()
                if "database is locked" in str(e).lower() and attempt < 4:
                    time.sleep(1)
                    continue
                print(f"ERROR: Failed to write to database (attempt {attempt+1}): {e}")
                return
            except Exception as e:
                self.session.rollback()
                print(f"ERROR: Unexpected database error: {e}")
                return

    def close(self) -> None:
        """Close the SQLAlchemy session and release database resources."""
        self.session.close()
