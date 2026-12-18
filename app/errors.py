"""HTTP representation of application errors."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db.session import DatabaseUnavailableError
from app.embedding.base import EmbeddingError
from app.storage.base import DocumentNotFoundError, StorageError
from app.validation.errors import DocumentValidationError, ErrorCode

STATUS_BY_CODE = {
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    ErrorCode.TYPE_MISMATCH: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    ErrorCode.INVALID_FILENAME: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.EMPTY_FILE: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.UNEXPECTED_PARTS: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.PAYLOAD_TOO_LARGE: status.HTTP_413_CONTENT_TOO_LARGE,
    ErrorCode.INVALID_DOCUMENT: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.ENCRYPTED_DOCUMENT: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.PDF_PAGE_LIMIT_EXCEEDED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.UNSAFE_ARCHIVE: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.ARCHIVE_LIMIT_EXCEEDED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.STORAGE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.DOCUMENT_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.DATABASE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.EMBEDDING_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.INPUT_TOO_LONG: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.DOCUMENT_NOT_PROCESSED: status.HTTP_409_CONFLICT,
    ErrorCode.DOCUMENT_NOT_INDEXED: status.HTTP_409_CONFLICT,
    ErrorCode.CONCURRENT_CHANGE: status.HTTP_409_CONFLICT,
}


class ErrorResponse(BaseModel):
    """Body of an error raised by the application."""

    detail: str
    code: ErrorCode


class RequestValidationResponse(BaseModel):
    """Body of FastAPI's own 422 response, for example for a missing file."""

    detail: list[dict[str, Any]]


async def _handle_document_validation_error(
    request: Request, error: Exception
) -> JSONResponse:
    assert isinstance(error, DocumentValidationError)
    body = ErrorResponse(detail=error.detail, code=error.code)
    return JSONResponse(
        status_code=STATUS_BY_CODE[error.code],
        content=body.model_dump(mode="json"),
    )


async def _handle_storage_error(request: Request, error: Exception) -> JSONResponse:
    # The cause (paths, OS messages) stays server-side and is never returned.
    body = ErrorResponse(
        detail="Document storage is temporarily unavailable.",
        code=ErrorCode.STORAGE_UNAVAILABLE,
    )
    return JSONResponse(
        status_code=STATUS_BY_CODE[ErrorCode.STORAGE_UNAVAILABLE],
        content=body.model_dump(mode="json"),
    )


async def _handle_not_found(request: Request, error: Exception) -> JSONResponse:
    body = ErrorResponse(
        detail="The document does not exist.", code=ErrorCode.DOCUMENT_NOT_FOUND
    )
    return JSONResponse(
        status_code=STATUS_BY_CODE[ErrorCode.DOCUMENT_NOT_FOUND],
        content=body.model_dump(mode="json"),
    )


async def _handle_database_error(request: Request, error: Exception) -> JSONResponse:
    # Never include the cause: it can quote SQL, values or connection details.
    body = ErrorResponse(
        detail="The database is temporarily unavailable.",
        code=ErrorCode.DATABASE_UNAVAILABLE,
    )
    return JSONResponse(
        status_code=STATUS_BY_CODE[ErrorCode.DATABASE_UNAVAILABLE],
        content=body.model_dump(mode="json"),
    )


async def _handle_embedding_error(request: Request, error: Exception) -> JSONResponse:
    body = ErrorResponse(
        detail="The embedding model is temporarily unavailable.",
        code=ErrorCode.EMBEDDING_UNAVAILABLE,
    )
    return JSONResponse(
        status_code=STATUS_BY_CODE[ErrorCode.EMBEDDING_UNAVAILABLE],
        content=body.model_dump(mode="json"),
    )


def register_error_handlers(application: FastAPI) -> None:
    application.add_exception_handler(
        DocumentValidationError, _handle_document_validation_error
    )
    application.add_exception_handler(StorageError, _handle_storage_error)
    application.add_exception_handler(DocumentNotFoundError, _handle_not_found)
    application.add_exception_handler(DatabaseUnavailableError, _handle_database_error)
    application.add_exception_handler(EmbeddingError, _handle_embedding_error)
