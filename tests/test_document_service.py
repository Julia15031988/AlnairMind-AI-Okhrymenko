"""Unit tests for document identity, hashing and the metadata model."""

import hashlib
import io
import uuid
from datetime import UTC, datetime, timedelta, timezone
from tempfile import SpooledTemporaryFile
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.documents import DocumentMetadata
from app.services.documents import (
    HASH_CHUNK_SIZE,
    describe_document,
    hash_stream,
    process_document,
)
from app.validation.errors import DocumentValidationError, ErrorCode

PDF = "application/pdf"
# Published SHA-256 test vectors (FIPS 180-2).
ABC_DIGEST = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
MILLION_A_DIGEST = "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"


def describe(content: bytes, filename: str = "a.pdf") -> DocumentMetadata:
    return describe_document(io.BytesIO(content), filename=filename, content_type=PDF)


@pytest.mark.parametrize(
    ("content", "digest"),
    [(b"abc", ABC_DIGEST), (b"a" * 1_000_000, MILLION_A_DIGEST)],
    ids=["abc", "million-a"],
)
def test_hash_matches_published_vectors(content: bytes, digest: str) -> None:
    assert hash_stream(io.BytesIO(content)) == (digest, len(content))


@pytest.mark.parametrize(
    "size", [1, HASH_CHUNK_SIZE - 1, HASH_CHUNK_SIZE, HASH_CHUNK_SIZE * 3 + 7]
)
def test_stream_is_read_in_bounded_chunks(size: int) -> None:
    requested: list[int | None] = []

    class Recording(io.BytesIO):
        def read(self, amount: int | None = -1, /) -> bytes:
            requested.append(amount)
            return super().read(amount)

    content = bytes(range(256)) * (size // 256 + 1)
    content = content[:size]

    result = hash_stream(Recording(content))

    assert result == (hashlib.sha256(content).hexdigest(), size)
    assert set(requested) == {HASH_CHUNK_SIZE}
    assert len(requested) == -(-size // HASH_CHUNK_SIZE) + 1


@pytest.mark.parametrize("position", [0, 2, 100])
def test_whole_file_is_hashed_and_position_restored(position: int) -> None:
    with SpooledTemporaryFile(max_size=1) as stream:
        stream.write(b"abc")
        stream.seek(position)

        assert hash_stream(stream) == (ABC_DIGEST, 3)
        assert stream.tell() == position
        assert not stream.closed


def test_position_is_restored_when_reading_fails() -> None:
    class Failing(io.BytesIO):
        def read(self, amount: int | None = -1, /) -> bytes:
            raise OSError("disk")

    stream = Failing(b"abc")
    stream.seek(2)

    with pytest.raises(OSError):
        hash_stream(stream)

    assert stream.tell() == 2


def test_identity_is_a_new_random_uuid_each_time() -> None:
    results = [describe(b"same") for _ in range(100)]

    ids = {result.document_id for result in results}
    assert len(ids) == 100
    assert {value.version for value in ids} == {4}
    assert {value.variant for value in ids} == {uuid.RFC_4122}
    assert len({result.sha256 for result in results}) == 1


def test_identity_does_not_depend_on_name_or_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = uuid.UUID("12345678-1234-4234-8234-123456789abc")
    monkeypatch.setattr(uuid, "uuid4", lambda: fixed)

    assert describe(b"one", "a.pdf").document_id == fixed
    assert describe(b"two", "b.pdf").document_id == fixed


def test_digest_depends_on_content_only() -> None:
    assert describe(b"one", "a.pdf").sha256 == describe(b"one", "Інший.pdf").sha256
    assert describe(b"one").sha256 != describe(b"two").sha256


def test_metadata_describes_the_given_file() -> None:
    before = datetime.now(UTC)
    result = describe(b"abc", "Звіт.pdf")
    after = datetime.now(UTC)

    assert (result.filename, result.content_type) == ("Звіт.pdf", PDF)
    assert (result.size_bytes, result.sha256) == (3, ABC_DIGEST)
    assert result.created_at.utcoffset() == timedelta(0)
    assert before <= result.created_at <= after


def test_rejected_document_is_not_hashed() -> None:
    def reject() -> None:
        raise DocumentValidationError(ErrorCode.INVALID_DOCUMENT, "no")

    class Untouchable(io.BytesIO):
        def read(self, amount: int | None = -1, /) -> bytes:
            raise AssertionError("hashed a rejected document")

    with pytest.raises(DocumentValidationError):
        process_document(
            Untouchable(b"x"), validate=reject, filename="a.pdf", content_type=PDF
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("document_id", uuid.uuid1()),
        ("size_bytes", 0),
        ("sha256", ABC_DIGEST.upper()),
        ("sha256", ABC_DIGEST[:-1]),
        ("sha256", ABC_DIGEST + "0"),
        ("created_at", datetime(2026, 1, 1)),
        ("created_at", datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2)))),
        ("path", "/tmp/a.pdf"),
    ],
)
def test_model_rejects_values_outside_the_contract(field: str, value: Any) -> None:
    data = describe(b"abc").model_dump() | {field: value}

    with pytest.raises(ValidationError):
        DocumentMetadata.model_validate(data)
