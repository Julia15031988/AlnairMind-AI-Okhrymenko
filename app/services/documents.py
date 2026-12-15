"""Document identity, content hashing and metadata.

The functions here are synchronous and read files; do not call them on the event
loop.
"""

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import BinaryIO

from app.schemas.documents import DocumentMetadata

HASH_CHUNK_SIZE = 64 * 1024


def process_document(
    stream: BinaryIO,
    *,
    validate: Callable[[], None],
    filename: str,
    content_type: str,
) -> DocumentMetadata:
    """Validate a document and, only if that succeeds, describe it."""
    validate()
    return describe_document(stream, filename=filename, content_type=content_type)


def describe_document(
    stream: BinaryIO, *, filename: str, content_type: str
) -> DocumentMetadata:
    """Hash an accepted document and give it a new identity."""
    sha256, size_bytes = hash_stream(stream)
    return DocumentMetadata(
        # Random: identity never depends on the name or the content.
        document_id=uuid.uuid4(),
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        sha256=sha256,
        created_at=datetime.now(UTC),
    )


def hash_stream(stream: BinaryIO) -> tuple[str, int]:
    """Return the SHA-256 hex digest and length of the whole stream.

    The stream is read in chunks and left at the position it had on entry.
    """
    position = stream.tell()
    digest = hashlib.sha256()
    size = 0
    try:
        stream.seek(0)
        while chunk := stream.read(HASH_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    finally:
        stream.seek(position)
    return digest.hexdigest(), size
