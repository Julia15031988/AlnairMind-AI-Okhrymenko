"""Tests for the document upload endpoint.

These tests cover the basic request and response contract. PDF structure is tested
in test_upload_pdf.py. DOCX content is not inspected yet, so DOCX payloads here
are deliberately not real documents.
"""

import pytest
from fastapi.testclient import TestClient

from tests.factories import make_pdf

UPLOAD_URL = "/documents/upload"
PDF_MIME_TYPE = "application/pdf"
DOCX_MIME_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
PLACEHOLDER_CONTENT = b"placeholder bytes, not a real document"


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("report.pdf", PDF_MIME_TYPE, make_pdf()),
        ("report.docx", DOCX_MIME_TYPE, PLACEHOLDER_CONTENT),
    ],
    ids=["pdf", "docx"],
)
def test_upload_with_allowed_mime_type_returns_metadata(
    client: TestClient, filename: str, content_type: str, content: bytes
) -> None:
    response = client.post(
        UPLOAD_URL,
        files={"file": (filename, content, content_type)},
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


def test_upload_does_not_inspect_docx_content(client: TestClient) -> None:
    """Document a known limitation; replace when DOCX validation is added."""
    response = client.post(
        UPLOAD_URL,
        files={"file": ("fake.docx", b"this is plain text", DOCX_MIME_TYPE)},
    )

    assert response.status_code == 200
