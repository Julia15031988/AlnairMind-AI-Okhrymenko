"""Extract text from a stored document. Synchronous; run it in a worker thread."""

import logging
from collections.abc import Callable
from typing import BinaryIO
from uuid import UUID

from app.extraction.base import ExtractionError, ExtractionLimits, ParsedDocument
from app.extraction.docx import extract_docx
from app.extraction.pdf import extract_pdf
from app.schemas.extraction import ExtractedText, ExtractionStatus, FailureReason
from app.storage.base import DocumentStorage
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE

logger = logging.getLogger(__name__)

_EXTRACTORS: dict[str, Callable[[BinaryIO, ExtractionLimits], ParsedDocument]] = {
    PDF_MIME_TYPE: extract_pdf,
    DOCX_MIME_TYPE: extract_docx,
}


def extract_stored_document(
    storage: DocumentStorage, document_id: UUID, limits: ExtractionLimits
) -> ExtractedText:
    """Read a committed document and describe its text.

    Raises ``DocumentNotFoundError`` or ``StorageError`` if it cannot be read
    from storage. A document that is stored but cannot be parsed yields a result
    with status ``failed`` rather than an exception. The stored files are only
    read, never modified.
    """
    metadata, stream = storage.open_content(document_id)
    with stream:
        try:
            parsed = _EXTRACTORS[metadata.content_type](stream, limits)
        except ExtractionError as error:
            return _failed(metadata.document_id, metadata.content_type, error)
        except MemoryError:
            raise
        except Exception as error:
            # Parsers can raise almost anything on malformed input, and their
            # messages may quote the document. Only the type is logged.
            logger.info("Text extraction failed: %s", type(error).__name__)
            return _failed(
                metadata.document_id,
                metadata.content_type,
                ExtractionError(FailureReason.UNREADABLE),
            )
    return ExtractedText(
        document_id=metadata.document_id,
        content_type=metadata.content_type,
        status=parsed.status,
        page_count=parsed.page_count,
        character_count=sum(len(block.text) for block in parsed.blocks),
        blocks=parsed.blocks,
    )


def _failed(
    document_id: UUID, content_type: str, error: ExtractionError
) -> ExtractedText:
    return ExtractedText(
        document_id=document_id,
        content_type=content_type,
        status=ExtractionStatus.FAILED,
        failure_reason=error.reason,
        character_count=0,
        blocks=[],
    )
