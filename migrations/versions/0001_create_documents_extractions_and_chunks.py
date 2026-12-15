"""create documents extractions and chunks

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "registered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "content_type IN ('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')",
            name=op.f("ck_documents_content_type_known"),
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_documents_sha256_format")
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_documents_size_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
    )
    op.create_index(
        "ix_documents_created_at_id", "documents", ["created_at", "id"], unique=False
    )
    op.create_index("ix_documents_sha256", "documents", ["sha256"], unique=False)
    op.create_table(
        "extractions",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("character_count", sa.Integer(), nullable=False),
        sa.Column("blocks", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column(
            "extracted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("chunked_with", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name=op.f("ck_extractions_failure_reason_iff_failed"),
        ),
        sa.CheckConstraint(
            "(status = 'success') = (jsonb_array_length(blocks) > 0)",
            name=op.f("ck_extractions_blocks_iff_success"),
        ),
        sa.CheckConstraint(
            "status IN ('success', 'empty', 'ocr_required', 'failed')",
            name=op.f("ck_extractions_status_known"),
        ),
        sa.CheckConstraint(
            "character_count >= 0",
            name=op.f("ck_extractions_character_count_nonnegative"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_extractions_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_extractions")),
    )
    op.create_table(
        "chunks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("headings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("block_start", sa.Integer(), nullable=False),
        sa.Column("block_end", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "(page_start IS NULL) = (page_end IS NULL) AND (page_start IS NULL OR (page_start >= 1 AND page_start <= page_end))",
            name=op.f("ck_chunks_pages_consistent"),
        ),
        sa.CheckConstraint(
            "block_start >= 0 AND block_start <= block_end",
            name=op.f("ck_chunks_blocks_consistent"),
        ),
        sa.CheckConstraint(
            "char_count = char_length(text)", name=op.f("ck_chunks_char_count_matches")
        ),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_chunks_index_nonnegative")
        ),
        sa.CheckConstraint("length(text) > 0", name=op.f("ck_chunks_text_not_empty")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["extractions.document_id"],
            name=op.f("fk_chunks_document_id_extractions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chunks")),
        sa.UniqueConstraint(
            "document_id", "chunk_index", name=op.f("uq_chunks_document_id_chunk_index")
        ),
    )


def downgrade() -> None:
    op.drop_table("chunks")
    op.drop_table("extractions")
    op.drop_index("ix_documents_sha256", table_name="documents")
    op.drop_index("ix_documents_created_at_id", table_name="documents")
    op.drop_table("documents")
