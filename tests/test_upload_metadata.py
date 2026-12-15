"""Document metadata in the upload response."""

import hashlib
import threading
from typing import BinaryIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services import documents as service
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_pdf
from tests.helpers import (
    UPLOAD_URL,
    assert_accepted,
    body_message,
    call_upload,
    multipart_file,
)


def post(client: TestClient, filename: str, content: bytes, content_type: str) -> dict:
    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, content_type)}
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("Звіт за рік.pdf", PDF_MIME_TYPE, make_pdf(2)),
        ("Договір.docx", DOCX_MIME_TYPE, make_docx()),
        # Above 1 MiB the upload is hashed from a file on disk.
        (
            "big.docx",
            DOCX_MIME_TYPE,
            make_docx({"word/media/a.bin": bytes(range(256)) * 8192}, compression=0),
        ),
    ],
    ids=["pdf", "docx", "on-disk"],
)
def test_response_describes_the_uploaded_bytes(
    client: TestClient, filename: str, content_type: str, content: bytes
) -> None:
    body = post(client, filename, content, content_type)

    assert_accepted(body, filename, content_type, content)


def test_duplicate_uploads_share_a_hash_but_not_an_identity(
    client: TestClient,
) -> None:
    content = make_pdf()
    results = [
        post(client, name, content, PDF_MIME_TYPE)
        for name in ("a.pdf", "a.pdf", "b.pdf")
    ]

    assert len({result["document_id"] for result in results}) == 3
    assert {result["sha256"] for result in results} == {
        hashlib.sha256(content).hexdigest()
    }


def test_openapi_describes_the_metadata(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    response = schema["paths"][UPLOAD_URL]["post"]["responses"]["200"]
    reference = response["content"]["application/json"]["schema"]["$ref"]
    model = schema["components"]["schemas"][reference.rsplit("/", 1)[1]]
    properties = model["properties"]

    assert reference.endswith("/DocumentMetadata")
    assert set(model["required"]) == set(properties)
    assert set(properties) == {
        "document_id",
        "filename",
        "content_type",
        "size_bytes",
        "sha256",
        "created_at",
    }
    assert properties["document_id"]["format"] == "uuid4"
    assert properties["created_at"]["format"] == "date-time"
    assert properties["size_bytes"]["type"] == "integer"
    assert properties["sha256"]["pattern"] == "^[0-9a-f]{64}$"


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("a.txt", PDF_MIME_TYPE, make_pdf()),
        ("a.pdf", PDF_MIME_TYPE, b""),
        ("a.pdf", PDF_MIME_TYPE, b"junk"),
        ("a.docx", DOCX_MIME_TYPE, b"junk"),
    ],
    ids=["common", "empty", "pdf", "docx"],
)
def test_rejected_upload_gets_no_identity_or_hash(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    content_type: str,
    content: bytes,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(service.uuid, "uuid4", lambda: calls.append("uuid"))
    monkeypatch.setattr(service, "hash_stream", lambda stream: calls.append("hash"))

    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, content_type)}
    )

    assert response.status_code in {415, 422}
    assert set(response.json()) == {"detail", "code"}
    assert calls == []


@pytest.mark.parametrize("failing", ["hash_stream", "DocumentMetadata"])
def test_failure_after_validation_is_not_a_success(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    application = create_app(Settings())

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("/secret/path")

    monkeypatch.setattr(service, failing, fail)

    with TestClient(application, raise_server_exceptions=False) as client:
        response = client.post(
            UPLOAD_URL, files={"file": ("a.pdf", make_pdf(), PDF_MIME_TYPE)}
        )

    assert response.status_code == 500
    assert "secret" not in response.text and "sha256" not in response.text
    assert application.state.parser_limiter.borrowed_tokens == 0


def test_hashing_runs_in_the_worker_thread_holding_a_parser_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = create_app(Settings())
    observed: list[tuple[int, float]] = []
    original = service.hash_stream

    def observe(stream: BinaryIO) -> tuple[str, int]:
        limiter = application.state.parser_limiter
        observed.append((threading.get_ident(), limiter.borrowed_tokens))
        return original(stream)

    monkeypatch.setattr(service, "hash_stream", observe)

    with TestClient(application) as client:
        event_loop_thread = client.portal.call(threading.get_ident)
        post(client, "a.pdf", make_pdf(), PDF_MIME_TYPE)

    assert observed[0][0] != event_loop_thread
    assert observed[0][1] == 1


def test_cancellation_during_hashing_waits_before_the_file_is_closed(
    small_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: list[bool] = []
    started = threading.Event()
    release = threading.Event()

    def slow(stream: BinaryIO) -> tuple[str, int]:
        started.set()
        release.wait(timeout=5)
        observed.append(stream.closed)
        return "0" * 64, 1

    monkeypatch.setattr(service, "hash_stream", slow)
    threading.Timer(0.3, release.set).start()

    result = call_upload(
        small_app,
        [body_message(multipart_file(make_pdf()), more=False)],
        cancel_when=started,
    )

    assert observed == [False]
    assert result.status is None
