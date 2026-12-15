"""Engine, sessions and error translation.

Database errors can quote SQL, parameters and connection details, so they are
never logged or returned; only the exception type is logged.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger("app.db")

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class DatabaseUnavailableError(Exception):
    """The database is not configured, unreachable or failed. No details."""


def create_session_factory(url: str) -> sessionmaker[Session]:
    """Create the engine lazily: nothing connects until the first use."""
    engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=0)
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def transaction(factory: sessionmaker[Session] | None) -> Iterator[Session]:
    """One transaction: commit on success, roll back on any error."""
    if factory is None:
        raise DatabaseUnavailableError("The database is not configured.")
    try:
        with factory.begin() as session:
            yield session
    except SQLAlchemyError as error:
        logger.warning("Database operation failed: %s", type(error).__name__)
        raise DatabaseUnavailableError("The database operation failed.") from None


def alembic_config(url: str | None = None) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    if url is not None:
        # Not set_main_option: ConfigParser would interpret '%' in passwords.
        config.attributes["url"] = url
    return config


def check_schema_is_current(engine: Engine) -> None:
    """Raise ``DatabaseUnavailableError`` unless the schema is at the head revision."""
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
    except SQLAlchemyError as error:
        logger.error("Cannot reach the database: %s", type(error).__name__)
        raise DatabaseUnavailableError("Cannot reach the database.") from None
    if current != head:
        logger.error("Database schema is not current; run: alembic upgrade head")
        raise DatabaseUnavailableError("The database schema is not up to date.")
