"""Document storage. See ``app.storage.base`` for the contract."""

from app.storage.base import (
    DocumentAlreadyStoredError,
    DocumentNotFoundError,
    DocumentStorage,
    StagingRecoveryReport,
    StorageError,
    StorageInitializationError,
    StorageIntegrityError,
)
from app.storage.local import LocalDocumentStorage

__all__ = [
    "DocumentAlreadyStoredError",
    "DocumentNotFoundError",
    "DocumentStorage",
    "LocalDocumentStorage",
    "StagingRecoveryReport",
    "StorageError",
    "StorageInitializationError",
    "StorageIntegrityError",
]
