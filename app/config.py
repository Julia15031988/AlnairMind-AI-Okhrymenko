"""Application configuration loaded from environment variables."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated, immutable application settings.

    Values come from ``ALNAIR_``-prefixed environment variables. Arguments passed
    to the constructor take precedence, which keeps tests independent of the
    environment. No ``.env`` file is read implicitly.
    """

    model_config = SettingsConfigDict(env_prefix="ALNAIR_", frozen=True)

    max_document_size_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    """Largest accepted size of an uploaded document."""

    multipart_overhead_bytes: int = Field(default=64 * 1024, gt=0)
    """Allowance for boundaries and part headers on top of the document size."""

    max_pdf_pages: int = Field(default=1000, gt=0)
    """Largest accepted number of pages in a PDF document."""

    max_docx_entries: int = Field(default=1000, gt=0)
    """Largest accepted number of entries in a DOCX archive."""

    max_docx_uncompressed_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    """Largest accepted total size of a DOCX archive after decompression."""

    max_docx_compression_ratio: int = Field(default=100, gt=0)
    """Largest ratio for entries over 1 MiB after decompression."""

    max_docx_xml_part_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    """Largest accepted size of one XML part after decompression."""

    max_extracted_characters: int = Field(default=1_000_000, gt=0)
    """Most characters extracted from one document; more is a failed extraction."""

    database_url: SecretStr | None = None
    """``postgresql+psycopg://user:password@host:port/database``. Without it the
    database features (listing, processing, chunks) answer 503 and uploads are
    not recorded in a database. Never logged or shown."""

    chunk_size: int = Field(default=1000, gt=0)
    """Largest chunk, in characters."""

    chunk_overlap: int = Field(default=150, ge=0)
    """Characters shared by consecutive chunks. Must be below ``chunk_size``."""

    embedding_model: str = "intfloat/multilingual-e5-small"
    """Sentence Transformers model. The E5 prefixes and the 384 dimensions are
    built in; another model needs matching code and a migration."""

    embedding_model_revision: str = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
    """Exact model revision (commit). Embeddings of another revision are not mixed."""

    embedding_device: Literal["auto", "cpu", "cuda"] = "auto"
    """``auto`` uses CUDA if available; ``cuda`` falls back to the CPU."""

    embedding_batch_size: int = Field(default=32, gt=0, le=1024)
    """Chunks encoded per model call."""

    storage_root: Path = Path("data/documents")
    """Directory for stored documents. A relative path is resolved against the
    working directory of the server process when storage starts."""

    staging_max_age_seconds: int = Field(default=24 * 60 * 60, gt=0)
    """Unfinished writes untouched for this long are removed at startup."""

    @field_validator("database_url")
    @classmethod
    def _require_postgresql(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(
            "postgresql+psycopg://"
        ):
            raise ValueError("database_url must start with postgresql+psycopg://")
        return value

    @model_validator(mode="after")
    def _overlap_below_size(self) -> "Settings":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be below chunk_size")
        return self

    @field_validator("storage_root")
    @classmethod
    def _require_storage_root(cls, value: Path) -> Path:
        # Path("") is ".", which would put documents into the working directory.
        if str(value) in {"", "."} or "\x00" in str(value):
            raise ValueError("storage_root must name a dedicated directory")
        return value

    @property
    def max_request_body_bytes(self) -> int:
        """Largest accepted size of a whole HTTP request body."""
        return self.max_document_size_bytes + self.multipart_overhead_bytes
