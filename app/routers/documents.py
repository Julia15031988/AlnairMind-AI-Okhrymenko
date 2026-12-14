"""Document upload endpoints."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Request, UploadFile, status

from app.config import Settings
from app.errors import ErrorResponse, RequestValidationResponse
from app.validation.common import validate_document, validate_form_fields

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
    checked. The document's structure is not, so a successful response does not
    prove that the file is a real, intact or harmless PDF or DOCX document.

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

    return {
        "filename": document.filename,
        "content_type": document.content_type,
    }
