"""Embed processed documents and search them. Synchronous; use worker threads.

Inference (slow) never runs inside a database transaction. A document's vectors
are written in one transaction, only if its chunks are still the ones that were
embedded.
"""

import logging
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.db import repository
from app.db.session import transaction
from app.embedding.base import Embedder, InputTooLongError
from app.schemas.extraction import ExtractionStatus
from app.schemas.search import EmbeddingResult, SearchHit, SearchRequest, SearchResponse
from app.storage.base import DocumentNotFoundError
from app.validation.errors import DocumentValidationError, ErrorCode

logger = logging.getLogger(__name__)


def _too_long(subject: str) -> DocumentValidationError:
    return DocumentValidationError(
        ErrorCode.INPUT_TOO_LONG,
        f"The {subject} is longer than the embedding model accepts.",
    )


def embed_document(
    factory: sessionmaker[Session], embedder: Embedder, document_id: UUID
) -> EmbeddingResult:
    """Compute the vectors of a processed document unless they are current."""
    config = embedder.config
    with transaction(factory) as session:
        if repository.get_document(session, document_id) is None:
            raise DocumentNotFoundError("The document does not exist.")
        extraction = repository.get_extraction(session, document_id)
        if (
            extraction is None
            or extraction.status != ExtractionStatus.SUCCESS.value
            or extraction.chunked_with is None
        ):
            raise DocumentValidationError(
                ErrorCode.DOCUMENT_NOT_PROCESSED,
                "The document has no chunks; process it first.",
            )
        chunked_with = extraction.chunked_with
        chunks = repository.chunk_texts(session, document_id)
        if repository.has_current_embeddings(
            session, document_id, config.signature
        ) and repository.count_embeddings(session, document_id) == len(chunks):
            return _result(document_id, config, len(chunks), reused=True)

    try:
        vectors = embedder.embed_passages([text for _, text in chunks])
    except InputTooLongError:
        raise _too_long("a chunk (reduce ALNAIR_CHUNK_SIZE)") from None

    with transaction(factory) as session:
        repository.lock_document(session, document_id)
        extraction = repository.get_extraction(session, document_id)
        current = repository.chunk_texts(session, document_id)
        if (
            extraction is None
            or extraction.chunked_with != chunked_with
            or [i for i, _ in current] != [i for i, _ in chunks]
        ):
            raise DocumentValidationError(
                ErrorCode.CONCURRENT_CHANGE,
                "The document was processed again meanwhile; try again.",
            )
        repository.replace_embeddings(
            session,
            document_id,
            config=config,
            chunked_with=chunked_with,
            chunk_ids=[i for i, _ in chunks],
            vectors=vectors,
        )
    return _result(document_id, config, len(chunks), reused=False)


def _result(document_id: UUID, config, count: int, *, reused: bool) -> EmbeddingResult:  # noqa: ANN001
    return EmbeddingResult(
        document_id=document_id,
        chunk_count=count,
        reused=reused,
        model_name=config.model_name,
        model_revision=config.revision,
        dimension=config.dimension,
    )


def search(
    factory: sessionmaker[Session], embedder: Embedder, request: SearchRequest
) -> SearchResponse:
    """The ``top_k`` chunks closest to the query, by exact cosine similarity."""
    config = embedder.config
    if request.document_id is not None:
        with transaction(factory) as session:
            if repository.get_document(session, request.document_id) is None:
                raise DocumentNotFoundError("The document does not exist.")
            if not repository.has_current_embeddings(
                session, request.document_id, config.signature
            ):
                raise DocumentValidationError(
                    ErrorCode.DOCUMENT_NOT_INDEXED,
                    "The document has no current embeddings; embed it first.",
                )
    try:
        vector = embedder.embed_query(request.query)
    except InputTooLongError:
        raise _too_long("query") from None

    with transaction(factory) as session:
        rows = repository.search_chunks(
            session,
            query_vector=vector,
            signature=config.signature,
            top_k=request.top_k,
            document_id=request.document_id,
        )
        indexed = (
            1
            if request.document_id is not None
            else repository.count_indexed_documents(session, config.signature)
        )
    hits = [
        SearchHit(
            score=float(row.score),
            document_id=row.document_id,
            filename=row.filename,
            chunk_index=row.chunk_index,
            text=row.text,
            page_start=row.page_start,
            page_end=row.page_end,
            headings=list(row.headings),
            block_start=row.block_start,
            block_end=row.block_end,
        )
        for row in rows
    ]
    return SearchResponse(
        query=request.query,
        top_k=request.top_k,
        indexed_documents=indexed,
        results=hits,
    )
