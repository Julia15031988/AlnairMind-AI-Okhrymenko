"""Shared pytest fixtures."""

import os
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db.session import alembic_config
from app.main import create_app
from app.routers.documents import get_settings

# Read at import: the autouse fixture below clears ALNAIR_ variables per test.
TEST_DATABASE_URL = os.environ.get("ALNAIR_TEST_DATABASE_URL")
SMALL_DOCUMENT_LIMIT = 1000
SMALL_OVERHEAD = 500


@pytest.fixture(autouse=True)
def isolated_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep the developer's ALNAIR_ variables from influencing tests.

    Every test also gets its own storage root, so no test can write to the real
    application storage, whatever settings it builds.
    """
    for name in list(os.environ):
        if name.upper().startswith("ALNAIR_"):
            monkeypatch.delenv(name)
    root = tmp_path_factory.mktemp("storage") / "documents"
    monkeypatch.setenv("ALNAIR_STORAGE_ROOT", str(root))


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Provide an in-process API client; no network or server is required."""
    # Built per test: the module-level ``app`` read its settings at import time,
    # before the isolated storage root was set.
    with TestClient(create_app(Settings())) as test_client:
        yield test_client


@pytest.fixture
def small_settings() -> Settings:
    return Settings(
        max_document_size_bytes=SMALL_DOCUMENT_LIMIT,
        multipart_overhead_bytes=SMALL_OVERHEAD,
    )


@pytest.fixture
def parsed_requests() -> list[None]:
    """Collects one entry each time an upload body has been parsed."""
    return []


@pytest.fixture
def small_app(small_settings: Settings, parsed_requests: list[None]) -> FastAPI:
    """An application with small limits that records parsed upload requests.

    FastAPI resolves the endpoint's dependencies only after the whole request
    body has been parsed, and the endpoint runs after that. An empty
    ``parsed_requests`` therefore proves that the endpoint was not invoked. A
    non-empty one does not prove that it was: dependencies are also resolved for
    requests that then fail with 422.
    """
    application = create_app(small_settings)

    def recording_settings() -> Settings:
        parsed_requests.append(None)
        return small_settings

    application.dependency_overrides[get_settings] = recording_settings
    return application


@pytest.fixture
def small_client(small_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(small_app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A fresh, migrated PostgreSQL database for the whole test session.

    ``ALNAIR_TEST_DATABASE_URL`` must point at a server where the user may create
    databases. There is no SQLite fallback: without the variable the database
    tests are skipped locally and fail in CI (where ``CI`` is set).
    """
    if not TEST_DATABASE_URL:
        if os.environ.get("CI"):
            pytest.fail("ALNAIR_TEST_DATABASE_URL is required in CI")
        pytest.skip("ALNAIR_TEST_DATABASE_URL is not set (PostgreSQL tests)")
    name = f"alnair_test_{uuid.uuid4().hex[:12]}"
    server = make_url(TEST_DATABASE_URL)
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        command.upgrade(alembic_config(url), "head")
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def clean_database(database_url: str) -> str:
    """The test database with all rows removed."""
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE documents CASCADE"))
    engine.dispose()
    return database_url
