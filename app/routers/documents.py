"""Document upload endpoints."""

from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from pydantic import UUID4

from app.chunking.structure import StructureChunker
from app.concurrency import run_to_completion_in_thread
from app.config import Settings
from app.db import repository
from app.db.models import Chunk
from app.db.session import transaction
from app.errors import ErrorResponse, RequestValidationResponse
from app.extraction import ExtractionLimits, extract_stored_document
from app.schemas.chunks import ChunkList, ChunkRead, ProcessingResult
from app.schemas.documents import DocumentMetadata
from app.schemas.extraction import ExtractedText
from app.schemas.search import EmbeddingResult
from app.services.documents import process_document
from app.services.processing import process_document as process_stored
from app.services.processing import store_and_register
from app.services.search import embed_document
from app.storage.base import DocumentNotFoundError
from app.validation.common import (
    DOCX_MIME_TYPE,
    PDF_MIME_TYPE,
    validate_document,
    validate_form_fields,
)
from app.validation.docx import DocxLimits, validate_docx
from app.validation.pdf import validate_pdf

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
)

UPLOAD_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_413_CONTENT_TOO_LARGE: {
        "model": ErrorResponse,
        "description": (
            "The document is too large. An oversized request body is rejected "
            "earlier, without a code and possibly as plain text."
        ),
    },
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {
        "model": ErrorResponse,
        "description": "Unsupported or mismatched file type.",
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": ErrorResponse | RequestValidationResponse,
        "description": "Rejected upload, or a missing or non-file field.",
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "The document could not be stored (storage_unavailable).",
    },
}


def extraction_limits(settings: Settings) -> ExtractionLimits:
    return ExtractionLimits(
        max_characters=settings.max_extracted_characters,
        max_pdf_pages=settings.max_pdf_pages,
        docx=DocxLimits(
            max_entries=settings.max_docx_entries,
            max_uncompressed_bytes=settings.max_docx_uncompressed_bytes,
            max_compression_ratio=settings.max_docx_compression_ratio,
            max_xml_part_bytes=settings.max_docx_xml_part_bytes,
        ),
    )


def get_settings(request: Request) -> Settings:
    """Return the settings of the application handling the request."""
    settings: Settings = request.app.state.settings
    return settings


@router.post("/upload", responses=UPLOAD_ERROR_RESPONSES)
async def upload_document(
    request: Request,
    file: Annotated[UploadFile, File()],
    settings: Annotated[Settings, Depends(get_settings)],
) -> DocumentMetadata:
    """Accept a PDF or DOCX upload, store it and return its metadata.

    The filename, extension, declared MIME type, size and form shape are
    checked, then the structure of the PDF or DOCX file. A successful response
    never proves that a file is free of malware.

    The size of the whole request body is limited earlier by middleware.

    Each accepted upload gets a new ``document_id``, also when the content was
    uploaded before. A 200 response means the document and its metadata have
    been committed to local storage; there is no endpoint to retrieve them yet.
    If the client disconnects after the commit, the document stays stored. A
    storage failure returns 503 ``storage_unavailable`` and stores nothing.
    If a database is configured the document is also registered in it; a
    failure of that step is logged and does not fail the upload, because the
    file is the source of truth and is registered again later.
    The returned filename is client-supplied metadata and must never be used to
    build a filesystem path.
    """
    # FastAPI has already parsed the form; this returns the cached result.
    form = await request.form()
    validate_form_fields([name for name, _ in form.multi_items()])
    document = validate_document(
        filename=file.filename,
        content_disposition=file.headers.get("content-disposition", ""),
        content_type=file.content_type,
        size=file.size,
        max_size=settings.max_document_size_bytes,
    )
    validators = {
        PDF_MIME_TYPE: partial(
            validate_pdf, file.file, max_pages=settings.max_pdf_pages
        ),
        DOCX_MIME_TYPE: partial(
            validate_docx,
            file.file,
            limits=DocxLimits(
                max_entries=settings.max_docx_entries,
                max_uncompressed_bytes=settings.max_docx_uncompressed_bytes,
                max_compression_ratio=settings.max_docx_compression_ratio,
                max_xml_part_bytes=settings.max_docx_xml_part_bytes,
            ),
        ),
    }
    # One thread and one parser slot for validation, then identity and hash.
    metadata = await run_to_completion_in_thread(
        partial(
            process_document,
            file.file,
            validate=validators[document.content_type],
            filename=document.filename,
            content_type=document.content_type,
        ),
        request.app.state.parser_limiter,
    )
    # Only a validated document reaches storage. Once the storage thread has
    # started, it finishes (commit or rollback) before a cancellation is delivered.
    await run_to_completion_in_thread(
        partial(
            store_and_register,
            request.app.state.storage,
            request.app.state.session_factory,
            metadata,
            file.file,
        ),
        request.app.state.storage_limiter,
    )
    return metadata


TEXT_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_404_NOT_FOUND: {
        "model": ErrorResponse,
        "description": "No stored document has this identifier (document_not_found).",
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": RequestValidationResponse,
        "description": "The identifier is not a UUID version 4.",
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "The stored document could not be read (storage_unavailable).",
    },
}


@router.get(
    "/{document_id}/text",
    responses=TEXT_ERROR_RESPONSES,
    response_model=ExtractedText,
)
async def get_document_text(
    document_id: UUID4,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ExtractedText:
    """Extract the text of a stored document.

    ``status`` tells what the extraction found: ``success`` (blocks hold the
    text), ``empty`` (no text), ``ocr_required`` (a PDF with pictures and no
    text; OCR is not implemented) or ``failed`` (``failure_reason`` says why; the
    HTTP status is still 200 because the document exists). Text is extracted on
    every request; nothing is cached or stored, and the stored files are not
    changed. PDF text keeps its page numbers; DOCX keeps paragraph order,
    headings and tables.
    """
    limits = extraction_limits(settings)
    return await run_to_completion_in_thread(
        partial(
            extract_stored_document, request.app.state.storage, document_id, limits
        ),
        request.app.state.parser_limiter,
    )


DATABASE_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_404_NOT_FOUND: {
        "model": ErrorResponse,
        "description": "No such document (document_not_found).",
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": (
            "The database is not configured or failed (database_unavailable), "
            "or the stored file could not be read (storage_unavailable)."
        ),
    },
}


@router.get("", responses={503: DATABASE_ERROR_RESPONSES[503]})
async def list_documents(
    request: Request,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> list[DocumentMetadata]:
    """List documents registered in the database, oldest first.

    Documents uploaded before the database existed are registered when the
    server starts with the database configured, or when they are processed.
    """

    def query() -> list[DocumentMetadata]:
        with transaction(request.app.state.session_factory) as session:
            return repository.list_documents(session, limit, offset)

    return await run_to_completion_in_thread(query, request.app.state.storage_limiter)


@router.post(
    "/{document_id}/process",
    responses=DATABASE_ERROR_RESPONSES,
    response_model=ProcessingResult,
)
async def process_stored_document(
    document_id: UUID4,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProcessingResult:
    """Extract the text of a stored document, persist it and split it into chunks.

    Idempotent. A valid stored extraction is reused instead of parsing again,
    and chunks already made with the current chunker settings are kept. A
    document that exists only on disk is registered first. Documents whose
    extraction failed or needs OCR get no chunks.
    """
    chunker = StructureChunker(settings.chunk_size, settings.chunk_overlap)
    return await run_to_completion_in_thread(
        partial(
            process_stored,
            request.app.state.storage,
            request.app.state.session_factory,
            document_id,
            extraction_limits(settings),
            chunker,
        ),
        request.app.state.parser_limiter,
    )


@router.get("/{document_id}/chunks", responses=DATABASE_ERROR_RESPONSES)
async def get_document_chunks(document_id: UUID4, request: Request) -> ChunkList:
    """Return the stored chunks of a document in order.

    ``extraction_status`` is null until the document has been processed.
    """

    def query() -> ChunkList:
        with transaction(request.app.state.session_factory) as session:
            if repository.get_document(session, document_id) is None:
                raise DocumentNotFoundError("The document does not exist.")
            extraction = repository.get_extraction(session, document_id)
            rows: list[Chunk] = repository.list_chunks(session, document_id)
            chunks = [ChunkRead.model_validate(row) for row in rows]
            return ChunkList(
                document_id=document_id,
                extraction_status=extraction.status if extraction else None,
                chunker=extraction.chunked_with if extraction else None,
                chunk_count=len(chunks),
                chunks=chunks,
            )

    return await run_to_completion_in_thread(query, request.app.state.storage_limiter)


EMBED_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    **DATABASE_ERROR_RESPONSES,
    status.HTTP_409_CONFLICT: {
        "model": ErrorResponse,
        "description": (
            "Not processed yet (document_not_processed) or processed again "
            "meanwhile (concurrent_change)."
        ),
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": ErrorResponse | RequestValidationResponse,
        "description": "A chunk exceeds the model's token limit (input_too_long).",
    },
}


@router.post(
    "/{document_id}/embed",
    responses=EMBED_ERROR_RESPONSES,
    response_model=EmbeddingResult,
)
async def embed_stored_document(
    document_id: UUID4, request: Request
) -> EmbeddingResult:
    """Compute and store the embeddings of a processed document's chunks.

    Idempotent: if current embeddings (same model, revision, prefixes and
    chunking) exist, nothing is computed. Otherwise the old ones are replaced
    in one transaction. A chunk longer than the model's token limit is an error,
    never truncated. The first call loads the model.
    """
    app = request.app
    return await run_to_completion_in_thread(
        partial(
            embed_document, app.state.session_factory, app.state.embedder, document_id
        ),
        app.state.embedding_limiter,
    )
