"""Shared types of the format-specific extractors."""

import re
import unicodedata
from dataclasses import dataclass

from app.schemas.extraction import ExtractionStatus, FailureReason, TextBlock
from app.validation.docx import DocxLimits


@dataclass(frozen=True)
class ExtractionLimits:
    max_characters: int
    max_pdf_pages: int
    docx: DocxLimits


@dataclass(frozen=True)
class ParsedDocument:
    """Outcome of a successful parse. ``status`` is never ``FAILED``."""

    status: ExtractionStatus
    blocks: list[TextBlock]
    page_count: int | None = None


class ExtractionError(Exception):
    """Extraction failed. The message must not quote document content."""

    def __init__(self, reason: FailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


class CharacterBudget:
    """Counts extracted characters and refuses to exceed the limit."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def spend(self, amount: int) -> None:
        self.used += amount
        if self.used > self.limit:
            raise ExtractionError(FailureReason.LIMIT_EXCEEDED)


_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def clean_text(text: str) -> str:
    """Normalize line endings and drop control characters (keeps \\n and \\t).

    The text is otherwise unchanged: no case folding, no Unicode normalization.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Lone surrogates cannot be encoded as UTF-8 and would break the response.
    text = "".join(c for c in text if unicodedata.category(c) != "Cs")
    return _UNSAFE.sub("", text)
