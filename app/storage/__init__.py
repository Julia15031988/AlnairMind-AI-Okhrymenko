"""Document storage. See ``app.storage.base`` for the contract."""

from app.storage.base import (
    DocumentAlreadyStoredError,
    DocumentStorage,
    StagingRecoveryReport,
    StorageError,
    StorageInitializationError,
    StorageIntegrityError,
)
from app.storage.local import LocalDocumentStorage

__all__ = [
    "DocumentAlreadyStoredError",
    "DocumentStorage",
    "LocalDocumentStorage",
    "StagingRecoveryReport",
    "StorageError",
    "StorageInitializationError",
    "StorageIntegrityError",
]
