"""Process a stored document: register, extract, persist, chunk.

Consistency model. The original file in filesystem storage is the source of
truth and is written first; database rows describe it and can be rebuilt. There
is no transaction across both systems. A file without a row is registered later
(on startup or when processed); a row without a file is not detected here.
Parsing happens outside any database transaction; the writes of one document
are serialized by a row lock and committed together.
"""

import logging
from typing import BinaryIO
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.chunking.base import Chunker
from app.db import repository
from app.db.models import Extraction
from app.db.session import DatabaseUnavailableError, transaction
from app.extraction import ExtractionLimits, extract_stored_document
from app.schemas.chunks import ProcessingResult
from app.schemas.documents import DocumentMetadata
from app.schemas.extraction import (
    ExtractedText,
    ExtractionStatus,
    FailureReason,
    TextBlock,
)
from app.storage.base import DocumentStorage

logger = logging.getLogger(__name__)

# Bump when extraction output changes, so stale results are parsed again.
EXTRACTOR_VERSION = 1


def store_and_register(
    storage: DocumentStorage,
    factory: sessionmaker[Session] | None,
    metadata: DocumentMetadata,
    source: BinaryIO,
) -> None:
    """Commit the file, then record it. A failed record never fails the upload."""
    storage.save(metadata, source)
    if factory is None:
        return
    try:
        with transaction(factory) as session:
            repository.register_document(session, metadata)
    except DatabaseUnavailableError:
        logger.warning("Stored a document that is not yet registered in the database.")


def register_stored_documents(
    storage: DocumentStorage, factory: sessionmaker[Session]
) -> int:
    """Register documents that exist on disk but not in the database."""
    with transaction(factory) as session:
        known = repository.registered_ids(session)
    added = 0
    for document_id in storage.list_document_ids():
        if document_id in known:
            continue
        metadata, stream = storage.open_content(document_id)
        stream.close()
        with transaction(factory) as session:
            added += repository.register_document(session, metadata)
    return added


def _reusable(row: Extraction | None) -> bool:
    return (
        row is not None
        and row.extractor_version == EXTRACTOR_VERSION
        # A failure may depend on limits or be transient, so it is retried.
        and row.status != ExtractionStatus.FAILED.value
    )


def process_document(
    storage: DocumentStorage,
    factory: sessionmaker[Session],
    document_id: UUID,
    limits: ExtractionLimits,
    chunker: Chunker,
) -> ProcessingResult:
    """Extract (unless a valid result exists) and chunk (unless up to date)."""
    with transaction(factory) as session:
        if repository.get_document(session, document_id) is None:
            # Uploaded before the database existed, or never registered.
            metadata, stream = storage.open_content(document_id)
            stream.close()
            repository.register_document(session, metadata)
        reuse = _reusable(repository.get_extraction(session, document_id))

    fresh: ExtractedText | None = None
    if not reuse:
        fresh = extract_stored_document(storage, document_id, limits)

    with transaction(factory) as session:
        repository.lock_document(session, document_id)
        row = repository.get_extraction(session, document_id)
        extraction_reused = _reusable(row)
        if not extraction_reused:
            if fresh is None:  # the stored result vanished meanwhile
                raise DatabaseUnavailableError("The extraction is missing.")
            row = repository.save_extraction(session, fresh, EXTRACTOR_VERSION)
        assert row is not None

        status = ExtractionStatus(row.status)
        chunks_reused = False
        count = 0
        if status is ExtractionStatus.SUCCESS:
            if row.chunked_with == chunker.signature:
                chunks_reused = True
                count = len(repository.list_chunks(session, document_id))
            else:
                blocks = [TextBlock.model_validate(item) for item in row.blocks]
                drafts = chunker.chunk(blocks)
                repository.replace_chunks(session, row, drafts, chunker.signature)
                count = len(drafts)
        elif row.chunked_with is not None:
            repository.replace_chunks(session, row, [], "")
            row.chunked_with = None
        return ProcessingResult(
            document_id=document_id,
            extraction_status=status,
            failure_reason=FailureReason(row.failure_reason)
            if row.failure_reason
            else None,
            extraction_reused=extraction_reused,
            chunker=row.chunked_with if status is ExtractionStatus.SUCCESS else None,
            chunk_count=count,
            chunks_reused=chunks_reused,
        )
