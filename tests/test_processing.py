"""Processing, chunk retrieval and database consistency over HTTP (PostgreSQL)."""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db import repository
from app.db.session import DatabaseUnavailableError
from app.main import create_app
from app.services import processing
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.conftest import TEST_DATABASE_URL
from tests.factories import (
    make_pdf,
    make_scanned_pdf,
    make_text_docx,
    make_text_pdf,
    para,
    table,
)
from tests.helpers import UPLOAD_URL

SENTENCE = "Це речення про договір та його умови. "
LONG_PAGE = SENTENCE * 12  # about 450 characters


@pytest.fixture
def make_app(tmp_path: Path, clean_database: str):  # noqa: ANN201
    def build(**overrides: object) -> FastAPI:
        values: dict[str, object] = {
            "storage_root": tmp_path / "store",
            "database_url": clean_database,
            "chunk_size": 200,
            "chunk_overlap": 40,
        } | overrides
        settings = Settings(**values)  # type: ignore[arg-type]
        return create_app(settings)

    return build


@pytest.fixture
def application(make_app) -> FastAPI:  # noqa: ANN001
    return make_app()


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


def process(client: TestClient, document_id: str) -> dict:  # noqa: ANN401
    response = client.post(f"/documents/{document_id}/process")
    assert response.status_code == 200, response.text
    return response.json()


def chunks(client: TestClient, document_id: str) -> dict:  # noqa: ANN401
    response = client.get(f"/documents/{document_id}/chunks")
    assert response.status_code == 200, response.text
    return response.json()


def chunk_row_ids(url: str, document_id: str) -> list[int]:
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id FROM chunks WHERE document_id = :d ORDER BY chunk_index"),
            {"d": document_id},
        )
        result = [row[0] for row in rows]
    engine.dispose()
    return result


# --- the whole workflow ----------------------------------------------------------


def test_workflow_pdf(client: TestClient) -> None:
    pages = [LONG_PAGE, "Друга сторінка, короткий текст.", LONG_PAGE]
    document_id = upload(client, make_text_pdf(pages), "договір.pdf")

    listed = client.get("/documents").json()
    assert [d["document_id"] for d in listed] == [document_id]
    assert listed[0]["filename"] == "договір.pdf"

    result = process(client, document_id)
    assert result["extraction_status"] == "success"
    assert result["extraction_reused"] is False and result["chunks_reused"] is False
    assert result["chunker"] == "structure-v1:200:40"

    body = chunks(client, document_id)
    assert body["chunk_count"] == result["chunk_count"] == len(body["chunks"]) > 3
    assert [c["chunk_index"] for c in body["chunks"]] == list(
        range(body["chunk_count"])
    )
    assert body["extraction_status"] == "success"
    assert all(0 < c["char_count"] <= 200 for c in body["chunks"])
    assert all(c["char_count"] == len(c["text"]) for c in body["chunks"])
    assert body["chunks"][0]["page_start"] == 1
    assert body["chunks"][-1]["page_end"] == 3
    assert {c["page_start"] for c in body["chunks"]} <= {1, 2, 3}
    joined = " ".join(c["text"] for c in body["chunks"])
    assert "договір" in joined and "Друга сторінка" in joined


def test_workflow_docx_keeps_headings_and_tables(client: TestClient) -> None:
    body = (
        para("Договір", "Heading1")
        + para(SENTENCE * 4)
        + para("Оплата", "Heading2")
        + table([["Етап", "Сума"], ["Аванс", "1000"], ["Залишок", "2000"]])
        + para(SENTENCE * 2)
    )
    document_id = upload(client, make_text_docx(body), "a.docx", DOCX_MIME_TYPE)

    process(client, document_id)
    result = chunks(client, document_id)["chunks"]

    assert result[0]["headings"] == ["Договір"]
    assert any(c["headings"] == ["Договір", "Оплата"] for c in result)
    table_chunk = next(c for c in result if "Етап\tСума" in c["text"])
    assert "Аванс\t1000\nЗалишок\t2000" in table_chunk["text"]
    assert all(c["page_start"] is None for c in result)
    assert result[-1]["block_end"] == 4


def test_chunks_before_processing_and_unknown_documents(client: TestClient) -> None:
    document_id = upload(client, make_text_pdf(["x"]))
    before = chunks(client, document_id)
    assert (before["extraction_status"], before["chunk_count"]) == (None, 0)

    missing = str(uuid.uuid4())
    for response in (
        client.post(f"/documents/{missing}/process"),
        client.get(f"/documents/{missing}/chunks"),
    ):
        assert response.status_code == 404
        assert response.json()["code"] == "document_not_found"
    assert client.post("/documents/not-a-uuid/process").status_code == 422
    assert client.get("/documents/not-a-uuid/chunks").status_code == 422


# --- idempotence and reuse --------------------------------------------------------


def test_repeated_processing_reuses_everything(
    client: TestClient, clean_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE, LONG_PAGE]))
    first = process(client, document_id)
    ids = chunk_row_ids(clean_database, document_id)
    before = chunks(client, document_id)

    parsed: list[int] = []
    real = processing.extract_stored_document

    def spy(*args: object) -> object:
        parsed.append(1)
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(processing, "extract_stored_document", spy)
    second = process(client, document_id)

    assert parsed == []
    assert second["extraction_reused"] is True and second["chunks_reused"] is True
    assert second["chunk_count"] == first["chunk_count"]
    assert chunk_row_ids(clean_database, document_id) == ids
    assert chunks(client, document_id) == before


def test_changed_chunk_settings_replace_chunks_without_reparsing(
    make_app,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    first = process(client, document_id)

    parsed: list[int] = []
    real = processing.extract_stored_document
    monkeypatch.setattr(
        processing, "extract_stored_document", lambda *a: parsed.append(1) or real(*a)
    )
    with TestClient(make_app(chunk_size=100, chunk_overlap=10)) as other:
        second = process(other, document_id)
        body = chunks(other, document_id)

    assert parsed == []
    assert second["extraction_reused"] is True and second["chunks_reused"] is False
    assert second["chunker"] == "structure-v1:100:10"
    assert second["chunk_count"] > first["chunk_count"]
    assert all(c["char_count"] <= 100 for c in body["chunks"])
    assert [c["chunk_index"] for c in body["chunks"]] == list(
        range(second["chunk_count"])
    )


def test_new_extractor_version_parses_again(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    process(client, document_id)
    monkeypatch.setattr(processing, "EXTRACTOR_VERSION", 2)
    result = process(client, document_id)
    assert result["extraction_reused"] is False
    assert result["chunks_reused"] is False  # a new extraction starts unchunked
    assert result["chunk_count"] > 0


@pytest.mark.parametrize(
    ("data", "name", "mime", "status"),
    [
        (make_scanned_pdf(), "scan.pdf", PDF_MIME_TYPE, "ocr_required"),
        (make_pdf(), "blank.pdf", PDF_MIME_TYPE, "empty"),
        (make_text_docx(para("")), "e.docx", DOCX_MIME_TYPE, "empty"),
    ],
)
def test_no_chunks_without_text(
    client: TestClient, data: bytes, name: str, mime: str, status: str
) -> None:
    document_id = upload(client, data, name, mime)
    result = process(client, document_id)
    assert result["extraction_status"] == status
    assert (result["chunk_count"], result["chunker"]) == (0, None)
    assert chunks(client, document_id)["extraction_status"] == status
    # Not text-less documents get reused, but still have no chunks.
    again = process(client, document_id)
    assert again["extraction_reused"] is True and again["chunk_count"] == 0


def test_failed_extraction_is_stored_but_retried(
    client: TestClient, tmp_path: Path
) -> None:
    data = make_text_pdf(["hello"])
    document_id = upload(client, data)
    path = tmp_path / "store" / document_id / "content.pdf"
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))

    failed = process(client, document_id)
    assert (failed["extraction_status"], failed["failure_reason"]) == (
        "failed",
        "unreadable",
    )
    assert failed["chunk_count"] == 0

    path.write_bytes(original)  # the file is repaired
    retried = process(client, document_id)
    assert retried["extraction_status"] == "success"
    assert retried["extraction_reused"] is False


# --- consistency between filesystem and database ----------------------------------


def test_documents_uploaded_before_the_database_are_registered_at_startup(
    tmp_path: Path, clean_database: str
) -> None:
    store = tmp_path / "store"
    with TestClient(create_app(Settings(storage_root=store))) as no_database:
        old_id = upload(no_database, make_text_pdf([LONG_PAGE]), "old.pdf")

    settings = Settings(storage_root=store, database_url=clean_database)
    with TestClient(create_app(settings)) as client:
        assert [d["document_id"] for d in client.get("/documents").json()] == [old_id]
        assert process(client, old_id)["chunk_count"] > 0

    with TestClient(create_app(settings)) as client:  # idempotent
        assert len(client.get("/documents").json()) == 1


def test_processing_registers_a_document_that_has_no_row(
    application: FastAPI, client: TestClient, clean_database: str
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    engine = create_engine(clean_database)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM documents"))
    engine.dispose()
    assert client.get("/documents").json() == []

    assert process(client, document_id)["chunk_count"] > 0
    assert [d["document_id"] for d in client.get("/documents").json()] == [document_id]


def test_database_failure_during_upload_does_not_lose_the_file(
    application: FastAPI,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fail(*args: object) -> None:
        raise DatabaseUnavailableError("down")

    monkeypatch.setattr(repository, "register_document", fail)
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    assert (tmp_path / "store" / document_id / "content.pdf").is_file()
    monkeypatch.undo()

    assert client.get("/documents").json() == []
    assert process(client, document_id)["extraction_status"] == "success"
    assert len(client.get("/documents").json()) == 1


def test_failed_chunk_write_rolls_back_to_the_previous_chunks(
    make_app,
    client: TestClient,
    clean_database: str,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    process(client, document_id)
    before = chunks(client, document_id)
    ids = chunk_row_ids(clean_database, document_id)

    real = repository.replace_chunks

    def break_after_delete(session, extraction, drafts, signature):  # noqa: ANN001, ANN202
        real(session, extraction, drafts, signature)
        raise RuntimeError("boom after writing")

    monkeypatch.setattr(repository, "replace_chunks", break_after_delete)
    with TestClient(
        make_app(chunk_size=100, chunk_overlap=10), raise_server_exceptions=False
    ) as other:
        assert other.post(f"/documents/{document_id}/process").status_code == 500
    monkeypatch.undo()

    assert chunks(client, document_id) == before
    assert chunk_row_ids(clean_database, document_id) == ids


def test_concurrent_processing_of_one_document(
    client: TestClient, clean_database: str
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE, LONG_PAGE]))

    with ThreadPoolExecutor(6) as pool:
        responses = list(
            pool.map(
                lambda _: client.post(f"/documents/{document_id}/process"), range(6)
            )
        )

    assert [r.status_code for r in responses] == [200] * 6
    counts = {r.json()["chunk_count"] for r in responses}
    assert len(counts) == 1
    body = chunks(client, document_id)
    assert body["chunk_count"] == counts.pop()
    assert [c["chunk_index"] for c in body["chunks"]] == list(
        range(body["chunk_count"])
    )
    assert len(chunk_row_ids(clean_database, document_id)) == body["chunk_count"]


def test_several_documents_keep_their_own_chunks(client: TestClient) -> None:
    first = upload(client, make_text_pdf(["Перший " * 80]))
    second = upload(client, make_text_pdf(["Другий " * 80]))
    process(client, first)
    process(client, second)
    assert all("Перший" in c["text"] for c in chunks(client, first)["chunks"])
    assert all("Другий" in c["text"] for c in chunks(client, second)["chunks"])
    assert len(client.get("/documents").json()) == 2
    assert len(client.get("/documents?limit=1").json()) == 1
    assert client.get("/documents?limit=0").status_code == 422


# --- configuration and errors ---------------------------------------------------------


def test_without_a_database_the_new_endpoints_answer_503(tmp_path: Path) -> None:
    with TestClient(create_app(Settings(storage_root=tmp_path / "s"))) as client:
        document_id = upload(client, make_text_pdf(["x"]))  # still works
        assert client.get(f"/documents/{document_id}/text").status_code == 200
        for response in (
            client.get("/documents"),
            client.post(f"/documents/{document_id}/process"),
            client.get(f"/documents/{document_id}/chunks"),
        ):
            assert response.status_code == 503
            assert response.json()["code"] == "database_unavailable"


def test_unreachable_database_hides_credentials(tmp_path: Path) -> None:
    url = "postgresql+psycopg://alnair:s3cr3t-pass@127.0.0.1:1/alnair"
    settings = Settings(storage_root=tmp_path / "s", database_url=url)
    assert "s3cr3t-pass" not in repr(settings) and "s3cr3t-pass" not in str(settings)

    with (
        pytest.raises(DatabaseUnavailableError) as caught,
        TestClient(create_app(settings)),
    ):
        pass
    assert "s3cr3t" not in str(caught.value)

    # Once running, a database that goes away gives a clean 503.
    healthy = Settings(storage_root=tmp_path / "s2")
    application = create_app(healthy)
    from app.db.session import create_session_factory

    with TestClient(application) as client:
        application.state.session_factory = create_session_factory(url)
        response = client.get("/documents")
    assert response.status_code == 503
    assert "s3cr3t" not in response.text and "127.0.0.1" not in response.text


def test_server_refuses_to_start_on_an_unmigrated_database(
    tmp_path: Path, database_url: str
) -> None:
    from sqlalchemy import create_engine as engine_for

    server = make_url(TEST_DATABASE_URL or "")
    name = f"alnair_empty_{uuid.uuid4().hex[:10]}"
    admin = engine_for(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        settings = Settings(storage_root=tmp_path / "s", database_url=url)
        with pytest.raises(DatabaseUnavailableError), TestClient(create_app(settings)):
            pass
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.mark.parametrize(
    "url", ["sqlite:///x.db", "postgresql://u:p@h/db", "mysql://u:p@h/db", ""]
)
def test_only_the_postgresql_psycopg_url_is_accepted(url: str) -> None:
    with pytest.raises(ValueError):
        Settings(database_url=url)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("size", "overlap"), [(100, 100), (100, 150), (0, 0), (10, -1)]
)
def test_invalid_chunk_settings(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        Settings(chunk_size=size, chunk_overlap=overlap)


def test_default_chunk_settings() -> None:
    settings = Settings()
    assert (settings.chunk_size, settings.chunk_overlap) == (1000, 150)
    assert settings.database_url is None


def test_slot_is_released_after_processing(
    application: FastAPI, client: TestClient
) -> None:
    document_id = upload(client, make_text_pdf([LONG_PAGE]))
    process(client, document_id)
    client.get("/documents")
    assert application.state.parser_limiter.borrowed_tokens == 0
    assert application.state.storage_limiter.borrowed_tokens == 0
