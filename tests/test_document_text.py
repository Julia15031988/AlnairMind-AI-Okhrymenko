"""The text endpoint and the whole ingestion workflow over HTTP."""

import errno
import hashlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid1, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.storage import StorageError
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import (
    make_pdf,
    make_scanned_pdf,
    make_text_docx,
    make_text_pdf,
    para,
    table,
)
from tests.helpers import UPLOAD_URL

UKRAINIAN = "Угода про надання послуг: Київ, Львів, Дніпро."


@pytest.fixture
def application(tmp_path: Path) -> FastAPI:
    return create_app(Settings(storage_root=tmp_path / "store"))


@pytest.fixture
def client(application: FastAPI) -> Iterator[TestClient]:
    with TestClient(application) as test_client:
        yield test_client


def upload(
    client: TestClient, data: bytes, name: str = "a.pdf", mime: str = PDF_MIME_TYPE
) -> str:
    response = client.post(UPLOAD_URL, files={"file": (name, data, mime)})
    assert response.status_code == 200, response.text
    return response.json()["document_id"]


def text_of(client: TestClient, document_id: str) -> httpx2.Response:
    return client.get(f"/documents/{document_id}/text")


def test_workflow_pdf_upload_store_extract(client: TestClient, tmp_path: Path) -> None:
    data = make_text_pdf([UKRAINIAN, "English page two"])
    document_id = upload(client, data, "договір.pdf")

    response = text_of(client, document_id)

    assert response.status_code == 200
    assert response.json() == {
        "document_id": document_id,
        "content_type": PDF_MIME_TYPE,
        "status": "success",
        "failure_reason": None,
        "page_count": 2,
        "character_count": len(UKRAINIAN) + len("English page two"),
        "blocks": [
            {
                "kind": "paragraph",
                "text": UKRAINIAN,
                "page": 1,
                "level": None,
                "rows": None,
            },
            {
                "kind": "paragraph",
                "text": "English page two",
                "page": 2,
                "level": None,
                "rows": None,
            },
        ],
    }
    stored = tmp_path / "store" / document_id / "content.pdf"
    assert hashlib.sha256(stored.read_bytes()).digest() == hashlib.sha256(data).digest()


def test_workflow_docx_upload_store_extract(client: TestClient) -> None:
    body = (
        para("Угода", style="Heading1")
        + para(UKRAINIAN)
        + table([["Послуга", "Сума"], ["Аудит", "1000"]])
    )
    document_id = upload(client, make_text_docx(body), "a.docx", DOCX_MIME_TYPE)

    result = text_of(client, document_id).json()

    assert result["status"] == "success"
    assert result["page_count"] is None
    assert [(b["kind"], b["level"], b["text"]) for b in result["blocks"]] == [
        ("heading", 1, "Угода"),
        ("paragraph", None, UKRAINIAN),
        ("table", None, "Послуга\tСума\nАудит\t1000"),
    ]
    assert result["blocks"][2]["rows"] == [["Послуга", "Сума"], ["Аудит", "1000"]]


def test_status_values_over_http(client: TestClient) -> None:
    empty = upload(client, make_pdf())
    scanned = upload(client, make_scanned_pdf())
    empty_docx = upload(client, make_text_docx(para("")), "a.docx", DOCX_MIME_TYPE)

    assert text_of(client, empty).json()["status"] == "empty"
    assert text_of(client, scanned).json()["status"] == "ocr_required"
    assert text_of(client, empty_docx).json()["status"] == "empty"
    assert text_of(client, empty).json()["blocks"] == []


def test_extraction_is_repeatable_and_does_not_consume_the_document(
    client: TestClient,
) -> None:
    document_id = upload(client, make_text_pdf(["same"]))
    assert text_of(client, document_id).json() == text_of(client, document_id).json()


def test_unknown_document_is_404(client: TestClient) -> None:
    response = text_of(client, str(uuid4()))
    assert response.status_code == 404
    assert response.json() == {
        "detail": "The document does not exist.",
        "code": "document_not_found",
    }


@pytest.mark.parametrize(
    "identifier",
    ["not-a-uuid", "123", str(uuid1()), "..%2F..%2Fetc", "%2e%2e", "0" * 36],
)
def test_malformed_or_non_v4_identifiers_are_422(
    client: TestClient, identifier: str
) -> None:
    response = text_of(client, identifier)
    assert response.status_code in {404, 422}
    if response.status_code == 422:
        assert isinstance(response.json()["detail"], list)
    assert "traceback" not in response.text.lower()


def test_malformed_identifier_is_not_a_404(client: TestClient) -> None:
    assert text_of(client, "not-a-uuid").status_code == 422
    assert text_of(client, str(uuid1())).status_code == 422


def test_failed_extraction_is_a_200_result(client: TestClient, tmp_path: Path) -> None:
    data = make_text_pdf(["hello"])
    document_id = upload(client, data)
    (tmp_path / "store" / document_id / "content.pdf").write_bytes(b"x" * len(data))

    response = text_of(client, document_id)

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["failure_reason"] == "unreadable"
    assert "Traceback" not in response.text


def test_limit_failure(tmp_path: Path) -> None:
    settings = Settings(storage_root=tmp_path / "s", max_extracted_characters=5)
    with TestClient(create_app(settings)) as client:
        document_id = upload(client, make_text_pdf(["too long text"]))
        result = text_of(client, document_id).json()
    assert (result["status"], result["failure_reason"]) == ("failed", "limit_exceeded")


def test_storage_read_failure_is_503_without_details(
    application: FastAPI,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    document_id = upload(client, make_text_pdf(["x"]))

    def fail(*args: object) -> None:
        raise StorageError(f"cannot read {tmp_path}")

    monkeypatch.setattr(application.state.storage, "open_content", fail)
    response = text_of(client, document_id)

    assert response.status_code == 503
    assert response.json()["code"] == "storage_unavailable"
    assert str(tmp_path) not in response.text


def test_responses_contain_no_storage_paths(client: TestClient, tmp_path: Path) -> None:
    document_id = upload(client, make_text_pdf(["x"]))
    assert str(tmp_path) not in text_of(client, document_id).text
    assert "content.pdf" not in text_of(client, document_id).text


def test_concurrent_extraction_of_both_formats(
    application: FastAPI, client: TestClient
) -> None:
    ids = [
        (upload(client, make_text_pdf([f"pdf {i}"])), f"pdf {i}") for i in range(6)
    ] + [
        (
            upload(client, make_text_docx(para(f"docx {i}")), "a.docx", DOCX_MIME_TYPE),
            f"docx {i}",
        )
        for i in range(6)
    ]

    with ThreadPoolExecutor(8) as pool:
        responses = list(pool.map(lambda item: text_of(client, item[0]), ids))

    assert [r.json()["blocks"][0]["text"] for r in responses] == [t for _, t in ids]
    assert application.state.parser_limiter.borrowed_tokens == 0


def test_cancelled_extraction_finishes_and_releases_the_parser_slot(
    application: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.routers import documents as router

    document_id = upload(client, make_text_pdf(["x"]))
    entered, release = threading.Event(), threading.Event()
    finished: list[bool] = []
    real = router.extract_stored_document

    def slow(*args: object) -> object:
        entered.set()
        assert release.wait(5)
        result = real(*args)  # type: ignore[arg-type]
        finished.append(True)
        return result

    monkeypatch.setattr(router, "extract_stored_document", slow)

    async def run() -> None:
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(transport=transport, base_url="http://t") as c:
            task = asyncio.create_task(c.get(f"/documents/{document_id}/text"))
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            threading.Timer(0.2, release.set).start()
            await asyncio.wait({task}, timeout=5)
            assert task.cancelled()

    asyncio.run(run())
    assert finished == [True]
    assert application.state.parser_limiter.borrowed_tokens == 0


def test_storage_failure_during_upload_leaves_nothing_to_extract(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.storage import local

    def fail(*args: object) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(local, "_publish_directory", fail)
    response = client.post(
        UPLOAD_URL, files={"file": ("a.pdf", make_text_pdf(["x"]), PDF_MIME_TYPE)}
    )
    assert response.status_code == 503


def test_invalid_upload_is_never_extractable(client: TestClient) -> None:
    response = client.post(
        UPLOAD_URL, files={"file": ("a.pdf", b"not a pdf", PDF_MIME_TYPE)}
    )
    assert response.status_code == 422
    assert "document_id" not in response.json()
