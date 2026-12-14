"""Temporary files created by multipart parsing must not outlive the request.

The parser is forced to roll uploads over to disk almost immediately, and the
system temporary directory is redirected to an empty test directory. On Linux
rolled-over files are unlinked at once, so the ``closed`` and weak reference
assertions are what carry the guarantee there.
"""

import tempfile
import weakref
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from starlette import formparsers
from starlette.types import Message

from app.validation.common import DOCX_MIME_TYPE
from tests.factories import make_docx, make_encrypted_pdf, pdf_of_size
from tests.helpers import (
    PART_HEAD,
    PART_TAIL,
    AsgiResult,
    body_message,
    call_upload,
    raw_body,
    raw_part,
)

DATA = PART_HEAD + b"x" * 600
COMPLETE = PART_HEAD + pdf_of_size(600) + PART_TAIL
# Two of these still fit within the small request-body limit.
SMALL = b"x" * 300
_DOCX = 'name="file"; filename="a.docx"'
DOCX_PART = raw_part(_DOCX, DOCX_MIME_TYPE, make_docx())
BAD_DOCX_PART = raw_part(_DOCX, DOCX_MIME_TYPE, SMALL)


class TrackedFile(tempfile.SpooledTemporaryFile):  # type: ignore[type-arg]
    instances: list[weakref.ref["TrackedFile"]] = []
    kept: list["TrackedFile"] = []
    keep_alive = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        type(self).instances.append(weakref.ref(self))
        if type(self).keep_alive:
            type(self).kept.append(self)


@pytest.fixture(autouse=True)
def temporary_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    directory = tmp_path / "spool"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", TrackedFile)
    monkeypatch.setattr(formparsers.MultiPartParser, "spool_max_size", 10)
    monkeypatch.setattr(TrackedFile, "instances", [])
    monkeypatch.setattr(TrackedFile, "kept", [])
    return directory


SCENARIOS: dict[str, tuple[list[Message], bool, int | None]] = {
    "accepted": ([body_message(COMPLETE, more=False)], False, 200),
    "document-too-large": (
        [body_message(PART_HEAD + b"x" * 1001 + PART_TAIL, more=False)],
        False,
        413,
    ),
    "body-too-large": (
        [body_message(DATA, more=True), body_message(b"x" * 2000, more=False)],
        False,
        413,
    ),
    "client-disconnect": (
        [body_message(DATA, more=True), {"type": "http.disconnect"}],
        False,
        400,
    ),
    "cancelled": ([body_message(DATA, more=True)], True, None),
    "rejected-filename": (
        [
            body_message(
                raw_body(raw_part('name="file"; filename="../a.pdf"', data=SMALL)),
                more=False,
            )
        ],
        False,
        422,
    ),
    "duplicate-file-parts": (
        [
            body_message(
                raw_body(raw_part(data=SMALL), raw_part(data=SMALL)), more=False
            )
        ],
        False,
        422,
    ),
    "unexpected-file-field": (
        [
            body_message(
                raw_body(
                    raw_part('name="other"; filename="b.pdf"', data=SMALL),
                    raw_part(data=SMALL),
                ),
                more=False,
            )
        ],
        False,
        422,
    ),
    "invalid-pdf": ([body_message(DATA + PART_TAIL, more=False)], False, 422),
    "encrypted-pdf": (
        [
            body_message(
                PART_HEAD + make_encrypted_pdf("secret") + PART_TAIL, more=False
            )
        ],
        False,
        422,
    ),
    "accepted-docx": (
        [body_message(raw_body(DOCX_PART), more=False)],
        False,
        200,
    ),
    "invalid-docx": ([body_message(raw_body(BAD_DOCX_PART), more=False)], False, 422),
    "malformed": (
        [
            body_message(DATA, more=True),
            body_message(b"\r\n--test-boundary\r\nbad\r\n\r\n", more=False),
        ],
        False,
        400,
    ),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_temporary_file_is_closed_and_removed(
    small_app: FastAPI, temporary_directory: Path, scenario: str
) -> None:
    messages, cancel, status = SCENARIOS[scenario]

    result: AsgiResult = call_upload(small_app, messages, cancel_when_idle=cancel)

    assert result.status == status
    assert TrackedFile.kept, "no temporary file was created"
    assert len(TrackedFile.kept) == len(TrackedFile.instances)
    assert all(file._rolled and file.closed for file in TrackedFile.kept)
    assert list(temporary_directory.iterdir()) == []


def test_truncated_upload_is_released_without_an_explicit_close(
    small_app: FastAPI, temporary_directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Known limitation of the Starlette parser.

    A body that ends inside a file part is rejected, but the parser does not call
    ``close()`` on that part's file. CPython frees it through reference counting
    when the parser goes out of scope.
    """
    monkeypatch.setattr(TrackedFile, "keep_alive", False)

    result = call_upload(small_app, [body_message(DATA, more=False)])

    assert result.status == 422
    assert TrackedFile.instances, "no temporary file was created"
    assert all(reference() is None for reference in TrackedFile.instances)
    assert list(temporary_directory.iterdir()) == []
