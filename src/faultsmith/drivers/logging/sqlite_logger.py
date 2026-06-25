# ---------------------------------------------------------------------------- #
#                                 SQLite Logger                                #
# ---------------------------------------------------------------------------- #
import os
from datetime import datetime, timezone
from typing import Any, Optional, cast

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

    # Single row table to hold flexible JSON data
    id = Column(Integer, primary_key=True, autoincrement=True)
    parameters = Column(JSON, nullable=False)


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
    def __init__(
        self,
        glitch_model: type[DefaultGlitchData],
        result_categories: Optional[list[ResultCategory]] = None,
        metadata: Optional[dict[str, Any]] = None,
        db_path: str = "fi_results.db",
        extend_existing_db=False,
        overwrite_existing_db=False,
    ):
        if result_categories is None:
            result_categories = []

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

    def _verify_compatibility(self):
        """Inspects the existing database and ensures its schema exactly matches the
        provided glitch_model.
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
        """Adds or merges additional static parameters into the experiment configuration table.
        Existing keys will be updated, new keys will be appended.
        """
        if not params:
            return

        config_record = self.session.query(CampaignMetadata).first()

        if not config_record:
            # Create fresh record if none exists
            config_record = CampaignMetadata(parameters=params)
            self.session.add(config_record)
            print("INFO: Initial experiment configuration saved.")
        else:
            # Cast the attribute explicitly to a dict so Pylance knows it's a standard dictionary

            # This fixes lines 145 and 146 by stopping Pylance from inferring 'bytes'
            current_params = dict(cast(dict[str, Any], config_record.parameters))
            current_params.update(params)

            # Re-assign to trigger dirty-tracking mechanism on JSON type
            # We use cast() here to satisfy the expected Column assignment type check
            config_record.parameters = cast(Any, current_params)
            print("INFO: Experiment configuration updated with new keys.")

    def add_category(
        self,
        category_or_name: ResultCategory | str,
        description: Optional[str] = None,
        color: str = "#FFFFFF",
    ) -> None:
        """Adds a result category to the database.

        Can be called in two ways:
        1. Passing an object: logger.add_category(ResultCategory(name="ok", ...))
        2. Passing params:    logger.add_category("ok", "Normal execution", "#00FF00")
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
            print(f"INFO: Added new category '{new_cat.name}'.")
        else:
            print(f"INFO: Category '{new_cat.name}' already exists. Skipping.")

    def add_data(self, data_row: DefaultGlitchData) -> None:
        """Adds a new glitch data entry to the database."""
        self.session.add(data_row)
        self.session.commit()

    def close(self):
        self.session.close()
