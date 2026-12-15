"""Uploads persist documents; failures, cancellation and recovery over HTTP."""

import asyncio
import errno
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, BinaryIO

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import STORAGE_CONCURRENCY, create_app
from app.schemas.documents import DocumentMetadata
from app.storage import StorageInitializationError
from app.storage import local as local_module
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_pdf
from tests.helpers import (
    PART_HEAD,
    PART_TAIL,
    assert_accepted,
    body_message,
    call_upload,
)
from tests.storage_helpers import committed, read_stored, staging_entries

UPLOAD_URL = "/documents/upload"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "store"


@pytest.fixture
def application(root: Path) -> FastAPI:
    return create_app(Settings(storage_root=root))


@pytest.fixture
def client(application: FastAPI) -> Iterator[TestClient]:
    with TestClient(application) as test_client:
        yield test_client


def post(
    client: TestClient,
    content: bytes,
    filename: str = "a.pdf",
    content_type: str = PDF_MIME_TYPE,
) -> httpx2.Response:
    return client.post(UPLOAD_URL, files={"file": (filename, content, content_type)})


def stored_of(root: Path, body: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    metadata = DocumentMetadata.model_validate(body)
    return read_stored(root, metadata)


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("a.pdf", PDF_MIME_TYPE, make_pdf(3)),
        ("a.docx", DOCX_MIME_TYPE, make_docx()),
        ("звіт №1 – 日本.pdf", PDF_MIME_TYPE, make_pdf()),
    ],
    ids=["pdf", "docx", "unicode-name"],
)
def test_successful_upload_is_stored_exactly(
    client: TestClient, root: Path, filename: str, content_type: str, content: bytes
) -> None:
    response = post(client, content, filename, content_type)

    assert response.status_code == 200
    body = response.json()
    assert_accepted(body, filename, content_type, content)
    stored, stored_metadata = stored_of(root, body)
    assert stored == content
    assert stored_metadata == body
    assert committed(root) == [body["document_id"]]
    assert staging_entries(root) == []


def test_identical_uploads_are_stored_separately(
    client: TestClient, root: Path
) -> None:
    content = make_pdf()
    first = post(client, content).json()
    second = post(client, content).json()

    assert first["document_id"] != second["document_id"]
    assert first["sha256"] == second["sha256"]
    assert committed(root) == sorted([first["document_id"], second["document_id"]])
    assert stored_of(root, first)[0] == stored_of(root, second)[0] == content


@pytest.mark.parametrize(
    ("filename", "content_type", "content"),
    [
        ("a.pdf", PDF_MIME_TYPE, b"not a pdf"),
        ("a.docx", DOCX_MIME_TYPE, make_pdf()),
        ("a.pdf", PDF_MIME_TYPE, b""),
        ("a.txt", "text/plain", b"hello"),
        ("../a.pdf", PDF_MIME_TYPE, make_pdf()),
        ("a.pdf", DOCX_MIME_TYPE, make_pdf()),
    ],
)
def test_rejected_documents_are_never_persisted(
    client: TestClient,
    root: Path,
    filename: str,
    content_type: str,
    content: bytes,
) -> None:
    assert post(client, content, filename, content_type).status_code >= 400
    assert committed(root) == []
    assert staging_entries(root) == []


def test_oversized_document_is_never_persisted(root: Path) -> None:
    settings = Settings(
        storage_root=root, max_document_size_bytes=1000, multipart_overhead_bytes=500
    )
    with TestClient(create_app(settings)) as client:
        assert post(client, make_pdf() + b"x" * 1000).status_code == 413
    assert committed(root) == []


def test_concurrent_pdf_and_docx_uploads(client: TestClient, root: Path) -> None:
    jobs = [
        ("a.pdf", PDF_MIME_TYPE, make_pdf(i % 3 + 1))
        if i % 2
        else ("a.docx", DOCX_MIME_TYPE, make_docx())
        for i in range(16)
    ]

    with ThreadPoolExecutor(8) as pool:
        responses = list(
            pool.map(lambda job: post(client, job[2], job[0], job[1]), jobs)
        )

    assert [r.status_code for r in responses] == [200] * len(jobs)
    ids = {r.json()["document_id"] for r in responses}
    assert len(ids) == len(jobs) and set(committed(root)) == ids
    for response, job in zip(responses, jobs, strict=True):
        assert stored_of(root, response.json())[0] == job[2]
    assert staging_entries(root) == []


# --- failures ---------------------------------------------------------------


@pytest.mark.parametrize(
    "stage", ["_fsync_file", "_publish_directory", "_fsync_directory"]
)
def test_storage_failure_returns_503_and_leaves_nothing(
    application: FastAPI,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, f"No space left on device: {root}")

    monkeypatch.setattr(local_module, stage, fail)

    with TestClient(application) as client:
        response = post(client, make_pdf(), "secret-name.pdf")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Document storage is temporarily unavailable.",
        "code": "storage_unavailable",
    }
    for leaked in (str(root), "No space", "secret-name", "staging", "Errno"):
        assert leaked not in response.text
    assert committed(root) == []
    assert staging_entries(root) == []
    assert application.state.storage_limiter.borrowed_tokens == 0


def test_failure_after_publication_point_still_succeeds(
    application: FastAPI, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = local_module._fsync_directory

    def fail_for_root(path: Path) -> None:
        if path == root:
            raise OSError(errno.EIO, "x")
        real(path)

    monkeypatch.setattr(local_module, "_fsync_directory", fail_for_root)
    with TestClient(application) as client:
        response = post(client, make_pdf())
    assert response.status_code == 200
    assert committed(root) == [response.json()["document_id"]]


def test_failure_does_not_remove_earlier_documents(
    client: TestClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = post(client, make_pdf()).json()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(local_module, "_publish_directory", fail)
    assert post(client, make_pdf()).status_code == 503

    assert committed(root) == [first["document_id"]]
    assert stored_of(root, first)[0] == make_pdf()


def test_unexpected_server_errors_do_not_become_503(
    application: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise MemoryError

    monkeypatch.setattr(application.state.storage, "save", fail)
    with TestClient(application, raise_server_exceptions=False) as client:
        assert post(client, make_pdf()).status_code == 500
    assert application.state.storage_limiter.borrowed_tokens == 0


# --- lifecycle ----------------------------------------------------------------


def test_startup_initializes_storage_and_recovers_staging(root: Path) -> None:
    stale = root / ".staging" / ("c" * 32 + ".staging")
    stale.mkdir(parents=True)
    old = time.time() - 10 * 86400
    os.utime(stale, (old, old))
    fresh = root / ".staging" / ("d" * 32 + ".staging")
    fresh.mkdir()

    with TestClient(create_app(Settings(storage_root=root))):
        pass

    assert not stale.exists()
    assert fresh.exists()


def test_startup_fails_clearly_when_storage_is_unusable(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_bytes(b"x")
    with (
        pytest.raises(StorageInitializationError),
        TestClient(create_app(Settings(storage_root=blocker / "sub"))),
    ):
        pass


def test_documents_survive_a_restart(root: Path) -> None:
    with TestClient(create_app(Settings(storage_root=root))) as client:
        body = post(client, make_pdf()).json()
    with TestClient(create_app(Settings(storage_root=root))) as client:
        assert post(client, make_docx(), "b.docx", DOCX_MIME_TYPE).status_code == 200
    assert stored_of(root, body)[0] == make_pdf()
    assert len(committed(root)) == 2


# --- cancellation -------------------------------------------------------------

REQUEST = [
    body_message(PART_HEAD + make_pdf() + PART_TAIL, more=False),
]


def instrument_save(
    application: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, threading.Event]:
    """Pause the real save just before it starts writing."""
    entered, release = threading.Event(), threading.Event()
    storage = application.state.storage
    real = storage.save

    def paused(metadata: DocumentMetadata, source: BinaryIO) -> None:
        entered.set()
        assert release.wait(5)
        real(metadata, source)

    monkeypatch.setattr(storage, "save", paused)
    return entered, release


def cancel_with_release(
    application: FastAPI, entered: threading.Event, release: threading.Event
) -> Any:
    threading.Timer(0.3, release.set).start()
    return call_upload(application, REQUEST, cancel_when=entered)


def test_cancellation_during_active_storage_finishes_the_commit(
    application: FastAPI, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = instrument_save(application, monkeypatch)

    result = cancel_with_release(application, entered, release)

    # The client never got a response, but the document is complete.
    assert result.status is None
    (name,) = committed(root)
    assert (root / name / "content.pdf").read_bytes() == make_pdf()
    assert (root / name / "metadata.json").is_file()
    assert staging_entries(root) == []
    assert application.state.storage_limiter.borrowed_tokens == 0


@pytest.mark.parametrize("point", ["before_publish", "after_publish"])
def test_cancellation_around_the_publication_point(
    application: FastAPI,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
) -> None:
    entered, release = threading.Event(), threading.Event()
    real_publish = local_module._publish_directory
    real_sync = local_module._fsync_directory

    def publish(source: Path, destination: Path) -> None:
        if point == "before_publish":
            entered.set()
            assert release.wait(5)
        real_publish(source, destination)

    def sync(path: Path) -> None:
        if point == "after_publish" and path == root:
            entered.set()
            assert release.wait(5)
        real_sync(path)

    monkeypatch.setattr(local_module, "_publish_directory", publish)
    monkeypatch.setattr(local_module, "_fsync_directory", sync)

    result = cancel_with_release(application, entered, release)

    assert result.status is None
    # Either way the worker runs to completion: committed whole, never partial.
    (name,) = committed(root)
    assert (root / name / "content.pdf").read_bytes() == make_pdf()
    assert staging_entries(root) == []


def test_cancellation_while_waiting_for_a_storage_slot(
    application: FastAPI, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = application.state.storage
    release = threading.Event()
    started: list[int] = []
    real = storage.save

    def slow(metadata: DocumentMetadata, source: BinaryIO) -> None:
        started.append(1)
        assert release.wait(10)
        real(metadata, source)

    monkeypatch.setattr(storage, "save", slow)
    limiter = application.state.storage_limiter

    async def wait_until(attribute: str, value: int) -> None:
        async with asyncio.timeout(10):
            while getattr(limiter.statistics(), attribute) != value:
                await asyncio.sleep(0.01)

    async def run() -> list[int]:
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:

            def start() -> asyncio.Task[httpx2.Response]:
                files = {"file": ("a.pdf", make_pdf(), PDF_MIME_TYPE)}
                return asyncio.create_task(client.post(UPLOAD_URL, files=files))

            active = [start() for _ in range(STORAGE_CONCURRENCY)]
            await wait_until("borrowed_tokens", STORAGE_CONCURRENCY)
            queued = start()
            await wait_until("tasks_waiting", 1)
            queued.cancel()
            await asyncio.wait({queued}, timeout=5)
            assert queued.cancelled()
            release.set()
            return [(await task).status_code for task in active]

    assert asyncio.run(run()) == [200] * STORAGE_CONCURRENCY
    assert len(started) == STORAGE_CONCURRENCY
    assert len(committed(root)) == STORAGE_CONCURRENCY
    assert limiter.borrowed_tokens == 0


def test_uploaded_file_stays_open_until_storage_finishes(
    application: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    entered, release = threading.Event(), threading.Event()
    storage = application.state.storage
    real = storage.save

    def watch(metadata: DocumentMetadata, source: BinaryIO) -> None:
        entered.set()
        assert release.wait(5)
        seen.append(source.closed)
        real(metadata, source)
        seen.append(source.closed)

    monkeypatch.setattr(storage, "save", watch)

    cancel_with_release(application, entered, release)

    assert seen == [False, False]


def test_content_is_written_exactly_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    real = local_module.LocalDocumentStorage._write_content

    def counting(self: Any, source: BinaryIO, path: Path, metadata: Any) -> None:
        reads.append(1)
        real(self, source, path, metadata)

    monkeypatch.setattr(local_module.LocalDocumentStorage, "_write_content", counting)
    assert post(client, make_pdf()).status_code == 200
    assert reads == [1]


def test_response_never_contains_storage_paths(client: TestClient, root: Path) -> None:
    response = post(client, make_pdf())
    assert str(root) not in response.text
    assert "content.pdf" not in response.text
    assert set(response.json()) == {
        "document_id",
        "filename",
        "content_type",
        "size_bytes",
        "sha256",
        "created_at",
    }
