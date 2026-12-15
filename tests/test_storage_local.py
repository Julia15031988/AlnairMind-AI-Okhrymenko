"""Unit tests for LocalDocumentStorage."""

import errno
import io
import json
import os
import threading
import time
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

import pytest

from app.schemas.documents import DocumentMetadata
from app.storage import (
    DocumentAlreadyStoredError,
    DocumentStorage,
    LocalDocumentStorage,
    StorageError,
    StorageInitializationError,
    StorageIntegrityError,
)
from app.storage import local as local_module
from tests.storage_helpers import (
    committed,
    describe,
    describe_docx,
    make_directory_link,
    read_stored,
    staging_entries,
)

OLD = 10_000


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "documents"


@pytest.fixture
def storage(root: Path) -> LocalDocumentStorage:
    result = LocalDocumentStorage(root)
    result.initialize()
    return result


def test_local_storage_satisfies_the_protocol(root: Path) -> None:
    protocol_view: DocumentStorage = LocalDocumentStorage(root)
    assert protocol_view is not None


@pytest.mark.parametrize("docx", [False, True], ids=["pdf", "docx"])
def test_saved_document_is_complete(
    storage: LocalDocumentStorage, root: Path, docx: bool
) -> None:
    metadata, data = describe_docx() if docx else describe()

    storage.save(metadata, io.BytesIO(data))

    stored, stored_metadata = read_stored(root, metadata)
    assert stored == data
    assert len(stored) == metadata.size_bytes
    assert DocumentMetadata.model_validate(stored_metadata) == metadata
    assert stored_metadata["sha256"] == metadata.sha256
    assert committed(root) == [str(metadata.document_id)]
    extension = "docx" if docx else "pdf"
    assert sorted(p.name for p in (root / str(metadata.document_id)).iterdir()) == [
        f"content.{extension}",
        "metadata.json",
    ]
    assert staging_entries(root) == []


def test_unicode_filename_is_preserved_only_in_metadata(
    storage: LocalDocumentStorage, root: Path
) -> None:
    name = "звіт-日本語-é.pdf"
    metadata, data = describe(filename=name)

    storage.save(metadata, io.BytesIO(data))

    raw = (root / str(metadata.document_id) / "metadata.json").read_bytes()
    assert json.loads(raw.decode("utf-8"))["filename"] == name
    assert name.encode("utf-8") in raw
    assert committed(root) == [str(metadata.document_id)]


def test_hostile_filename_never_reaches_the_filesystem(
    storage: LocalDocumentStorage, root: Path, tmp_path: Path
) -> None:
    name = "../../escape/..\\..\\x/CON.pdf"
    metadata, data = describe(filename=name)

    storage.save(metadata, io.BytesIO(data))

    assert committed(root) == [str(metadata.document_id)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["documents"]
    assert read_stored(root, metadata)[1]["filename"] == name


def test_source_position_is_restored_and_read_is_chunked(
    storage: LocalDocumentStorage,
) -> None:
    metadata, data = describe(local_pdf(3 * local_module.WRITE_CHUNK_SIZE + 5))
    amounts: list[int | None] = []

    class Recording(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            amounts.append(size)
            return super().read(size)

    source = Recording(data)
    source.seek(17)

    storage.save(metadata, source)

    assert source.tell() == 17
    assert set(amounts) == {local_module.WRITE_CHUNK_SIZE}


def local_pdf(size: int) -> bytes:
    from tests.factories import pdf_of_size

    return pdf_of_size(size)


def test_directory_name_is_the_document_uuid(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe()
    storage.save(metadata, io.BytesIO(data))
    (name,) = committed(root)
    assert UUID(name) == metadata.document_id
    assert name == str(metadata.document_id)


# --- failure injection -------------------------------------------------------


def assert_nothing_left(root: Path) -> None:
    assert committed(root) == []
    assert staging_entries(root) == []


class FailingSource(io.BytesIO):
    """Fails on the second read, as a broken disk-backed upload would."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.reads = 0

    def read(self, size: int | None = -1, /) -> bytes:
        self.reads += 1
        if self.reads == 2:
            raise OSError(errno.EIO, "boom /secret/path")
        return super().read(size)


def test_failure_while_reading_content(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe(local_pdf(3 * local_module.WRITE_CHUNK_SIZE))

    with pytest.raises(StorageError) as caught:
        storage.save(metadata, FailingSource(data))

    assert "secret" not in str(caught.value)
    assert_nothing_left(root)


@pytest.mark.parametrize(
    ("error", "stage"),
    [
        (errno.ENOSPC, "_fsync_file"),
        (errno.EIO, "_fsync_file"),
        (errno.EACCES, "_publish_directory"),
        (errno.ENOSPC, "_write_metadata"),
        (errno.EACCES, "_write_metadata"),
    ],
)
def test_oserror_at_each_stage_is_a_clean_storage_error(
    storage: LocalDocumentStorage,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: int,
    stage: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(error, "/very/secret/location")

    if stage == "_write_metadata":
        monkeypatch.setattr(LocalDocumentStorage, stage, fail)
    else:
        monkeypatch.setattr(local_module, stage, fail)
    metadata, data = describe()

    with pytest.raises(StorageError) as caught:
        storage.save(metadata, io.BytesIO(data))

    assert "secret" not in str(caught.value)
    assert_nothing_left(root)


def test_directory_sync_failure_before_publication_stores_nothing(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path) -> None:
        raise OSError(errno.EIO, "sync")

    monkeypatch.setattr(local_module, "_fsync_directory", fail)
    metadata, data = describe()

    with pytest.raises(StorageError):
        storage.save(metadata, io.BytesIO(data))

    assert_nothing_left(root)


def test_failure_to_sync_the_root_after_publication_keeps_the_document(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = local_module._fsync_directory

    def fail_for_root(path: Path) -> None:
        if path == storage.root:
            raise OSError(errno.EIO, "sync")
        real(path)

    monkeypatch.setattr(local_module, "_fsync_directory", fail_for_root)
    metadata, data = describe()

    storage.save(metadata, io.BytesIO(data))

    assert read_stored(root, metadata)[0] == data


def test_permission_error_when_creating_staging(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(self: Path, *args: object, **kwargs: object) -> None:
        if self.name.endswith(".staging") and self.parent.name == ".staging":
            raise PermissionError(errno.EACCES, "denied")
        raise AssertionError("unexpected mkdir")

    original = Path.mkdir

    def selective(self: Path, *args: object, **kwargs: object) -> None:
        if self.parent.name == ".staging":
            deny(self)
        original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "mkdir", selective)
    metadata, data = describe()

    with pytest.raises(StorageError):
        storage.save(metadata, io.BytesIO(data))

    assert_nothing_left(root)
    assert not storage._active


@pytest.mark.parametrize("change", ["size", "hash", "short"])
def test_content_that_differs_from_its_description_is_not_stored(
    storage: LocalDocumentStorage, root: Path, change: str
) -> None:
    metadata, data = describe()
    if change == "size":
        source = io.BytesIO(data + b"extra")
    elif change == "hash":
        source = io.BytesIO(b"X" + data[1:])
    else:
        source = io.BytesIO(data[:-1])

    with pytest.raises(StorageIntegrityError):
        storage.save(metadata, source)

    assert_nothing_left(root)


# --- collisions and concurrency ---------------------------------------------


def test_existing_document_is_never_overwritten(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe()
    storage.save(metadata, io.BytesIO(data))
    other = metadata.model_copy(update={"filename": "other.pdf"})
    before = read_stored(root, metadata)

    with pytest.raises(DocumentAlreadyStoredError):
        storage.save(other, io.BytesIO(data))

    assert read_stored(root, metadata) == before
    assert committed(root) == [str(metadata.document_id)]
    assert staging_entries(root) == []


def test_failure_after_a_collision_leaves_the_committed_document(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata, data = describe()
    storage.save(metadata, io.BytesIO(data))
    before = read_stored(root, metadata)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(local_module, "_fsync_file", fail)
    with pytest.raises(StorageError):
        storage.save(metadata, io.BytesIO(data))

    assert read_stored(root, metadata) == before


def test_concurrent_publication_of_one_identifier_has_one_winner(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe()
    contenders = 8
    barrier = threading.Barrier(contenders)
    outcomes: list[str] = []

    def contend(index: int) -> None:
        variant = metadata.model_copy(update={"filename": f"{index}.pdf"})
        barrier.wait()
        try:
            storage.save(variant, io.BytesIO(data))
            outcomes.append(f"ok:{index}")
        except DocumentAlreadyStoredError:
            outcomes.append("collision")

    threads = [threading.Thread(target=contend, args=(i,)) for i in range(contenders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    winners = [o for o in outcomes if o.startswith("ok")]
    assert len(winners) == 1
    assert outcomes.count("collision") == contenders - 1
    stored = read_stored(root, metadata)
    assert stored[0] == data
    assert stored[1]["filename"] == f"{winners[0].split(':')[1]}.pdf"
    assert committed(root) == [str(metadata.document_id)]
    assert staging_entries(root) == []


def test_many_independent_saves_run_concurrently(
    storage: LocalDocumentStorage, root: Path
) -> None:
    items = [describe() if i % 2 else describe_docx() for i in range(12)]
    errors: list[BaseException] = []

    def save(metadata: DocumentMetadata, data: bytes) -> None:
        try:
            storage.save(metadata, io.BytesIO(data))
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=save, args=item) for item in items]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    assert committed(root) == sorted(str(m.document_id) for m, _ in items)
    for metadata, data in items:
        assert read_stored(root, metadata)[0] == data
    assert staging_entries(root) == []


# --- initialization ----------------------------------------------------------


def test_initialize_creates_root_and_is_idempotent(root: Path) -> None:
    storage = LocalDocumentStorage(root)
    storage.initialize()
    storage.initialize()
    assert staging_entries(root) == []


def test_initialize_fails_when_root_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_bytes(b"x")
    with pytest.raises(StorageInitializationError) as caught:
        LocalDocumentStorage(blocker).initialize()
    assert str(tmp_path) not in str(caught.value)


def test_initialize_fails_when_staging_is_a_file(root: Path) -> None:
    root.mkdir()
    (root / ".staging").write_bytes(b"x")
    with pytest.raises(StorageInitializationError):
        LocalDocumentStorage(root).initialize()


def test_initialize_rejects_a_linked_root(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    make_directory_link(link, target)
    with pytest.raises(StorageInitializationError):
        LocalDocumentStorage(link).initialize()


def test_save_refuses_a_linked_staging_directory(root: Path, tmp_path: Path) -> None:
    root.mkdir()
    target = tmp_path / "elsewhere"
    target.mkdir()
    make_directory_link(root / ".staging", target)
    metadata, data = describe()

    with pytest.raises(StorageError):
        LocalDocumentStorage(root).save(metadata, io.BytesIO(data))

    assert list(target.iterdir()) == []
    assert committed(root) == []


def test_relative_root_is_resolved_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    storage = LocalDocumentStorage(Path("rel/docs"))
    storage.initialize()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    metadata, data = describe()

    storage.save(metadata, io.BytesIO(data))

    assert (tmp_path / "rel" / "docs" / str(metadata.document_id)).is_dir()
    assert list(other.iterdir()) == []


# --- staging recovery --------------------------------------------------------


def make_staging(root: Path, name: str, age: float = OLD) -> Path:
    path = root / ".staging" / name
    path.mkdir()
    (path / "content.pdf").write_bytes(b"partial")
    stamp = time.time() - age
    os.utime(path / "content.pdf", (stamp, stamp))
    os.utime(path, (stamp, stamp))
    return path


NAME_A = "a" * 32 + ".staging"
NAME_B = "b" * 32 + ".staging"


def test_old_staging_is_removed_and_recent_is_kept(
    storage: LocalDocumentStorage, root: Path
) -> None:
    old = make_staging(root, NAME_A)
    fresh = make_staging(root, NAME_B, age=1)

    report = storage.recover_abandoned_staging(max_age_seconds=3600)

    assert (report.removed, report.skipped_recent, report.failed) == (1, 1, 0)
    assert not old.exists()
    assert fresh.exists()


def test_a_recently_modified_file_keeps_an_old_directory(
    storage: LocalDocumentStorage, root: Path
) -> None:
    path = make_staging(root, NAME_A)
    now = time.time()
    os.utime(path / "content.pdf", (now, now))
    os.utime(path, (now - OLD, now - OLD))

    storage.recover_abandoned_staging(max_age_seconds=3600)

    assert path.exists()


def test_recovery_is_idempotent(storage: LocalDocumentStorage, root: Path) -> None:
    make_staging(root, NAME_A)
    first = storage.recover_abandoned_staging(max_age_seconds=3600)
    second = storage.recover_abandoned_staging(max_age_seconds=3600)
    assert first.removed == 1
    assert second.removed == second.failed == 0


def test_recovery_never_touches_committed_documents(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe()
    storage.save(metadata, io.BytesIO(data))
    directory = root / str(metadata.document_id)
    for path in (directory, *directory.iterdir()):
        os.utime(path, (1, 1))

    storage.recover_abandoned_staging(max_age_seconds=1)

    assert read_stored(root, metadata)[0] == data


def test_unrecognized_entries_are_left_alone(
    storage: LocalDocumentStorage, root: Path
) -> None:
    stray = root / ".staging" / "keep-me"
    stray.mkdir()
    (root / ".staging" / "file.txt").write_bytes(b"x")
    os.utime(stray, (1, 1))

    report = storage.recover_abandoned_staging(max_age_seconds=1)

    assert stray.exists() and (root / ".staging" / "file.txt").exists()
    assert report.skipped_unrecognized == 2


def test_active_write_survives_recovery_regardless_of_age(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata, data = describe()
    inside = threading.Event()
    release = threading.Event()
    original = LocalDocumentStorage._write_metadata

    def paused(self: LocalDocumentStorage, path: Path, md: DocumentMetadata) -> None:
        inside.set()
        assert release.wait(5)
        original(self, path, md)

    monkeypatch.setattr(LocalDocumentStorage, "_write_metadata", paused)
    thread = threading.Thread(target=storage.save, args=(metadata, io.BytesIO(data)))
    thread.start()
    assert inside.wait(5)
    (active,) = staging_entries(root)
    for path in (root / ".staging" / active).rglob("*"):
        os.utime(path, (1, 1))
    os.utime(root / ".staging" / active, (1, 1))

    report = storage.recover_abandoned_staging(max_age_seconds=1)
    assert report.removed == 0
    assert (root / ".staging" / active).exists()

    release.set()
    thread.join(5)
    assert read_stored(root, metadata)[0] == data


def test_recovery_does_not_follow_links(
    storage: LocalDocumentStorage, root: Path, tmp_path: Path
) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_bytes(b"keep")
    inner = make_staging(root, NAME_A)
    make_directory_link(inner / "link", victim)
    make_directory_link(root / ".staging" / NAME_B, victim)

    # The link was created just now; look at the directory from the future.
    report = storage.recover_abandoned_staging(1, now=time.time() + OLD)

    assert (victim / "precious.txt").read_bytes() == b"keep"
    assert not inner.exists()
    assert report.skipped_unrecognized == 1


def test_failed_removal_is_reported_not_raised(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_staging(root, NAME_A)

    def fail(path: Path) -> None:
        raise PermissionError(errno.EACCES, "/secret")

    monkeypatch.setattr(local_module, "_remove_tree", fail)

    report = storage.recover_abandoned_staging(max_age_seconds=3600)

    assert (report.removed, report.failed) == (0, 1)


def test_recovery_without_a_staging_directory_is_empty(root: Path) -> None:
    report = LocalDocumentStorage(root).recover_abandoned_staging(60)
    assert report == local_module.StagingRecoveryReport()


# --- delete ------------------------------------------------------------------


def test_delete_removes_only_the_named_document(
    storage: LocalDocumentStorage, root: Path
) -> None:
    first, first_data = describe()
    second, second_data = describe()
    storage.save(first, io.BytesIO(first_data))
    storage.save(second, io.BytesIO(second_data))

    assert storage.delete(first.document_id) is True
    assert storage.delete(first.document_id) is False

    assert committed(root) == [str(second.document_id)]
    assert read_stored(root, second)[0] == second_data
    assert staging_entries(root) == []


def test_delete_requires_a_uuid(storage: LocalDocumentStorage) -> None:
    with pytest.raises(TypeError):
        storage.delete("../../x")  # type: ignore[arg-type]


def test_unsupported_content_type_is_refused(
    storage: LocalDocumentStorage, root: Path
) -> None:
    metadata, data = describe()
    bad = metadata.model_copy(update={"content_type": "text/plain"})
    with pytest.raises(StorageError):
        storage.save(bad, io.BytesIO(data))
    assert_nothing_left(root)


def test_binaryio_source_may_be_any_file_object(
    storage: LocalDocumentStorage, root: Path, tmp_path: Path
) -> None:
    metadata, data = describe()
    path = tmp_path / "upload.bin"
    path.write_bytes(data)
    source: BinaryIO
    with open(path, "rb") as source:
        storage.save(metadata, source)
    assert read_stored(root, metadata)[0] == data


def test_content_metadata_and_directories_are_synchronized_in_order(
    storage: LocalDocumentStorage, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    real_file, real_dir = local_module._fsync_file, local_module._fsync_directory
    real_publish = local_module._publish_directory

    def file_sync(descriptor: int) -> None:
        events.append("file")
        real_file(descriptor)

    def dir_sync(path: Path) -> None:
        events.append("root" if path == storage.root else "staging")
        real_dir(path)

    def publish(source: Path, destination: Path) -> None:
        events.append("publish")
        real_publish(source, destination)

    monkeypatch.setattr(local_module, "_fsync_file", file_sync)
    monkeypatch.setattr(local_module, "_fsync_directory", dir_sync)
    monkeypatch.setattr(local_module, "_publish_directory", publish)
    metadata, data = describe()

    storage.save(metadata, io.BytesIO(data))

    # Content and metadata first, then the staging directory, then publication,
    # and only after that the root that holds the new entry.
    assert events == ["file", "file", "staging", "publish", "root"]
