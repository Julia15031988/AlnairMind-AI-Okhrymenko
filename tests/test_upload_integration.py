"""Behaviour of the whole upload pipeline across both document formats."""

import asyncio
import threading

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import PARSER_CONCURRENCY, create_app
from app.routers import documents as documents_router
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_pdf
from tests.helpers import UPLOAD_URL


def upload(
    client: TestClient, filename: str, content: bytes, content_type: str
) -> tuple[int, str | None]:
    response = client.post(
        UPLOAD_URL, files={"file": (filename, content, content_type)}
    )
    return response.status_code, response.json().get("code")


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("a.pdf", PDF_MIME_TYPE, make_docx()),
        ("a.docx", DOCX_MIME_TYPE, make_pdf()),
    ],
    ids=["docx-as-pdf", "pdf-as-docx"],
)
def test_content_of_the_other_format_is_rejected(
    client: TestClient, filename: str, content_type: str, content: bytes
) -> None:
    result = upload(client, filename, content, content_type)

    assert result == (422, "invalid_document")


# Each case breaks the named rule and every rule checked after it.
@pytest.mark.parametrize(
    ("filename", "content_type", "content", "expected"),
    [
        ("../a.txt", "text/plain", b"x" * 1001, (422, "invalid_filename")),
        ("a.txt", "text/plain", b"x" * 1001, (415, "unsupported_media_type")),
        ("a.pdf", DOCX_MIME_TYPE, b"x" * 1001, (415, "type_mismatch")),
        ("a.pdf", PDF_MIME_TYPE, b"x" * 1001, (413, "payload_too_large")),
        ("a.pdf", PDF_MIME_TYPE, b"", (422, "empty_file")),
        ("a.docx", DOCX_MIME_TYPE, b"x", (422, "invalid_document")),
    ],
)
def test_first_failing_rule_determines_the_response(
    small_client: TestClient,
    filename: str,
    content_type: str,
    content: bytes,
    expected: tuple[int, str],
) -> None:
    assert upload(small_client, filename, content, content_type) == expected


def test_repeated_mixed_uploads_release_the_parser() -> None:
    application = create_app(Settings())
    cases = [
        ("a.pdf", PDF_MIME_TYPE, make_pdf(), 200),
        ("a.docx", DOCX_MIME_TYPE, make_docx(), 200),
        ("a.pdf", PDF_MIME_TYPE, b"junk", 422),
        ("a.docx", DOCX_MIME_TYPE, make_docx()[:100], 422),
        ("a.docx", DOCX_MIME_TYPE, make_docx({"../x": b""}), 422),
    ]
    threads_before = threading.active_count()

    with TestClient(application) as client:
        for _ in range(20):
            for filename, content_type, content, status in cases:
                assert upload(client, filename, content, content_type)[0] == status
            assert application.state.parser_limiter.borrowed_tokens == 0

    assert threading.active_count() <= threads_before + PARSER_CONCURRENCY


def test_parser_slot_is_released_after_an_unexpected_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = create_app(Settings())

    def fail(*args: object, **kwargs: object) -> None:
        raise MemoryError

    monkeypatch.setattr(documents_router, "validate_docx", fail)

    with TestClient(application, raise_server_exceptions=False) as client:
        for _ in range(PARSER_CONCURRENCY + 1):
            response = client.post(
                UPLOAD_URL, files={"file": ("a.docx", b"x", DOCX_MIME_TYPE)}
            )
            assert response.status_code == 500
            assert "MemoryError" not in response.text

    assert application.state.parser_limiter.borrowed_tokens == 0


def test_cancelling_a_queued_upload_skips_its_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = create_app(Settings())
    limiter = application.state.parser_limiter
    release = threading.Event()
    started: list[str] = []

    def slow_pdf(*args: object, **kwargs: object) -> None:
        started.append("pdf")
        release.wait(timeout=5)

    def slow_docx(*args: object, **kwargs: object) -> None:
        started.append("docx")
        release.wait(timeout=5)

    monkeypatch.setattr(documents_router, "validate_pdf", slow_pdf)
    monkeypatch.setattr(documents_router, "validate_docx", slow_docx)

    async def wait_until(condition: str, value: int) -> None:
        async with asyncio.timeout(5):
            while getattr(limiter.statistics(), condition) != value:
                await asyncio.sleep(0.01)

    async def run() -> list[int]:
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:

            def start(name: str, content_type: str) -> asyncio.Task[httpx2.Response]:
                files = {"file": (name, b"x", content_type)}
                return asyncio.create_task(client.post(UPLOAD_URL, files=files))

            active = [start("a.pdf", PDF_MIME_TYPE), start("a.docx", DOCX_MIME_TYPE)]
            await wait_until("borrowed_tokens", PARSER_CONCURRENCY)
            queued = start("b.docx", DOCX_MIME_TYPE)
            await wait_until("tasks_waiting", 1)

            queued.cancel()
            await asyncio.wait({queued}, timeout=5)
            assert queued.cancelled()
            release.set()
            return [(await task).status_code for task in active]

    assert asyncio.run(run()) == [200, 200]
    assert sorted(started) == ["docx", "pdf"]
    assert limiter.borrowed_tokens == 0
