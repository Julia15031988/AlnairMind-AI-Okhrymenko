"""The storage contract. Independent of HTTP and of any storage technology.

All operations are synchronous and blocking; call them through
``run_to_completion_in_thread``, never on the event loop.
"""

from dataclasses import dataclass
from typing import BinaryIO, Protocol
from uuid import UUID

from app.schemas.documents import DocumentMetadata


class StorageError(Exception):
    """A document could not be stored, or storage is unusable.

    Messages never contain paths or submitted values. The original exception is
    chained as ``__cause__`` for operators and must never be sent to clients.
    """


class StorageInitializationError(StorageError):
    """The storage location is missing, unsafe or not writable at startup."""


class DocumentAlreadyStoredError(StorageError):
    """A committed document with this identifier exists; it was left untouched."""


class DocumentNotFoundError(StorageError):
    """No committed document has this identifier."""


class StorageIntegrityError(StorageError):
    """The bytes read from the source differ from the described document."""


@dataclass(frozen=True)
class StagingRecoveryReport:
    """Outcome of one recovery pass over abandoned staging directories."""

    removed: int = 0
    skipped_recent: int = 0
    skipped_unrecognized: int = 0
    failed: int = 0


class DocumentStorage(Protocol):
    """Where accepted documents are persisted."""

    def initialize(self) -> None:
        """Prepare the storage; raise ``StorageInitializationError`` if unusable."""
        ...

    def save(self, metadata: DocumentMetadata, source: BinaryIO) -> None:
        """Persist the document and its metadata atomically.

        Returns only after the document is committed and visible under
        ``metadata.document_id``. On any failure nothing becomes visible, an
        already committed document is never modified, and ``StorageError`` is
        raised. The position of ``source`` is restored.
        """
        ...

    def open_content(self, document_id: UUID) -> tuple[DocumentMetadata, BinaryIO]:
        """Open a committed document for reading (internal use only).

        Returns its stored metadata and a binary stream of the original bytes,
        which the caller must close. Raises ``DocumentNotFoundError`` if the
        document does not exist and ``StorageError`` if it cannot be read.
        """
        ...

    def list_document_ids(self) -> list[UUID]:
        """Identifiers of all committed documents, in a stable order."""
        ...

    def delete(self, document_id: UUID) -> bool:
        """Remove a committed document (internal use only).

        Returns ``False`` if there was no such document.
        """
        ...

    def recover_abandoned_staging(
        self, max_age_seconds: float
    ) -> StagingRecoveryReport:
        """Remove unfinished writes older than ``max_age_seconds``."""
        ...
