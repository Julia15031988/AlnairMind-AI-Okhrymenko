"""Document upload endpoints."""

from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Request, UploadFile, status

from app.concurrency import run_to_completion_in_thread
from app.config import Settings
from app.errors import ErrorResponse, RequestValidationResponse
from app.validation.common import (
    PDF_MIME_TYPE,
    validate_document,
    validate_form_fields,
)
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
) -> dict[str, str]:
    """Accept a PDF or DOCX upload and return its basic metadata.

    The filename, extension, declared MIME type, size and form shape are
    checked. PDF files are also checked structurally; DOCX files are not yet. A
    successful response never proves that a file is free of malware.

    The size of the whole request body is limited earlier by middleware.

    The file is not persisted. The returned filename is client-supplied
    metadata and must never be used to build a filesystem path.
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
    if document.content_type == PDF_MIME_TYPE:
        await run_to_completion_in_thread(
            partial(validate_pdf, file.file, max_pages=settings.max_pdf_pages),
            request.app.state.pdf_limiter,
        )

    return {
        "filename": document.filename,
        "content_type": document.content_type,
    }
