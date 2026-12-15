"""Shared pytest fixtures."""

import os
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routers.documents import get_settings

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
