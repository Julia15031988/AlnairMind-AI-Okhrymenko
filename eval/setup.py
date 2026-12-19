"""The frozen extraction and chunking configuration of a dataset version."""

from typing import Any

from app.chunking.structure import StructureChunker
from app.config import Settings
from app.extraction.base import ExtractionLimits
from app.routers.documents import extraction_limits
from app.services.processing import EXTRACTOR_VERSION
from eval.dataset import DatasetError


def current_pipeline() -> dict[str, Any]:
    """What the code does today, with the application's default chunk sizes."""
    size = int(Settings.model_fields["chunk_size"].default)
    overlap = int(Settings.model_fields["chunk_overlap"].default)
    return {
        "chunk_size": size,
        "chunk_overlap": overlap,
        "chunker_signature": StructureChunker(size, overlap).signature,
        "extractor_version": EXTRACTOR_VERSION,
        "max_extracted_characters": int(
            Settings.model_fields["max_extracted_characters"].default
        ),
    }


def frozen_pipeline(
    frozen: dict[str, Any],
) -> tuple[StructureChunker, ExtractionLimits]:
    """The chunker and extraction limits of a manifest.

    Refuses to continue if the code no longer produces what the dataset was frozen
    with: the baseline would then not be comparable.
    """
    chunker = StructureChunker(frozen["chunk_size"], frozen["chunk_overlap"])
    if chunker.signature != frozen["chunker_signature"]:
        raise DatasetError("The chunker changed since the dataset was frozen.")
    if frozen["extractor_version"] != EXTRACTOR_VERSION:
        raise DatasetError("The extractor changed since the dataset was frozen.")
    limits = extraction_limits(
        Settings(max_extracted_characters=frozen["max_extracted_characters"])
    )
    return chunker, limits
