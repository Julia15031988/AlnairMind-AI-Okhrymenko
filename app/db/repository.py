"""Queries. Every function takes a session; the caller owns the transaction."""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.chunking.base import ChunkDraft
from app.db.models import Chunk, Document, Extraction
from app.schemas.documents import DocumentMetadata
from app.schemas.extraction import ExtractedText


def register_document(session: Session, metadata: DocumentMetadata) -> bool:
    """Insert the document unless it exists. Returns whether a row was added."""
    statement = (
        insert(Document)
        .values(
            id=metadata.document_id,
            filename=metadata.filename,
            content_type=metadata.content_type,
            size_bytes=metadata.size_bytes,
            sha256=metadata.sha256,
            created_at=metadata.created_at,
        )
        .on_conflict_do_nothing(index_elements=[Document.id])
        .returning(Document.id)
    )
    return session.execute(statement).first() is not None


def registered_ids(session: Session) -> set[uuid.UUID]:
    return set(session.scalars(select(Document.id)))


def lock_document(session: Session, document_id: uuid.UUID) -> Document | None:
    """Fetch a document and hold a row lock until the transaction ends."""
    return session.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )


def get_document(session: Session, document_id: uuid.UUID) -> Document | None:
    return session.get(Document, document_id)


def list_documents(session: Session, limit: int, offset: int) -> list[DocumentMetadata]:
    rows = session.scalars(
        select(Document)
        .order_by(Document.created_at, Document.id)
        .limit(limit)
        .offset(offset)
    )
    return [
        DocumentMetadata(
            document_id=row.id,
            filename=row.filename,
            content_type=row.content_type,
            size_bytes=row.size_bytes,
            sha256=row.sha256,
            created_at=row.created_at,
        )
        for row in rows
    ]


def get_extraction(session: Session, document_id: uuid.UUID) -> Extraction | None:
    return session.get(Extraction, document_id)


def save_extraction(
    session: Session, result: ExtractedText, version: int
) -> Extraction:
    """Replace the document's extraction. Its chunks go with it (cascade)."""
    session.execute(
        delete(Extraction).where(Extraction.document_id == result.document_id)
    )
    row = Extraction(
        document_id=result.document_id,
        status=result.status.value,
        failure_reason=result.failure_reason.value if result.failure_reason else None,
        page_count=result.page_count,
        character_count=result.character_count,
        blocks=[block.model_dump(mode="json") for block in result.blocks],
        extractor_version=version,
        chunked_with=None,
    )
    session.add(row)
    session.flush()
    return row


def replace_chunks(
    session: Session,
    extraction: Extraction,
    drafts: Sequence[ChunkDraft],
    signature: str,
) -> None:
    """Store exactly ``drafts`` as the document's chunks, in one transaction."""
    session.execute(delete(Chunk).where(Chunk.document_id == extraction.document_id))
    session.add_all(
        Chunk(
            document_id=extraction.document_id,
            chunk_index=index,
            text=draft.text,
            char_count=len(draft.text),
            page_start=draft.page_start,
            page_end=draft.page_end,
            headings=list(draft.headings),
            block_start=draft.block_start,
            block_end=draft.block_end,
        )
        for index, draft in enumerate(drafts)
    )
    extraction.chunked_with = signature
    session.flush()


def list_chunks(session: Session, document_id: uuid.UUID) -> list[Chunk]:
    return list(
        session.scalars(
            select(Chunk)
            .where(Chunk.document_id == document_id)
            .order_by(Chunk.chunk_index)
        )
    )
