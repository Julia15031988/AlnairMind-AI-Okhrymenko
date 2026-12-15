"""Text extraction from stored documents. See ``app.extraction.service``."""

from app.extraction.base import ExtractionLimits
from app.extraction.service import extract_stored_document

__all__ = ["ExtractionLimits", "extract_stored_document"]
