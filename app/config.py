"""Application configuration loaded from environment variables."""

from pydantic import Field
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

    @property
    def max_request_body_bytes(self) -> int:
        """Largest accepted size of a whole HTTP request body."""
        return self.max_document_size_bytes + self.multipart_overhead_bytes
