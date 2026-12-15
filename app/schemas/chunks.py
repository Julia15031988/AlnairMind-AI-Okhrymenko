"""Chunk and processing models of the API."""

from pydantic import UUID4, BaseModel, ConfigDict, Field

from app.schemas.extraction import ExtractionStatus, FailureReason


class ChunkRead(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    chunk_index: int = Field(ge=0, description="Position in the document, from 0.")
    text: str
    char_count: int
    page_start: int | None = Field(description="First PDF page of the chunk.")
    page_end: int | None = Field(description="Last PDF page of the chunk.")
    headings: list[str] = Field(
        description="DOCX heading path where the chunk starts, outermost first."
    )
    block_start: int = Field(description="First extraction block it draws from.")
    block_end: int = Field(description="Last extraction block it draws from.")


class ChunkList(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID4
    extraction_status: ExtractionStatus | None = Field(
        description="Null if the document has not been processed yet."
    )
    chunker: str | None = Field(description="Strategy and parameters of the chunks.")
    chunk_count: int
    chunks: list[ChunkRead]


class ProcessingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID4
    extraction_status: ExtractionStatus
    failure_reason: FailureReason | None
    extraction_reused: bool = Field(
        description="True if a stored extraction was used instead of parsing again."
    )
    chunker: str | None
    chunk_count: int
    chunks_reused: bool = Field(
        description="True if the stored chunks were already made with this chunker."
    )
