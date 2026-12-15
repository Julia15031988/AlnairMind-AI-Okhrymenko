"""Text extraction from PDF documents with pypdf.

Nothing in the document is executed and no external resource is fetched. The
file was structurally validated at upload, but is parsed strictly again here.
Synchronous and CPU-bound; do not call on the event loop.
"""

import logging
from typing import BinaryIO

from pypdf import PageObject, PdfReader, apply_configuration

from app.extraction.base import (
    CharacterBudget,
    ExtractionError,
    ExtractionLimits,
    ParsedDocument,
    clean_text,
)
from app.schemas.extraction import (
    BlockKind,
    ExtractionStatus,
    FailureReason,
    TextBlock,
)

# pypdf's warnings quote objects from the document, so none may be logged.
logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)

_NODES_PER_PAGE = 2
_NODE_MARGIN = 100


def extract_pdf(stream: BinaryIO, limits: ExtractionLimits) -> ParsedDocument:
    """One paragraph block per page that has text, with its page number."""
    budget = CharacterBudget(limits.max_characters)
    node_limit = limits.max_pdf_pages * _NODES_PER_PAGE + _NODE_MARGIN
    blocks: list[TextBlock] = []
    stream.seek(0)
    with (
        apply_configuration(page_tree_maximum_entries=node_limit),
        PdfReader(stream, strict=True) as reader,
    ):
        if reader.is_encrypted:
            raise ExtractionError(FailureReason.UNREADABLE)
        pages = reader.pages
        page_count = len(pages)
        if page_count > limits.max_pdf_pages:
            raise ExtractionError(FailureReason.LIMIT_EXCEEDED)
        for number in range(page_count):
            text = clean_text(pages[number].extract_text()).strip()
            if text:
                budget.spend(len(text))
                blocks.append(
                    TextBlock(kind=BlockKind.PARAGRAPH, text=text, page=number + 1)
                )
        if blocks:
            status = ExtractionStatus.SUCCESS
        elif any(_has_image(pages[number]) for number in range(page_count)):
            # Pages with pictures and no text: probably scanned. OCR is not
            # implemented; the caller is told rather than given an empty text.
            status = ExtractionStatus.OCR_REQUIRED
        else:
            status = ExtractionStatus.EMPTY
    return ParsedDocument(status=status, blocks=blocks, page_count=page_count)


def _has_image(page: PageObject) -> bool:
    """Whether the page's resources list an image XObject (nothing is decoded)."""
    resources = page.get("/Resources")
    if resources is None:
        return False
    xobjects = resources.get_object().get("/XObject")
    if xobjects is None:
        return False
    return any(
        item.get_object().get("/Subtype") == "/Image"
        for item in xobjects.get_object().values()
    )
