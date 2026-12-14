"""Tests for the application-level endpoints."""

from fastapi.testclient import TestClient


def test_root_returns_application_information(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"name": "AlnairMind AI", "status": "running"}


def test_health_check_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
