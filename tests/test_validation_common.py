"""Unit tests for the format-independent validation rules."""

import pytest

from app.validation.common import (
    DOCX_MIME_TYPE,
    PDF_MIME_TYPE,
    DocumentMetadata,
    validate_document,
    validate_form_fields,
)
from app.validation.errors import DocumentValidationError, ErrorCode

MAX_SIZE = 100


def validate(
    filename: str | None = "a.pdf",
    content_type: str | None = PDF_MIME_TYPE,
    size: int | None = 10,
    content_disposition: str = 'form-data; name="file"; filename="a.pdf"',
) -> DocumentMetadata:
    return validate_document(
        filename=filename,
        content_disposition=content_disposition,
        content_type=content_type,
        size=size,
        max_size=MAX_SIZE,
    )


def rejection_code(**kwargs: object) -> ErrorCode:
    with pytest.raises(DocumentValidationError) as error:
        validate(**kwargs)  # type: ignore[arg-type]
    return error.value.code


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("report.pdf", PDF_MIME_TYPE),
        ("report.docx", DOCX_MIME_TYPE),
        ("REPORT.PDF", PDF_MIME_TYPE),
        ("Report.DocX", DOCX_MIME_TYPE),
        ("Звіт за рік (фінальний).pdf", PDF_MIME_TYPE),
        ("Їжак і ґанок’.docx", DOCX_MIME_TYPE),
        ("报告.pdf", PDF_MIME_TYPE),
        ("archive.tar.pdf", PDF_MIME_TYPE),
        ("two..dots.pdf", PDF_MIME_TYPE),
        ("..leading.pdf", PDF_MIME_TYPE),
        ('quote"d.pdf', PDF_MIME_TYPE),
        ("percent%2F%00.pdf", PDF_MIME_TYPE),
        ("x" * 251 + ".pdf", PDF_MIME_TYPE),
        ("ї" * 251 + ".pdf", PDF_MIME_TYPE),
    ],
)
def test_valid_metadata_is_returned_unchanged(filename: str, content_type: str) -> None:
    result = validate(filename, content_type)

    assert result == DocumentMetadata(filename, content_type, 10)


@pytest.mark.parametrize(
    "filename",
    [
        None,
        "",
        "   ",
        "\t\n",
        "\u3000",
        "x" * 252 + ".pdf",
        "../a.pdf",
        "..\\a.pdf",
        "/etc/a.pdf",
        "dir/a.pdf",
        "dir\\a.pdf",
        "C:\\dir\\a.pdf",
        "C:a.pdf",
        "\\\\host\\share\\a.pdf",
        "a\x00.pdf",
        "a\n.pdf",
        "a\x1b.pdf",
        "a\x7f.pdf",
        "a\x85.pdf",
        ".",
        "..",
        ".pdf",
        "..pdf",
        " .docx",
    ],
)
def test_invalid_filename_is_rejected(filename: str | None) -> None:
    assert rejection_code(filename=filename) == ErrorCode.INVALID_FILENAME


@pytest.mark.parametrize(
    "header",
    [
        'form-data; name="file"; filename="C:\\dir\\a.pdf"',
        'form-data; name="file"; filename="\\\\\\\\host\\\\a.pdf"',
        'form-data; name="file"; filename="a.pdf\\\\"',
    ],
)
def test_path_hidden_by_the_parser_is_rejected(header: str) -> None:
    code = rejection_code(filename="a.pdf", content_disposition=header)

    assert code == ErrorCode.INVALID_FILENAME


@pytest.mark.parametrize(
    "filename",
    ["a.txt", "a.doc", "a.docm", "a.pdf.exe", "report", "a.", "a.pdf ", "a.pdf."],
)
def test_unsupported_extension_is_rejected(filename: str) -> None:
    assert rejection_code(filename=filename) == ErrorCode.UNSUPPORTED_MEDIA_TYPE


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "",
        "text/plain",
        "application/octet-stream",
        "Application/PDF",
        "application/pdf; charset=binary",
    ],
)
def test_unsupported_mime_type_is_rejected(content_type: str | None) -> None:
    code = rejection_code(content_type=content_type)

    assert code == ErrorCode.UNSUPPORTED_MEDIA_TYPE


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [("a.pdf", DOCX_MIME_TYPE), ("a.docx", PDF_MIME_TYPE)],
)
def test_extension_and_mime_type_must_match(filename: str, content_type: str) -> None:
    code = rejection_code(filename=filename, content_type=content_type)

    assert code == ErrorCode.TYPE_MISMATCH


@pytest.mark.parametrize(
    ("size", "code"),
    [
        (0, ErrorCode.EMPTY_FILE),
        (MAX_SIZE + 1, ErrorCode.PAYLOAD_TOO_LARGE),
        (None, ErrorCode.PAYLOAD_TOO_LARGE),
    ],
)
def test_size_is_checked(size: int | None, code: ErrorCode) -> None:
    assert rejection_code(size=size) == code


def test_single_file_field_is_accepted() -> None:
    validate_form_fields(["file"])


@pytest.mark.parametrize(
    "fields",
    [[], ["other"], ["file", "file"], ["file", "other"], ["other", "file"], ["File"]],
)
def test_unexpected_parts_are_rejected(fields: list[str]) -> None:
    with pytest.raises(DocumentValidationError) as error:
        validate_form_fields(fields)

    assert error.value.code == ErrorCode.UNEXPECTED_PARTS
