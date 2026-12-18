"""Errors raised when an upload is rejected."""

from enum import StrEnum


class ErrorCode(StrEnum):
    """Stable, machine-readable identifiers. Clients may depend on them."""

    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    TYPE_MISMATCH = "type_mismatch"
    INVALID_FILENAME = "invalid_filename"
    EMPTY_FILE = "empty_file"
    UNEXPECTED_PARTS = "unexpected_parts"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    INVALID_DOCUMENT = "invalid_document"
    ENCRYPTED_DOCUMENT = "encrypted_document"
    PDF_PAGE_LIMIT_EXCEEDED = "pdf_page_limit_exceeded"
    UNSAFE_ARCHIVE = "unsafe_archive"
    ARCHIVE_LIMIT_EXCEEDED = "archive_limit_exceeded"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    DOCUMENT_NOT_FOUND = "document_not_found"
    DATABASE_UNAVAILABLE = "database_unavailable"
    EMBEDDING_UNAVAILABLE = "embedding_unavailable"
    INPUT_TOO_LONG = "input_too_long"
    DOCUMENT_NOT_PROCESSED = "document_not_processed"
    DOCUMENT_NOT_INDEXED = "document_not_indexed"
    CONCURRENT_CHANGE = "concurrent_change"


class DocumentValidationError(Exception):
    """An upload was rejected.

    ``detail`` is shown to clients, so it must not contain submitted values,
    filesystem paths or other internal information.
    """

    def __init__(self, code: ErrorCode, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
