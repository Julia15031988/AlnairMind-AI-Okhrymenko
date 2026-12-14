"""Tests for the document upload endpoint.

These tests cover validation of the *declared* MIME type only. The payloads are
deliberately not real documents: the API does not inspect file content yet, so
nothing here verifies document integrity or authenticity.
"""

import pytest
from fastapi.testclient import TestClient

UPLOAD_URL = "/documents/upload"
PDF_MIME_TYPE = "application/pdf"
DOCX_MIME_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
PLACEHOLDER_CONTENT = b"placeholder bytes, not a real document"


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("report.pdf", PDF_MIME_TYPE),
        ("report.docx", DOCX_MIME_TYPE),
    ],
    ids=["pdf", "docx"],
)
def test_upload_with_allowed_mime_type_returns_metadata(
    client: TestClient, filename: str, content_type: str
) -> None:
    response = client.post(
        UPLOAD_URL,
        files={"file": (filename, PLACEHOLDER_CONTENT, content_type)},
    )

    assert response.status_code == 200
    assert response.json() == {"filename": filename, "content_type": content_type}


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "image/png", "application/msword", "application/octet-stream"],
)
def test_upload_with_unsupported_mime_type_returns_415(
    client: TestClient, content_type: str
) -> None:
    response = client.post(
        UPLOAD_URL,
        files={"file": ("report.pdf", PLACEHOLDER_CONTENT, content_type)},
    )

    assert response.status_code == 415
    assert response.json() == {
        "detail": "Only PDF and DOCX files are allowed.",
        "code": "unsupported_media_type",
    }


def test_upload_without_file_returns_422(client: TestClient) -> None:
    response = client.post(UPLOAD_URL)

    assert response.status_code == 422


def test_upload_does_not_inspect_file_content(client: TestClient) -> None:
    """Document a known limitation; replace when content validation is added."""
    response = client.post(
        UPLOAD_URL,
        files={"file": ("fake.pdf", b"this is plain text", PDF_MIME_TYPE)},
    )

    assert response.status_code == 200
