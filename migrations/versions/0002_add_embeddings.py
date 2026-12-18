"""add pgvector embeddings

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

from app.db.vector import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Needs the pgvector files in the server (see docker/postgres/Dockerfile).
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "document_embeddings",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("config_signature", sa.Text(), nullable=False),
        sa.Column("chunked_with", sa.Text(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column(
            "embedded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "chunk_count > 0", name=op.f("ck_document_embeddings_chunk_count_positive")
        ),
        sa.CheckConstraint(
            "dimension > 0", name=op.f("ck_document_embeddings_dimension_positive")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["extractions.document_id"],
            name=op.f("fk_document_embeddings_document_id_extractions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_document_embeddings")),
    )
    op.create_table(
        "chunk_embeddings",
        sa.Column("chunk_id", sa.BigInteger(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["chunks.id"],
            name=op.f("fk_chunk_embeddings_chunk_id_chunks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["document_embeddings.document_id"],
            name=op.f("fk_chunk_embeddings_document_id_document_embeddings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chunk_id", name=op.f("pk_chunk_embeddings")),
    )
    op.create_index(
        "ix_chunk_embeddings_document_id", "chunk_embeddings", ["document_id"]
    )


def downgrade() -> None:
    # The extension is left installed: other objects may depend on it.
    op.drop_index("ix_chunk_embeddings_document_id", table_name="chunk_embeddings")
    op.drop_table("chunk_embeddings")
    op.drop_table("document_embeddings")
