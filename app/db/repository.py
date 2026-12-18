"""Queries. Every function takes a session; the caller owns the transaction."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.chunking.base import ChunkDraft
from app.db.models import (
    Chunk,
    ChunkEmbedding,
    Document,
    DocumentEmbedding,
    Extraction,
)
from app.embedding.base import EmbeddingConfig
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
    # Vectors belong to the old chunks and are stale as soon as these change.
    session.execute(
        delete(DocumentEmbedding).where(
            DocumentEmbedding.document_id == extraction.document_id
        )
    )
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


def chunk_texts(session: Session, document_id: uuid.UUID) -> list[tuple[int, str]]:
    """``(chunk id, text)`` of a document in chunk order."""
    rows = session.execute(
        select(Chunk.id, Chunk.text)
        .where(Chunk.document_id == document_id)
        .order_by(Chunk.chunk_index)
    )
    return [(row[0], row[1]) for row in rows]


def get_document_embedding(
    session: Session, document_id: uuid.UUID
) -> DocumentEmbedding | None:
    return session.get(DocumentEmbedding, document_id)


def replace_embeddings(
    session: Session,
    document_id: uuid.UUID,
    *,
    config: EmbeddingConfig,
    chunked_with: str,
    chunk_ids: Sequence[int],
    vectors: Sequence[Sequence[float]],
) -> None:
    """Store exactly these vectors for the document, replacing any older ones."""
    session.execute(
        delete(DocumentEmbedding).where(DocumentEmbedding.document_id == document_id)
    )  # cascades to the old vectors
    session.add(
        DocumentEmbedding(
            document_id=document_id,
            model_name=config.model_name,
            model_revision=config.revision,
            dimension=config.dimension,
            config_signature=config.signature,
            chunked_with=chunked_with,
            chunk_count=len(chunk_ids),
        )
    )
    session.flush()
    session.add_all(
        ChunkEmbedding(
            chunk_id=chunk_id, document_id=document_id, embedding=list(vector)
        )
        for chunk_id, vector in zip(chunk_ids, vectors, strict=True)
    )
    session.flush()


def count_embeddings(session: Session, document_id: uuid.UUID) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(ChunkEmbedding)
            .where(ChunkEmbedding.document_id == document_id)
        )
        or 0
    )


_SEARCH = text(
    """
    SELECT c.document_id, d.filename, c.chunk_index, c.text,
           c.page_start, c.page_end, c.headings, c.block_start, c.block_end,
           1 - (ce.embedding <=> CAST(:query AS vector)) AS score
    FROM chunk_embeddings ce
    JOIN chunks c ON c.id = ce.chunk_id
    JOIN document_embeddings de ON de.document_id = c.document_id
    JOIN extractions e ON e.document_id = c.document_id
    JOIN documents d ON d.id = c.document_id
    WHERE de.config_signature = :signature
      AND de.chunked_with = e.chunked_with
      AND (CAST(:document_id AS uuid) IS NULL
           OR c.document_id = CAST(:document_id AS uuid))
    ORDER BY ce.embedding <=> CAST(:query AS vector), c.document_id, c.chunk_index
    LIMIT :limit
    """
)


def search_chunks(
    session: Session,
    *,
    query_vector: Sequence[float],
    signature: str,
    top_k: int,
    document_id: uuid.UUID | None,
) -> list[Row[Any]]:
    """Exact cosine search over vectors that match the model and the chunking."""
    vector = "[" + ",".join(repr(float(x)) for x in query_vector) + "]"
    result = session.execute(
        _SEARCH,
        {
            "query": vector,
            "signature": signature,
            "document_id": str(document_id) if document_id else None,
            "limit": top_k,
        },
    )
    return list(result)


def count_indexed_documents(session: Session, signature: str) -> int:
    """Documents whose vectors are current for this model and their chunks."""
    return (
        session.scalar(
            text(
                """
            SELECT count(*) FROM document_embeddings de
            JOIN extractions e ON e.document_id = de.document_id
            WHERE de.config_signature = :signature AND de.chunked_with = e.chunked_with
            """
            ),
            {"signature": signature},
        )
        or 0
    )


def has_current_embeddings(
    session: Session, document_id: uuid.UUID, signature: str
) -> bool:
    return bool(
        session.scalar(
            text(
                """
                SELECT count(*) FROM document_embeddings de
                JOIN extractions e ON e.document_id = de.document_id
                WHERE de.document_id = :d AND de.config_signature = :signature
                  AND de.chunked_with = e.chunked_with
                """
            ),
            {"d": document_id, "signature": signature},
        )
    )
