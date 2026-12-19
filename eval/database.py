"""A throw-away PostgreSQL database for one evaluation run.

The server URL must allow creating databases. The run never touches an existing
database: it creates ``alnair_eval_<random>``, migrates it and drops it at the end.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.db.session import alembic_config


@contextmanager
def temporary_database(server_url: str, *, keep: bool = False) -> Iterator[str]:
    name = f"alnair_eval_{uuid.uuid4().hex[:12]}"
    server = make_url(server_url)
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        command.upgrade(alembic_config(url), "head")
        yield url
    finally:
        if not keep:
            with admin.connect() as connection:
                connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
