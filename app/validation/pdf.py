"""PDF signature and structural validation.

Passing these checks means that pypdf, in strict mode, can read the document's
cross-reference table and page tree. It does not show that the document is free
of malware, that its page contents are intact or that viewers will open it.
No text is extracted, no page content is decoded and nothing is executed.

This module is synchronous and CPU-bound; do not call it on the event loop.
"""

import io
import logging
import re
from typing import BinaryIO

from pypdf import PdfReader, apply_configuration
from pypdf.errors import DependencyError, LimitReachedError

from app.validation.errors import DocumentValidationError, ErrorCode

logger = logging.getLogger(__name__)
# pypdf's warnings quote objects from the document, so none of them may be logged.
logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)

# The signature must be the very first bytes of the file.
_SIGNATURE = re.compile(rb"%PDF-[12]\.[0-9]")
_SIGNATURE_LENGTH = 8
_END_MARKER = b"%%EOF"
# The end-of-file marker must appear within this many bytes of the end.
_END_MARKER_WINDOW = 1024
# A page tree also contains intermediate nodes. Walking stops after this many
# nodes per allowed page (plus a margin for small limits).
_NODES_PER_PAGE = 2
_NODE_MARGIN = 100
# Part of pypdf's message for that limit; pinned by a test.
_NODE_LIMIT_MESSAGE = "page tree entry limit"


def validate_pdf(stream: BinaryIO, *, max_pages: int) -> None:
    """Reject anything that is not a readable, unencrypted PDF within limits.

    The stream is read in place and left at the position it had on entry.
    """
    position = stream.tell()
    try:
        _check_signature(stream)
        _check_end_marker(stream)
        _check_structure(stream, max_pages)
    finally:
        stream.seek(position)


def _invalid(detail: str = "The file is not a valid PDF document.") -> Exception:
    return DocumentValidationError(ErrorCode.INVALID_DOCUMENT, detail)


def _too_many_pages(max_pages: int) -> Exception:
    return DocumentValidationError(
        ErrorCode.PDF_PAGE_LIMIT_EXCEEDED,
        f"The PDF document has more than {max_pages} pages.",
    )


def _encrypted() -> Exception:
    return DocumentValidationError(
        ErrorCode.ENCRYPTED_DOCUMENT, "Encrypted documents are not accepted."
    )


def _check_signature(stream: BinaryIO) -> None:
    stream.seek(0)
    if not _SIGNATURE.fullmatch(stream.read(_SIGNATURE_LENGTH)):
        raise _invalid()


def _check_end_marker(stream: BinaryIO) -> None:
    size = stream.seek(0, io.SEEK_END)
    stream.seek(max(0, size - _END_MARKER_WINDOW))
    if _END_MARKER not in stream.read(_END_MARKER_WINDOW):
        raise _invalid()


def _check_structure(stream: BinaryIO, max_pages: int) -> None:
    stream.seek(0)
    node_limit = max_pages * _NODES_PER_PAGE + _NODE_MARGIN
    try:
        # The configuration is local to this thread's context. It stops the
        # page tree walk early instead of rejecting after visiting every page.
        # strict=True: damaged documents are rejected, never repaired.
        with (
            apply_configuration(page_tree_maximum_entries=node_limit),
            PdfReader(stream, strict=True) as reader,
        ):
            # Includes documents that open with an empty password.
            if reader.is_encrypted:
                raise _encrypted()
            # pypdf finds a catalog by scanning when /Root is missing.
            if "/Root" not in reader.trailer:
                raise _invalid()
            # Counts the pages in the tree; declared /Count is not trusted.
            page_count = len(reader.pages)
    except (DocumentValidationError, MemoryError):
        raise
    except DependencyError:
        # Raised for AES encryption, which would need an extra library to open.
        raise _encrypted() from None
    except Exception as error:
        if isinstance(error, LimitReachedError) and _NODE_LIMIT_MESSAGE in str(error):
            raise _too_many_pages(max_pages) from None
        # Malformed input can raise almost any exception type inside a parser.
        # Only the type is logged: messages may quote document content.
        logger.info("PDF rejected by the parser: %s", type(error).__name__)
        raise _invalid() from None

    if page_count == 0:
        raise _invalid("The PDF document has no pages.")
    if page_count > max_pages:
        raise _too_many_pages(max_pages)
