"""Shared pytest fixtures."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Provide an in-process API client; no network or server is required."""
    with TestClient(app) as test_client:
        yield test_client
