"""Embedding and search models of the API."""

from pydantic import UUID4, BaseModel, ConfigDict, Field, field_validator

MAX_QUERY_CHARACTERS = 2000
MAX_TOP_K = 50


class EmbeddingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID4
    chunk_count: int
    reused: bool = Field(
        description="True if current embeddings existed; nothing was computed."
    )
    model_name: str
    model_revision: str
    dimension: int


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=MAX_QUERY_CHARACTERS)
    top_k: int = Field(default=5, ge=1, le=MAX_TOP_K)
    document_id: UUID4 | None = Field(
        default=None, description="Search only this document."
    )

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be empty")
        return value


class SearchHit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    score: float = Field(
        description="Cosine similarity, from -1 to 1; higher is closer."
    )
    document_id: UUID4
    filename: str
    chunk_index: int
    text: str
    page_start: int | None
    page_end: int | None
    headings: list[str]
    block_start: int
    block_end: int


class SearchResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str
    top_k: int
    indexed_documents: int = Field(
        description="Documents with current embeddings (all, or 1 with a filter)."
    )
    results: list[SearchHit]
