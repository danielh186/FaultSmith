.. _experiment-logging:

==================
Experiment Logging
==================

:mod:`faultsmith.drivers.logging` persists fault-injection campaign metadata,
outcome categories, and per-attempt records in a SQLite database via
SQLAlchemy 2.0.

Defining a Glitch Model
=======================

Subclass :class:`~faultsmith.drivers.logging.DefaultGlitchData` to declare the
columns recorded for each fault-injection attempt. The base class already
provides ``id`` (auto-incrementing primary key), ``timestamp`` (UTC), and
``result`` (foreign key referencing ``result_categories.name``).

Timestamps are stored in UTC. SQLite stores no time zone, so loaded values
are naive: compare them with naive UTC times, and pass UTC if you set
``timestamp`` yourself. A model looks like this:

.. testsetup::

    from faultsmith.drivers.logging import DefaultGlitchData

    for _cls in DefaultGlitchData.__mro__:
        _ann = _cls.__dict__.get("__annotations__")
        if isinstance(_ann, dict):
            _ann.pop("__table_args__", None)
            _ann.pop("__mapper_args__", None)

.. testcode::

    from sqlalchemy import Float, Integer
    from sqlalchemy.orm import Mapped, mapped_column

    from faultsmith.drivers.logging import (
        DefaultGlitchData,
        ExistingDBPolicy,
        ResultCategory,
        SQLiteLogger,
    )


    class CampaignGlitch(DefaultGlitchData):
        voltage: Mapped[int] = mapped_column(Integer, nullable=False)
        delay_ns: Mapped[float] = mapped_column(Float, nullable=False)

The table is named ``glitch_data``; set ``__tablename__`` to change it. Each
model has its own table definitions, so several models can use the same name
in different databases. The only foreign key a model can declare to another
table is one to ``result_categories``.

Logging a Campaign
==================

Use :class:`~faultsmith.drivers.logging.SQLiteLogger` as a context manager so
the SQLAlchemy session and connection pool are closed cleanly on exit. Pass
``db_path=":memory:"`` for ephemeral tests or a file path for persistent
campaigns:

.. testcode::

    with SQLiteLogger(
        CampaignGlitch,
        result_categories=[
            ResultCategory(name="normal", description="Normal execution", color="#00FF00"),
            ResultCategory(name="glitch", description="Successful fault", color="#FF0000"),
        ],
        metadata={"target": "esp32c3", "probe": "1mm"},
        db_path=":memory:",
    ) as exp:
        exp.add_category("reset", "Target reset", "#FFA500")
        exp.add_data(CampaignGlitch(result="normal", voltage=200, delay_ns=10.0))
        exp.add_data_many(
            [
                CampaignGlitch(result="glitch", voltage=250, delay_ns=12.5),
                CampaignGlitch(result="reset", voltage=300, delay_ns=15.0),
            ]
        )
        print(len(exp.get_data()), len(exp.get_data(result="glitch")))

.. testoutput::

    3 1

Foreign keys are enforced on every connection (``PRAGMA foreign_keys=ON``), so
inserting a non-``None`` ``result`` that has not been registered raises
:class:`sqlalchemy.exc.IntegrityError`.

Handling Existing Databases
===========================

When ``db_path`` already exists on disk, ``existing_db`` controls what happens
via :class:`~faultsmith.drivers.logging.ExistingDBPolicy`:

* :attr:`~faultsmith.drivers.logging.ExistingDBPolicy.AUTO_INCREMENT`
  *(default)*: picks the next free ``<stem>_<n><suffix>`` filename so earlier
  campaigns are never overwritten accidentally.
* :attr:`~faultsmith.drivers.logging.ExistingDBPolicy.EXTEND`: opens the
  existing database, verifies that the table schema matches ``glitch_model``,
  and reloads existing result categories.
* :attr:`~faultsmith.drivers.logging.ExistingDBPolicy.OVERWRITE`: deletes the
  existing database (and any ``-wal`` / ``-shm`` sidecars) and starts fresh.
* :attr:`~faultsmith.drivers.logging.ExistingDBPolicy.FAIL`: raises
  :class:`FileExistsError`.

Schema Compatibility
====================

Under :attr:`~faultsmith.drivers.logging.ExistingDBPolicy.EXTEND`, the existing
glitch table must match ``glitch_model``: the same column names, types,
nullability and foreign keys. Otherwise
:class:`~faultsmith.drivers.logging.SchemaCompatibilityError` is raised and no
results are written.

There is no schema migration. After changing your model, log to a new database
file, for example with
:attr:`~faultsmith.drivers.logging.ExistingDBPolicy.AUTO_INCREMENT`.

Concurrency and Durability
==========================

File-backed databases enable ``PRAGMA journal_mode=WAL`` and
``PRAGMA busy_timeout`` so external notebooks or visualization scripts can read
results concurrently while a campaign writes. Transient SQLite lock errors are
retried up to ``max_retries`` times before propagating the exception to the
caller.
