"""Result of extracting text from a stored document."""

from enum import StrEnum

from pydantic import UUID4, BaseModel, ConfigDict, Field, model_validator


class ExtractionStatus(StrEnum):
    """What happened. Clients may depend on these values."""

    SUCCESS = "success"
    EMPTY = "empty"
    OCR_REQUIRED = "ocr_required"
    FAILED = "failed"


class FailureReason(StrEnum):
    """Why extraction failed. Never contains parser messages or document content."""

    UNREADABLE = "unreadable"
    LIMIT_EXCEEDED = "limit_exceeded"


class BlockKind(StrEnum):
    PARAGRAPH = "paragraph"
    HEADING = "heading"
    TABLE = "table"


class TextBlock(BaseModel):
    """One piece of text, in document order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: BlockKind
    text: str = Field(description="Plain text. Table cells are tab separated.")
    page: int | None = Field(
        default=None, ge=1, description="PDF page number, counted from 1."
    )
    level: int | None = Field(
        default=None, ge=1, le=9, description="Heading level (DOCX only)."
    )
    rows: list[list[str]] | None = Field(
        default=None, description="Cell texts of a table, row by row."
    )


class ExtractedText(BaseModel):
    """Unified result for PDF and DOCX documents."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID4
    content_type: str
    status: ExtractionStatus
    failure_reason: FailureReason | None = None
    page_count: int | None = Field(
        default=None, description="Number of pages (PDF only)."
    )
    character_count: int = Field(ge=0, description="Characters in all blocks.")
    blocks: list[TextBlock]

    @model_validator(mode="after")
    def _consistent(self) -> "ExtractedText":
        has_text = self.status is ExtractionStatus.SUCCESS
        if has_text != bool(self.blocks):
            raise ValueError("blocks are present exactly when status is success")
        if (self.status is ExtractionStatus.FAILED) != (
            self.failure_reason is not None
        ):
            raise ValueError("failure_reason is present exactly when status is failed")
        return self
