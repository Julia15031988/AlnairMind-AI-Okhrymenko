"""Integration tests for PDF validation in the upload pipeline."""

import asyncio
import threading
from typing import Any, BinaryIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import PARSER_CONCURRENCY, create_app
from app.routers import documents as documents_router
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_encrypted_pdf, make_pdf
from tests.helpers import (
    UPLOAD_URL,
    assert_accepted,
    body_message,
    call_upload,
    multipart_file,
)


def upload(
    client: TestClient,
    content: bytes,
    filename: str = "a.pdf",
    content_type: str = PDF_MIME_TYPE,
) -> tuple[int, dict[str, Any]]:
    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, content_type)}
    )
    return response.status_code, response.json()


@pytest.mark.parametrize("pages", [1, 5])
def test_valid_pdf_keeps_the_success_response(client: TestClient, pages: int) -> None:
    content = make_pdf(pages)
    result = upload(client, content)

    assert result[0] == 200
    assert_accepted(result[1], "a.pdf", PDF_MIME_TYPE, content)


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"plain text with a PDF name and type", "invalid_document"),
        (b"%PDF-1.7\n", "invalid_document"),
        (make_pdf()[:100], "invalid_document"),
        (make_pdf(0), "invalid_document"),
        (make_encrypted_pdf("secret"), "encrypted_document"),
        (make_encrypted_pdf(""), "encrypted_document"),
        (make_pdf(3), "pdf_page_limit_exceeded"),
    ],
    ids=["fake", "magic", "truncated", "no-pages", "password", "empty-pw", "pages"],
)
def test_rejected_pdf_has_the_error_contract(content: bytes, code: str) -> None:
    with TestClient(create_app(Settings(max_pdf_pages=2))) as client:
        status, body = upload(client, content)

    assert status == 422
    assert set(body) == {"detail", "code"}
    assert body["code"] == code
    assert "Traceback" not in body["detail"] and "pypdf" not in body["detail"]


@pytest.mark.parametrize(("pages", "status"), [(2, 200), (3, 422)])
def test_configured_page_limit_boundary(pages: int, status: int) -> None:
    with TestClient(create_app(Settings(max_pdf_pages=2))) as client:
        assert upload(client, make_pdf(pages))[0] == status


def test_docx_is_not_passed_to_the_pdf_validator(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("the PDF validator must not see DOCX files")

    monkeypatch.setattr(documents_router, "validate_pdf", fail)

    assert upload(client, make_docx(), "a.docx", DOCX_MIME_TYPE)[0] == 200


@pytest.mark.parametrize(
    ("filename", "content_type", "content", "code"),
    [
        ("a.txt", PDF_MIME_TYPE, b"junk", "unsupported_media_type"),
        ("a.pdf", DOCX_MIME_TYPE, b"junk", "type_mismatch"),
        ("a.pdf", PDF_MIME_TYPE, b"", "empty_file"),
        ("a.pdf", PDF_MIME_TYPE, b"x" * 1001, "payload_too_large"),
    ],
)
def test_earlier_checks_run_before_the_parser(
    small_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    content_type: str,
    content: bytes,
    code: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("parsed before the cheaper checks")

    monkeypatch.setattr(documents_router, "validate_pdf", fail)

    assert upload(small_client, content, filename, content_type)[1]["code"] == code


def test_parsing_runs_in_a_bounded_number_of_worker_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = create_app(Settings())
    release = threading.Event()
    lock = threading.Lock()
    running: list[int] = []
    peak: list[int] = [0]
    threads: set[int] = set()

    def slow_validation(stream: BinaryIO, *, max_pages: int) -> None:
        with lock:
            running.append(1)
            threads.add(threading.get_ident())
            peak[0] = max(peak[0], len(running))
        release.wait(timeout=5)
        with lock:
            running.pop()

    monkeypatch.setattr(documents_router, "validate_pdf", slow_validation)
    body = multipart_file(make_pdf())

    async def run() -> tuple[int, list[int]]:
        import httpx2

        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            headers = {"Content-Type": "multipart/form-data; boundary=test-boundary"}
            uploads = [
                asyncio.create_task(
                    client.post(UPLOAD_URL, content=body, headers=headers)
                )
                for _ in range(PARSER_CONCURRENCY + 3)
            ]
            await asyncio.sleep(0.3)
            # The event loop stays responsive while the parsers are blocked.
            health = (await client.get("/health")).status_code
            release.set()
            return health, [(await task).status_code for task in uploads]

    health, statuses = asyncio.run(run())

    assert health == 200
    assert statuses == [200] * (PARSER_CONCURRENCY + 3)
    assert peak[0] == PARSER_CONCURRENCY
    assert threading.get_ident() not in threads


def test_cancellation_waits_for_the_parser_before_the_file_is_closed(
    small_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: list[bool] = []
    started = threading.Event()
    release = threading.Event()

    def slow_validation(stream: BinaryIO, *, max_pages: int) -> None:
        started.set()
        release.wait(timeout=5)
        observed.append(stream.closed)

    monkeypatch.setattr(documents_router, "validate_pdf", slow_validation)
    threading.Timer(0.3, release.set).start()

    call_upload(
        small_app,
        [body_message(multipart_file(make_pdf()), more=False)],
        cancel_when_idle=False,
        cancel_when=started,
    )

    assert observed == [False]
