"""Integration tests for DOCX validation in the upload pipeline."""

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
from app.validation.docx import DocxLimits
from tests.factories import make_docx, make_ole, make_pdf
from tests.helpers import (
    UPLOAD_URL,
    assert_accepted,
    body_message,
    call_upload,
    raw_body,
    raw_part,
)


def upload(
    client: TestClient, content: bytes, filename: str = "a.docx"
) -> tuple[int, dict[str, Any]]:
    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, DOCX_MIME_TYPE)}
    )
    return response.status_code, response.json()


def test_valid_docx_keeps_the_success_response(client: TestClient) -> None:
    content = make_docx()
    result = upload(client, content)

    assert result[0] == 200
    assert_accepted(result[1], "a.docx", DOCX_MIME_TYPE, content)


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"plain text with a DOCX name and type", "invalid_document"),
        (make_docx()[:100], "invalid_document"),
        (make_ole("WordDocument"), "invalid_document"),
        (make_ole("EncryptionInfo", "EncryptedPackage"), "encrypted_document"),
        (make_docx({"word/vbaProject.bin": b"x"}), "unsafe_archive"),
        (make_docx({"../x": b"x"}), "unsafe_archive"),
        (make_docx({"word/a.bin": bytes(2 * 1024 * 1024)}), "archive_limit_exceeded"),
    ],
    ids=["fake", "truncated", "doc", "encrypted", "macro", "traversal", "bomb"],
)
def test_rejected_docx_has_the_error_contract(
    client: TestClient, content: bytes, code: str
) -> None:
    status, body = upload(client, content)

    assert status == 422
    assert set(body) == {"detail", "code"}
    assert body["code"] == code
    for internal in ("Traceback", "zipfile", "expat", "\\", "/tmp"):
        assert internal not in body["detail"]


@pytest.mark.parametrize(
    "setting",
    [
        "max_docx_entries",
        "max_docx_uncompressed_bytes",
        "max_docx_compression_ratio",
        "max_docx_xml_part_bytes",
    ],
)
def test_each_setting_reaches_the_validator(
    monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    received: list[DocxLimits] = []

    def record(stream: BinaryIO, *, limits: DocxLimits) -> None:
        received.append(limits)

    monkeypatch.setattr(documents_router, "validate_docx", record)

    with TestClient(create_app(Settings(**{setting: 7}))) as client:
        upload(client, make_docx())

    assert getattr(received[0], setting.replace("max_docx_", "max_")) == 7


def test_docx_larger_than_the_spool_threshold_is_validated(client: TestClient) -> None:
    # Above 1 MiB the upload is validated from a file on disk.
    data = make_docx({"word/media/a.bin": bytes(range(256)) * 8192}, compression=0)

    assert upload(client, data)[0] == 200


def test_pdf_is_not_passed_to_the_docx_validator(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("the DOCX validator must not see PDF files")

    monkeypatch.setattr(documents_router, "validate_docx", fail)
    response = client.post(
        UPLOAD_URL, files={"file": ("a.pdf", make_pdf(), PDF_MIME_TYPE)}
    )

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("content", "status"), [(b"", 422), (b"x" * 1001, 413)], ids=["empty", "large"]
)
def test_earlier_checks_run_before_the_docx_validator(
    small_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    status: int,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("parsed before the cheaper checks")

    monkeypatch.setattr(documents_router, "validate_docx", fail)

    assert upload(small_client, content)[0] == status


def test_pdf_and_docx_share_one_concurrency_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = create_app(Settings())
    release = threading.Event()
    lock = threading.Lock()
    running: list[int] = []
    peak: list[int] = [0]

    def slow(*args: object, **kwargs: object) -> None:
        with lock:
            running.append(1)
            peak[0] = max(peak[0], len(running))
        release.wait(timeout=5)
        with lock:
            running.pop()

    monkeypatch.setattr(documents_router, "validate_pdf", slow)
    monkeypatch.setattr(documents_router, "validate_docx", slow)

    async def run() -> list[int]:
        import httpx2

        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            files = [
                ("a.pdf", make_pdf(), PDF_MIME_TYPE),
                ("a.docx", make_docx(), DOCX_MIME_TYPE),
            ] * PARSER_CONCURRENCY
            tasks = [
                asyncio.create_task(client.post(UPLOAD_URL, files={"file": file}))
                for file in files
            ]
            await asyncio.sleep(0.3)
            release.set()
            return [(await task).status_code for task in tasks]

    statuses = asyncio.run(run())

    assert statuses == [200] * (2 * PARSER_CONCURRENCY)
    assert peak[0] == PARSER_CONCURRENCY


def test_cancellation_during_active_validation_waits_before_closing(
    small_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: list[bool] = []
    started = threading.Event()
    release = threading.Event()

    def slow(stream: BinaryIO, **kwargs: object) -> None:
        started.set()
        release.wait(timeout=5)
        observed.append(stream.closed)

    monkeypatch.setattr(documents_router, "validate_docx", slow)
    threading.Timer(0.3, release.set).start()

    call_upload(
        small_app,
        [
            body_message(
                raw_body(
                    raw_part('name="file"; filename="a.docx"', DOCX_MIME_TYPE, b"x")
                ),
                more=False,
            )
        ],
        cancel_when=started,
    )

    assert observed == [False]
