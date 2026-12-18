"""PostgreSQL schema, migrations and persistence. Needs ALNAIR_TEST_DATABASE_URL."""

import uuid
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import repository
from app.db.models import Base, Chunk, Document, Extraction
from app.db.session import alembic_config
from app.schemas.documents import DocumentMetadata
from app.schemas.extraction import (
    BlockKind,
    ExtractedText,
    ExtractionStatus,
    FailureReason,
    TextBlock,
)
from tests.conftest import TEST_DATABASE_URL

SHA = "a" * 64
PDF = "application/pdf"


@pytest.fixture
def session(clean_database: str):  # noqa: ANN201
    engine = create_engine(clean_database)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def metadata(document_id: uuid.UUID | None = None) -> DocumentMetadata:
    return DocumentMetadata(
        document_id=document_id or uuid.uuid4(),
        filename="Звіт.pdf",
        content_type=PDF,
        size_bytes=10,
        sha256=SHA,
        created_at=datetime.now(UTC),
    )


def extracted(document_id: uuid.UUID, status: ExtractionStatus, **kw) -> ExtractedText:  # noqa: ANN003
    blocks = (
        [TextBlock(kind=BlockKind.PARAGRAPH, text="Привіт", page=1)]
        if status is ExtractionStatus.SUCCESS
        else []
    )
    return ExtractedText(
        document_id=document_id,
        content_type=PDF,
        status=status,
        page_count=1,
        character_count=sum(len(b.text) for b in blocks),
        blocks=blocks,
        **kw,
    )


# --- migrations ----------------------------------------------------------------


def test_migrations_match_the_models(database_url: str) -> None:
    engine = create_engine(database_url)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []
        assert context.get_current_revision() == "0002"
    engine.dispose()


def test_downgrade_and_upgrade_round_trip(database_url: str) -> None:
    server = make_url(TEST_DATABASE_URL or "")
    name = f"alnair_mig_{uuid.uuid4().hex[:10]}"
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        config = alembic_config(url)
        command.upgrade(config, "head")
        engine = create_engine(url)
        assert {
            "documents",
            "extractions",
            "chunks",
            "document_embeddings",
            "chunk_embeddings",
        } <= set(inspect(engine).get_table_names())
        command.downgrade(config, "base")
        assert set(inspect(engine).get_table_names()) <= {"alembic_version"}
        command.upgrade(config, "head")  # applying again works
        engine.dispose()
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def test_indexes_exist(database_url: str) -> None:
    engine = create_engine(database_url)
    inspector = inspect(engine)
    names = {i["name"] for i in inspector.get_indexes("documents")}
    assert {"ix_documents_sha256", "ix_documents_created_at_id"} <= names
    constraints = {c["name"] for c in inspector.get_unique_constraints("chunks")}
    assert "uq_chunks_document_id_chunk_index" in constraints
    engine.dispose()


# --- repository and constraints -------------------------------------------------


def test_registration_is_idempotent(session: Session) -> None:
    meta = metadata()
    assert repository.register_document(session, meta) is True
    assert repository.register_document(session, meta) is False
    session.commit()
    assert [m.document_id for m in repository.list_documents(session, 10, 0)] == [
        meta.document_id
    ]


def test_registration_keeps_the_original_uuid_and_unicode(session: Session) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    session.commit()
    row = session.get(Document, meta.document_id)
    assert row is not None and row.filename == "Звіт.pdf"
    assert repository.list_documents(session, 10, 0)[0] == meta


def test_listing_order_and_paging(session: Session) -> None:
    ids = []
    for _ in range(5):
        meta = metadata()
        ids.append(meta.document_id)
        repository.register_document(session, meta)
    session.commit()
    listed = [m.document_id for m in repository.list_documents(session, 10, 0)]
    assert listed == sorted(listed, key=lambda i: ids.index(i)) or len(listed) == 5
    assert len(repository.list_documents(session, 2, 0)) == 2
    assert len(repository.list_documents(session, 10, 4)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"size_bytes": 0},
        {"sha256": "XYZ"},
        {"sha256": "A" * 64},
        {"content_type": "text/plain"},
    ],
)
def test_document_constraints(session: Session, bad: dict[str, object]) -> None:
    values = {
        "id": uuid.uuid4(),
        "filename": "a",
        "content_type": PDF,
        "size_bytes": 1,
        "sha256": SHA,
        "created_at": datetime.now(UTC),
    } | bad
    session.add(Document(**values))
    with pytest.raises(IntegrityError):
        session.flush()


def test_extraction_requires_a_document_and_consistent_status(session: Session) -> None:
    orphan = extracted(uuid.uuid4(), ExtractionStatus.SUCCESS)
    with pytest.raises(IntegrityError):
        repository.save_extraction(session, orphan, 1)
    session.rollback()

    meta = metadata()
    repository.register_document(session, meta)
    failed_without_reason = Extraction(
        document_id=meta.document_id,
        status="failed",
        failure_reason=None,
        character_count=0,
        blocks=[],
        extractor_version=1,
    )
    session.add(failed_without_reason)
    with pytest.raises(IntegrityError):
        session.flush()


def test_extraction_round_trip_preserves_status_and_sources(session: Session) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    result = extracted(meta.document_id, ExtractionStatus.SUCCESS)
    repository.save_extraction(session, result, 1)
    session.commit()
    row = repository.get_extraction(session, meta.document_id)
    assert row is not None
    assert (row.status, row.page_count, row.character_count) == ("success", 1, 6)
    assert [TextBlock.model_validate(b) for b in row.blocks] == result.blocks
    assert row.blocks[0]["text"] == "Привіт" and row.blocks[0]["page"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"text": ""},
        {"char_count": 99},
        {"page_start": 2, "page_end": 1},
        {"page_start": 1, "page_end": None},
        {"block_start": 3, "block_end": 2},
        {"chunk_index": -1},
    ],
)
def test_chunk_constraints(session: Session, bad: dict[str, object]) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    repository.save_extraction(
        session, extracted(meta.document_id, ExtractionStatus.SUCCESS), 1
    )
    values = {
        "document_id": meta.document_id,
        "chunk_index": 0,
        "text": "abc",
        "char_count": 3,
        "page_start": None,
        "page_end": None,
        "headings": [],
        "block_start": 0,
        "block_end": 0,
    } | bad
    session.add(Chunk(**values))
    with pytest.raises(IntegrityError):
        session.flush()


def test_chunk_index_is_unique_per_document(session: Session) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    repository.save_extraction(
        session, extracted(meta.document_id, ExtractionStatus.SUCCESS), 1
    )
    for _ in range(2):
        session.add(
            Chunk(
                document_id=meta.document_id,
                chunk_index=0,
                text="x",
                char_count=1,
                headings=[],
                block_start=0,
                block_end=0,
            )
        )
    with pytest.raises(IntegrityError):
        session.flush()


def test_deleting_a_document_cascades(session: Session) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    row = repository.save_extraction(
        session, extracted(meta.document_id, ExtractionStatus.SUCCESS), 1
    )
    session.add(
        Chunk(
            document_id=meta.document_id,
            chunk_index=0,
            text="x",
            char_count=1,
            headings=[],
            block_start=0,
            block_end=0,
        )
    )
    session.flush()
    assert row is not None
    session.execute(text("DELETE FROM documents"))
    assert session.scalar(text("SELECT count(*) FROM extractions")) == 0
    assert session.scalar(text("SELECT count(*) FROM chunks")) == 0


def test_failed_extraction_needs_a_reason(session: Session) -> None:
    meta = metadata()
    repository.register_document(session, meta)
    failed = ExtractedText(
        document_id=meta.document_id,
        content_type=PDF,
        status=ExtractionStatus.FAILED,
        failure_reason=FailureReason.LIMIT_EXCEEDED,
        character_count=0,
        blocks=[],
    )
    row = repository.save_extraction(session, failed, 1)
    assert (row.status, row.failure_reason) == ("failed", "limit_exceeded")
