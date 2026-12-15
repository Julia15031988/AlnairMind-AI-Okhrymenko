"""Alembic environment. Run: python -m alembic upgrade head"""

import os

from alembic import context
from sqlalchemy import create_engine

from app.db.models import Base

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    url = config.attributes.get("url") or os.environ.get("ALNAIR_DATABASE_URL")
    if not url:
        raise SystemExit("Set ALNAIR_DATABASE_URL to run migrations.")
    return str(url)


def run_migrations_online() -> None:
    engine = create_engine(_url())
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run_migrations_online()
