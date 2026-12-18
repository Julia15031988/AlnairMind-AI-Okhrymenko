"""Tables: Document, Extraction, Chunk. Migrations live in ``migrations/``."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.vector import EMBEDDING_DIMENSION, Vector

# Explicit names keep migrations stable and constraints easy to recognise.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(constraint_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Document(Base):
    """A stored document. ``id`` is the ``document_id`` used by the filesystem."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint(
            "content_type IN ('application/pdf', 'application/vnd.openxmlformats-"
            "officedocument.wordprocessingml.document')",
            name="content_type_known",
        ),
        Index("ix_documents_created_at_id", "created_at", "id"),
        Index("ix_documents_sha256", "sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    filename: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Extraction(Base):
    """The latest extraction result of a document (at most one)."""

    __tablename__ = "extractions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'empty', 'ocr_required', 'failed')",
            name="status_known",
        ),
        CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name="failure_reason_iff_failed",
        ),
        CheckConstraint("character_count >= 0", name="character_count_nonnegative"),
        CheckConstraint(
            "(status = 'success') = (jsonb_array_length(blocks) > 0)",
            name="blocks_iff_success",
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(Text)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    page_count: Mapped[int | None] = mapped_column(Integer)
    character_count: Mapped[int] = mapped_column(Integer)
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    extractor_version: Mapped[int] = mapped_column(Integer)
    extracted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    chunked_with: Mapped[str | None] = mapped_column(Text)
    """Signature of the chunker that produced the stored chunks, if any."""


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="document_id_chunk_index"),
        CheckConstraint("chunk_index >= 0", name="index_nonnegative"),
        CheckConstraint("length(text) > 0", name="text_not_empty"),
        CheckConstraint("char_count = char_length(text)", name="char_count_matches"),
        CheckConstraint(
            "(page_start IS NULL) = (page_end IS NULL) AND "
            "(page_start IS NULL OR (page_start >= 1 AND page_start <= page_end))",
            name="pages_consistent",
        ),
        CheckConstraint(
            "block_start >= 0 AND block_start <= block_end", name="blocks_consistent"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("extractions.document_id", ondelete="CASCADE")
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    headings: Mapped[list[str]] = mapped_column(JSONB)
    """Heading path at the start of the chunk, outermost first."""
    block_start: Mapped[int] = mapped_column(Integer)
    block_end: Mapped[int] = mapped_column(Integer)
    """First and last extraction block (indexes into ``extractions.blocks``)."""


class DocumentEmbedding(Base):
    """Which model and chunking the stored vectors of a document belong to."""

    __tablename__ = "document_embeddings"
    __table_args__ = (
        CheckConstraint("chunk_count > 0", name="chunk_count_positive"),
        CheckConstraint("dimension > 0", name="dimension_positive"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("extractions.document_id", ondelete="CASCADE"),
        primary_key=True,
    )
    model_name: Mapped[str] = mapped_column(Text)
    model_revision: Mapped[str] = mapped_column(Text)
    dimension: Mapped[int] = mapped_column(Integer)
    config_signature: Mapped[str] = mapped_column(Text)
    """Everything that changes the vectors: model, revision, prefixes, normalization."""
    chunked_with: Mapped[str] = mapped_column(Text)
    """Chunker signature of the chunks that were embedded."""
    chunk_count: Mapped[int] = mapped_column(Integer)
    embedded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (Index("ix_chunk_embeddings_document_id", "document_id"),)

    chunk_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("document_embeddings.document_id", ondelete="CASCADE"),
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSION))
