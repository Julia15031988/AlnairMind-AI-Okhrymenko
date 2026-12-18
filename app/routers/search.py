"""Semantic search endpoint."""

from functools import partial
from typing import Any

from fastapi import APIRouter, Request, status

from app.concurrency import run_to_completion_in_thread
from app.errors import ErrorResponse, RequestValidationResponse
from app.schemas.search import SearchRequest, SearchResponse
from app.services.search import search

router = APIRouter(tags=["search"])

SEARCH_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_404_NOT_FOUND: {
        "model": ErrorResponse,
        "description": "The document filter names an unknown document.",
    },
    status.HTTP_409_CONFLICT: {
        "model": ErrorResponse,
        "description": "The filtered document is not indexed (document_not_indexed).",
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": ErrorResponse | RequestValidationResponse,
        "description": "Empty or too long query, or a bad top_k.",
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "Database or embedding model unavailable.",
    },
}


@router.post("/search", responses=SEARCH_RESPONSES)
async def semantic_search(body: SearchRequest, request: Request) -> SearchResponse:
    """Find the chunks most similar in meaning to the query.

    The query is embedded with the model's query prefix and compared with the
    stored chunk vectors by exact cosine similarity (no approximate index).
    Only documents whose embeddings match the current model, revision and
    chunking are searched; others are ignored. The first call loads the model,
    which can take several seconds.
    """
    app = request.app
    response = await run_to_completion_in_thread(
        partial(search, app.state.session_factory, app.state.embedder, body),
        app.state.embedding_limiter,
    )
    return response
