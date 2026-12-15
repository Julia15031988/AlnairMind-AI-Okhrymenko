"""Local filesystem storage with staged, atomically published documents.

Layout under the storage root (see "Document storage" in README.md)::

    <root>/.staging/<random hex>.staging/   unfinished writes
    <root>/<document uuid>/content.pdf|docx  committed documents
    <root>/<document uuid>/metadata.json

Paths are built only from server-generated UUIDs and fixed names, never from
client-supplied filenames.
"""

import hashlib
import logging
import os
import re
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import BinaryIO

from app.schemas.documents import DocumentMetadata
from app.storage.base import (
    DocumentAlreadyStoredError,
    DocumentNotFoundError,
    StagingRecoveryReport,
    StorageError,
    StorageInitializationError,
    StorageIntegrityError,
)
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE

logger = logging.getLogger("app.storage")

STAGING_DIRECTORY = ".staging"
STAGING_SUFFIX = ".staging"
_STAGING_NAME = re.compile(r"^[0-9a-f]{32}\.staging$")
METADATA_FILENAME = "metadata.json"
CONTENT_EXTENSIONS = {PDF_MIME_TYPE: "pdf", DOCX_MIME_TYPE: "docx"}
WRITE_CHUNK_SIZE = 64 * 1024
MAX_METADATA_BYTES = 64 * 1024


def _is_link(info: os.stat_result) -> bool:
    """Symbolic link, or a Windows junction or other reparse point."""
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse)


def _require_real_directory(path: Path) -> None:
    """Fail unless ``path`` is a directory that is not a link of any kind."""
    info = os.lstat(path)
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise StorageInitializationError(
            "A storage directory is not a plain directory."
        )


def _fsync_file(descriptor: int) -> None:
    os.fsync(descriptor)


def _fsync_directory(path: Path) -> None:
    """Flush a directory's entries to disk. Not supported on Windows: no-op."""
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _publish_directory(source: Path, destination: Path) -> None:
    """Move ``source`` to ``destination`` without replacing a committed document.

    ``os.rename`` is used, not ``os.replace``. On Windows it fails if the
    destination exists. On POSIX, ``rename(2)`` fails with ENOTEMPTY or EEXIST
    for a non-empty destination directory and may replace only an *empty* one;
    a committed document directory is never empty because it is published
    complete. The kernel decides atomically, so there is no check-then-act race.
    """
    try:
        os.rename(source, destination)
    except OSError as error:
        if destination.exists() or destination.is_symlink():
            raise DocumentAlreadyStoredError("The document already exists.") from error
        raise


def _remove_tree(path: Path) -> None:
    """Delete ``path`` without ever following links (symlinks or junctions)."""
    info = os.lstat(path)
    if _is_link(info):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)  # directory symlinks and junctions on Windows
        return
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(path)
        return
    with os.scandir(path) as entries:
        children = [entry.path for entry in entries]
    for child in children:
        _remove_tree(Path(child))
    os.rmdir(path)


def _newest_modification(path: Path) -> float:
    """Latest mtime of a directory and its direct children, links not followed."""
    newest = os.lstat(path).st_mtime
    with os.scandir(path) as entries:
        for entry in entries:
            newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
    return newest


class LocalDocumentStorage:
    """``DocumentStorage`` on a local directory.

    Supported process model: one application process per storage root. Active
    writes of this process are tracked in memory and never recovered. Another
    process sharing the root is protected only by the age threshold.
    """

    def __init__(self, root: Path) -> None:
        # Creating the object touches no files; see ``initialize``.
        self._configured_root = root
        self._absolute_root: Path | None = None
        self._active: set[str] = set()
        self._active_lock = threading.Lock()

    @property
    def root(self) -> Path:
        """The absolute storage root, resolved once against the working directory."""
        if self._absolute_root is None:
            self._absolute_root = self._configured_root.absolute()
        return self._absolute_root

    @property
    def _staging(self) -> Path:
        return self.root / STAGING_DIRECTORY

    def initialize(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            _require_real_directory(self.root)
            self._staging.mkdir(exist_ok=True, mode=0o700)
            _require_real_directory(self._staging)
            probe = self._staging / f"{uuid.uuid4().hex}.probe"
            with open(probe, "xb") as handle:
                handle.write(b"ok")
            probe.unlink()
        except StorageInitializationError:
            raise
        except OSError as error:
            raise StorageInitializationError(
                "Storage cannot be initialized."
            ) from error

    def _document_directory(self, document_id: uuid.UUID) -> Path:
        if not isinstance(document_id, uuid.UUID):
            raise TypeError("document_id must be a UUID")
        return self.root / str(document_id)

    def _begin_staging(self) -> Path:
        # Ensures the staging area also exists if initialize() was not called.
        self._staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        _require_real_directory(self._staging)
        name = f"{uuid.uuid4().hex}{STAGING_SUFFIX}"
        with self._active_lock:
            self._active.add(name)
        path = self._staging / name
        try:
            path.mkdir(mode=0o700)
        except BaseException:
            self._end_staging(name)
            raise
        return path

    def _end_staging(self, name: str) -> None:
        with self._active_lock:
            self._active.discard(name)

    def save(self, metadata: DocumentMetadata, source: BinaryIO) -> None:
        extension = CONTENT_EXTENSIONS.get(metadata.content_type)
        if extension is None:
            raise StorageError("Unsupported document type.")
        final = self._document_directory(metadata.document_id)
        position = source.tell()
        staging: Path | None = None
        published = False
        try:
            staging = self._begin_staging()
            source.seek(0)
            self._write_content(source, staging / f"content.{extension}", metadata)
            self._write_metadata(staging / METADATA_FILENAME, metadata)
            _fsync_directory(staging)
            _publish_directory(staging, final)
            published = True
        except StorageError:
            raise
        except OSError as error:
            raise StorageError("The document could not be stored.") from error
        finally:
            source.seek(position)
            if staging is not None:
                if not published:
                    self._discard_staging(staging)
                self._end_staging(staging.name)
        # The document is committed and visible. Failing here would report an
        # error for a stored document, so this step is best effort.
        try:
            _fsync_directory(self.root)
        except OSError:
            logger.warning("Could not synchronize the storage root after publishing.")

    def _write_content(
        self, source: BinaryIO, path: Path, metadata: DocumentMetadata
    ) -> None:
        digest = hashlib.sha256()
        written = 0
        with open(path, "xb") as out:
            while chunk := source.read(WRITE_CHUNK_SIZE):
                written += len(chunk)
                if written > metadata.size_bytes:
                    break
                digest.update(chunk)
                out.write(chunk)
            if written != metadata.size_bytes or digest.hexdigest() != metadata.sha256:
                raise StorageIntegrityError("The stored bytes differ from the upload.")
            out.flush()
            _fsync_file(out.fileno())
        if os.stat(path).st_size != metadata.size_bytes:
            raise StorageIntegrityError("The stored file has an unexpected size.")

    def _write_metadata(self, path: Path, metadata: DocumentMetadata) -> None:
        payload = metadata.model_dump_json(indent=2).encode("utf-8")
        with open(path, "xb") as out:
            out.write(payload)
            out.flush()
            _fsync_file(out.fileno())

    def _discard_staging(self, staging: Path) -> None:
        try:
            _remove_tree(staging)
        except FileNotFoundError:
            pass
        except OSError:
            # Left for recover_abandoned_staging. Never raised: the original
            # failure is the one to report.
            logger.warning("Could not remove a staging directory after a failure.")

    def open_content(self, document_id: uuid.UUID) -> tuple[DocumentMetadata, BinaryIO]:
        directory = self._document_directory(document_id)
        try:
            try:
                info = os.lstat(directory)
            except FileNotFoundError:
                raise DocumentNotFoundError("The document does not exist.") from None
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                raise StorageError("A stored document is not a plain directory.")
            with open(directory / METADATA_FILENAME, "rb") as handle:
                raw = handle.read(MAX_METADATA_BYTES + 1)
            if len(raw) > MAX_METADATA_BYTES:
                raise StorageError("Stored metadata is too large.")
            try:
                metadata = DocumentMetadata.model_validate_json(raw)
            except ValueError as error:
                raise StorageError("Stored metadata is invalid.") from error
            extension = CONTENT_EXTENSIONS.get(metadata.content_type)
            if extension is None or metadata.document_id != document_id:
                raise StorageError("Stored metadata does not match the document.")
            content = directory / f"content.{extension}"
            content_info = os.lstat(content)
            if (
                _is_link(content_info)
                or not stat.S_ISREG(content_info.st_mode)
                or content_info.st_size != metadata.size_bytes
            ):
                raise StorageError("The stored content is not the uploaded file.")
            return metadata, open(content, "rb")
        except OSError as error:
            raise StorageError("The document could not be read.") from error

    def list_document_ids(self) -> list[uuid.UUID]:
        try:
            with os.scandir(self.root) as entries:
                names = [e.name for e in entries if e.name != STAGING_DIRECTORY]
        except FileNotFoundError:
            return []
        except OSError as error:
            raise StorageError("The storage could not be listed.") from error
        found = []
        for name in names:
            try:
                parsed = uuid.UUID(name)
            except ValueError:
                continue
            if str(parsed) == name:
                found.append(parsed)
        return sorted(found)

    def delete(self, document_id: uuid.UUID) -> bool:
        final = self._document_directory(document_id)
        name = f"{uuid.uuid4().hex}{STAGING_SUFFIX}"
        with self._active_lock:
            self._active.add(name)
        trash = self._staging / name
        try:
            try:
                # Unpublish atomically first, so no half-deleted document is visible.
                os.rename(final, trash)
            except FileNotFoundError:
                return False
            except OSError as error:
                raise StorageError("The document could not be deleted.") from error
            try:
                _remove_tree(trash)
            except OSError:
                logger.warning("Could not remove a deleted document completely.")
            return True
        finally:
            self._end_staging(name)

    def recover_abandoned_staging(
        self, max_age_seconds: float, *, now: float | None = None
    ) -> StagingRecoveryReport:
        """Remove staging directories that are abandoned.

        A directory qualifies only if its name matches the staging convention,
        it is a plain directory, it is not an active write of this process, and
        neither it nor its direct children changed within ``max_age_seconds``.
        Committed documents live outside ``.staging`` and are never examined.
        """
        current = time.time() if now is None else now
        removed = recent = unrecognized = failed = 0
        try:
            with os.scandir(self._staging) as scan:
                names = [entry.name for entry in scan]
        except FileNotFoundError:
            return StagingRecoveryReport()
        except OSError:
            logger.warning("Could not list the staging directory.")
            return StagingRecoveryReport(failed=1)
        with self._active_lock:
            active = set(self._active)
        for name in names:
            path = self._staging / name
            if not _STAGING_NAME.match(name):
                unrecognized += 1
                continue
            if name in active:
                recent += 1
                continue
            try:
                info = os.lstat(path)
                if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                    unrecognized += 1
                    continue
                if current - _newest_modification(path) < max_age_seconds:
                    recent += 1
                    continue
                _remove_tree(path)
                removed += 1
            except FileNotFoundError:
                continue  # removed concurrently: idempotent
            except OSError:
                failed += 1
                logger.warning("Could not remove an abandoned staging directory.")
        report = StagingRecoveryReport(removed, recent, unrecognized, failed)
        logger.info("Staging recovery finished: %s", report)
        return report
