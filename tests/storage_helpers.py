"""Helpers shared by the storage tests."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.schemas.documents import DocumentMetadata
from app.services.documents import describe_document
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_docx, make_pdf


def describe(
    content: bytes | None = None,
    filename: str = "a.pdf",
    content_type: str = PDF_MIME_TYPE,
) -> tuple[DocumentMetadata, bytes]:
    data = make_pdf() if content is None else content
    metadata = describe_document(
        io.BytesIO(data), filename=filename, content_type=content_type
    )
    return metadata, data


def describe_docx(filename: str = "a.docx") -> tuple[DocumentMetadata, bytes]:
    return describe(make_docx(), filename, DOCX_MIME_TYPE)


def committed(root: Path) -> list[str]:
    """Names of all committed document directories under ``root``."""
    return sorted(p.name for p in root.iterdir() if p.name != ".staging")


def staging_entries(root: Path) -> list[str]:
    return sorted(p.name for p in (root / ".staging").iterdir())


def read_stored(root: Path, metadata: DocumentMetadata) -> tuple[bytes, dict[str, Any]]:
    directory = root / str(metadata.document_id)
    extension = "pdf" if metadata.content_type == PDF_MIME_TYPE else "docx"
    stored = (directory / f"content.{extension}").read_bytes()
    stored_metadata = json.loads((directory / "metadata.json").read_bytes())
    return stored, stored_metadata


def make_directory_link(link: Path, target: Path) -> None:
    """Create a symlink (POSIX) or junction (Windows), or skip the test."""
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            pytest.skip("cannot create a junction")
    else:
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError:
            pytest.skip("cannot create a symbolic link")


assert sys.version_info >= (3, 12)
