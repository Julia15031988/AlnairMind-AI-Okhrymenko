"""Format-independent checks on upload metadata and size.

These checks do not look at the document's content beyond its length. Passing
them does not show that a file is a real, intact or harmless PDF or DOCX.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from app.validation.errors import DocumentValidationError, ErrorCode

PDF_MIME_TYPE = "application/pdf"
DOCX_MIME_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
MIME_TYPES_BY_EXTENSION = {"pdf": PDF_MIME_TYPE, "docx": DOCX_MIME_TYPE}

FILE_FIELD_NAME = "file"
MAX_FILENAME_LENGTH = 255

_DRIVE_PREFIX = re.compile(r"[A-Za-z]:")
_UNSUPPORTED_DETAIL = "Only PDF and DOCX files are allowed."


@dataclass(frozen=True)
class DocumentMetadata:
    """Metadata of an upload that passed the common checks."""

    filename: str
    """Supplied by the client. Untrusted: never build a path from it."""
    content_type: str
    size: int


def validate_form_fields(field_names: Sequence[str]) -> None:
    """Require the form to consist of exactly one ``file`` part."""
    if list(field_names) != [FILE_FIELD_NAME]:
        raise DocumentValidationError(
            ErrorCode.UNEXPECTED_PARTS,
            "The request must contain exactly one part, named 'file'.",
        )


def validate_document(
    *,
    filename: str | None,
    content_disposition: str,
    content_type: str | None,
    size: int | None,
    max_size: int,
) -> DocumentMetadata:
    """Run the common checks and return the accepted metadata.

    ``content_disposition`` is the raw header of the file part. The multipart
    parser shortens full Windows paths to their last component, so ``filename``
    alone cannot show that a path was sent.
    """
    name = _validate_filename(filename, content_disposition)
    mime_type = _validate_type(name, content_type)

    # An unknown size is rejected rather than trusted.
    if size is None or size > max_size:
        raise DocumentValidationError(
            ErrorCode.PAYLOAD_TOO_LARGE,
            "The document exceeds the maximum allowed size.",
        )
    if size == 0:
        raise DocumentValidationError(ErrorCode.EMPTY_FILE, "The file is empty.")

    return DocumentMetadata(filename=name, content_type=mime_type, size=size)


def _invalid_filename(detail: str) -> DocumentValidationError:
    return DocumentValidationError(ErrorCode.INVALID_FILENAME, detail)


def _validate_filename(filename: str | None, content_disposition: str) -> str:
    """Reject unusable names. Names are never altered."""
    if filename is None or not filename.strip():
        raise _invalid_filename("The filename is empty.")
    if len(filename) > MAX_FILENAME_LENGTH:
        raise _invalid_filename(
            f"The filename is longer than {MAX_FILENAME_LENGTH} characters."
        )
    # In the raw header, a backslash is legitimate only as an escaped quote.
    if (
        "/" in filename
        or "\\" in filename
        or "\\" in content_disposition.replace('\\"', "")
        or _DRIVE_PREFIX.match(filename)
    ):
        raise _invalid_filename("The filename must not contain a path.")
    # "Cc" covers NUL, the C0 and C1 control characters and DEL.
    if any(unicodedata.category(character) == "Cc" for character in filename):
        raise _invalid_filename("The filename contains control characters.")

    stem, dot, _ = filename.rpartition(".")
    if not filename.strip(" .") or (dot and not stem.strip(" .")):
        raise _invalid_filename("The filename has no name before the extension.")
    return filename


def _validate_type(filename: str, content_type: str | None) -> str:
    """Require a supported extension and the MIME type that belongs to it."""
    _, dot, extension = filename.rpartition(".")
    expected = MIME_TYPES_BY_EXTENSION.get(extension.lower()) if dot else None
    if expected is None or content_type not in MIME_TYPES_BY_EXTENSION.values():
        raise DocumentValidationError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE, _UNSUPPORTED_DETAIL
        )
    if content_type != expected:
        raise DocumentValidationError(
            ErrorCode.TYPE_MISMATCH,
            "The file extension does not match the declared content type.",
        )
    return expected
