"""Document upload endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status

from app.config import Settings

PDF_MIME_TYPE = "application/pdf"
DOCX_MIME_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
ALLOWED_MIME_TYPES = frozenset({PDF_MIME_TYPE, DOCX_MIME_TYPE})

router = APIRouter(
    prefix="/documents",
    tags=["documents"],
)


def get_settings(request: Request) -> Settings:
    """Return the settings of the application handling the request."""
    settings: Settings = request.app.state.settings
    return settings


@router.post(
    "/upload",
    responses={
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The request body or the document is too large.",
        },
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {
            "description": "The declared MIME type is not PDF or DOCX.",
        },
    },
)
async def upload_document(
    file: Annotated[UploadFile, File()],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    """Accept a PDF or DOCX upload and return its basic metadata.

    Only the MIME type declared by the client is checked. This is preliminary
    validation: the file content is not inspected, so a successful response does
    not prove that the file is a real or intact PDF or DOCX document.

    The document size is checked here, after multipart parsing. The limit on the
    whole request body is enforced earlier by middleware.

    The file is not persisted. The returned filename is client-supplied,
    unsanitized data and must never be used to build a filesystem path.
    """
    content_type = file.content_type
    if content_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only PDF and DOCX files are allowed.",
        )

    # An unknown size is rejected rather than trusted.
    if file.size is None or file.size > settings.max_document_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="The document exceeds the maximum allowed size.",
        )

    return {
        # UploadFile.filename is typed as optional.
        "filename": file.filename or "",
        "content_type": content_type,
    }
