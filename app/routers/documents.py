"""Document upload endpoints."""

from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Request, UploadFile, status

from app.concurrency import run_to_completion_in_thread
from app.config import Settings
from app.errors import ErrorResponse, RequestValidationResponse
from app.schemas.documents import DocumentMetadata
from app.services.documents import process_document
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
        partial(request.app.state.storage.save, metadata, file.file),
        request.app.state.storage_limiter,
    )
    return metadata
