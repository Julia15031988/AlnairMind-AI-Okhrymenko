"""Unit tests for the PDF and DOCX extractors and the extraction service."""

import hashlib
import io
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.extraction import ExtractionLimits, extract_stored_document
from app.extraction.base import ExtractionError, clean_text
from app.extraction.docx import extract_docx
from app.extraction.pdf import extract_pdf
from app.schemas.extraction import (
    BlockKind,
    ExtractedText,
    ExtractionStatus,
    FailureReason,
)
from app.storage import DocumentNotFoundError, LocalDocumentStorage, StorageError
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from app.validation.docx import DocxLimits
from tests.factories import (
    STRICT,
    make_encrypted_pdf,
    make_pdf,
    make_scanned_pdf,
    make_text_docx,
    make_text_pdf,
    para,
    table,
)
from tests.storage_helpers import describe

LIMITS = ExtractionLimits(
    max_characters=10_000,
    max_pdf_pages=50,
    docx=DocxLimits(
        max_entries=1000,
        max_uncompressed_bytes=10_000_000,
        max_compression_ratio=100,
        max_xml_part_bytes=1_000_000,
    ),
)
UKRAINIAN = "Договір №7: Україна, ґанок, їжак, єдність."


def pdf(data: bytes, limits: ExtractionLimits = LIMITS):  # noqa: ANN201
    return extract_pdf(io.BytesIO(data), limits)


def docx(body: str, limits: ExtractionLimits = LIMITS, **kwargs: object):  # noqa: ANN201
    return extract_docx(io.BytesIO(make_text_docx(body, **kwargs)), limits)  # type: ignore[arg-type]


# --- PDF ----------------------------------------------------------------------


def test_pdf_pages_keep_their_numbers_and_unicode() -> None:
    result = pdf(make_text_pdf([UKRAINIAN, "Second page", "Третя\nсторінка"]))

    assert result.status is ExtractionStatus.SUCCESS
    assert result.page_count == 3
    assert [(b.page, b.text) for b in result.blocks] == [
        (1, UKRAINIAN),
        (2, "Second page"),
        (3, "Третя\nсторінка"),
    ]
    assert all(b.kind is BlockKind.PARAGRAPH for b in result.blocks)


def test_pdf_page_numbers_skip_pages_without_text() -> None:
    result = pdf(make_text_pdf(["", "only here", ""]))
    assert [b.page for b in result.blocks] == [2]
    assert result.page_count == 3


def test_blank_pdf_is_empty() -> None:
    result = pdf(make_pdf(2))
    assert (result.status, result.blocks, result.page_count) == (
        ExtractionStatus.EMPTY,
        [],
        2,
    )


def test_scanned_pdf_requires_ocr() -> None:
    assert pdf(make_scanned_pdf()).status is ExtractionStatus.OCR_REQUIRED


def test_pdf_text_beats_images() -> None:
    # A page with text is never reported as needing OCR.
    assert pdf(make_text_pdf(["text"])).status is ExtractionStatus.SUCCESS


def test_encrypted_pdf_is_unreadable() -> None:
    with pytest.raises(ExtractionError) as caught:
        pdf(make_encrypted_pdf(""))
    assert caught.value.reason is FailureReason.UNREADABLE


def test_pdf_character_limit() -> None:
    small = ExtractionLimits(10, 50, LIMITS.docx)
    with pytest.raises(ExtractionError) as caught:
        pdf(make_text_pdf(["x" * 11]), small)
    assert caught.value.reason is FailureReason.LIMIT_EXCEEDED
    assert pdf(make_text_pdf(["x" * 10]), small).status is ExtractionStatus.SUCCESS


def test_pdf_page_limit() -> None:
    with pytest.raises(ExtractionError) as caught:
        pdf(make_pdf(3), ExtractionLimits(100, 2, LIMITS.docx))
    assert caught.value.reason is FailureReason.LIMIT_EXCEEDED


# --- DOCX ---------------------------------------------------------------------


def test_docx_keeps_order_headings_and_unicode() -> None:
    body = (
        para("Звіт", style="Title")
        + para("Вступ", style="Heading1")
        + para(UKRAINIAN)
        + para("Підрозділ", style="Heading2")
        + para("Outline heading", outline=2)
        + para("Last")
    )

    result = docx(body)

    assert result.status is ExtractionStatus.SUCCESS
    assert [(b.kind.value, b.level, b.text) for b in result.blocks] == [
        ("heading", 1, "Звіт"),
        ("heading", 1, "Вступ"),
        ("paragraph", None, UKRAINIAN),
        ("heading", 2, "Підрозділ"),
        ("heading", 3, "Outline heading"),
        ("paragraph", None, "Last"),
    ]
    assert all(b.page is None for b in result.blocks)
    assert result.page_count is None


def test_docx_table_content_and_position() -> None:
    result = docx(
        para("before") + table([["Назва", "Ціна"], ["Хліб", "30"]]) + para("after")
    )

    assert [b.kind.value for b in result.blocks] == ["paragraph", "table", "paragraph"]
    assert result.blocks[1].rows == [["Назва", "Ціна"], ["Хліб", "30"]]
    assert result.blocks[1].text == "Назва\tЦіна\nХліб\t30"


def test_docx_nested_table_is_flattened_into_its_cell() -> None:
    inner = table([["inner"]])
    cells = f"<w:tc>{para('outer')}{inner}</w:tc><w:tc>{para('b')}</w:tc>"
    outer = f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"

    result = docx(outer)

    assert result.blocks[0].rows == [["outer\ninner", "b"]]

    first_row = f"<w:tr><w:tc>{para('first')}</w:tc></w:tr>"
    second_row = f"<w:tr><w:tc>{para('x')}{table([['deep']])}</w:tc></w:tr>"
    two_rows = docx(f"<w:tbl>{first_row}{second_row}</w:tbl>")
    assert [b.kind.value for b in two_rows.blocks] == ["table"]
    assert two_rows.blocks[0].rows == [["first"], ["x\ndeep"]]


def test_docx_tabs_and_breaks() -> None:
    body = (
        "<w:p><w:pPr><w:tabs><w:tab w:val='left' w:pos='720'/></w:tabs></w:pPr>"
        "<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:r></w:p>"
    )
    assert docx(body).blocks[0].text == "a\tb\nc"


def test_docx_ignores_deleted_text_field_codes_text_boxes_and_fallbacks() -> None:
    body = (
        "<w:p><w:r><w:t>keep</w:t></w:r>"
        "<w:del><w:r><w:delText>deleted</w:delText></w:r></w:del>"
        "<w:r><w:instrText> HYPERLINK 'http://example.invalid' </w:instrText></w:r>"
        "<w:r><w:pict><w:txbxContent><w:p><w:r><w:t>boxed</w:t></w:r></w:p>"
        "</w:txbxContent></w:pict></w:r>"
        "<mc:AlternateContent><mc:Choice><w:r><w:t> choice</w:t></w:r></mc:Choice>"
        "<mc:Fallback><w:r><w:t>fallback</w:t></w:r></mc:Fallback>"
        "</mc:AlternateContent></w:p>"
    )
    ns = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'

    assert docx(body, extra_namespaces=ns).blocks[0].text == "keep choice"


def test_docx_without_text_is_empty() -> None:
    result = docx(para("   ") + "<w:p/>" + table([[""]]))
    assert (result.status, result.blocks) == (ExtractionStatus.EMPTY, [])


def test_docx_strict_namespace_is_supported() -> None:
    result = docx(para("strict"), variant=STRICT)
    assert [b.text for b in result.blocks] == ["strict"]


@pytest.mark.parametrize(
    "document",
    [
        b'<!DOCTYPE d [<!ENTITY e "x">]><w:document xmlns:w="urn:x"/>',
        b'<!DOCTYPE d SYSTEM "http://example.invalid/x.dtd"><d xmlns:w="urn:x"/>',
        b"<not-closed",
        b'<other xmlns:w="urn:x"/>',
    ],
    ids=["entity", "external-dtd", "malformed", "wrong-root"],
)
def test_bad_docx_xml_is_unreadable(document: bytes) -> None:
    from tests.factories import make_docx

    data = make_docx({"word/document.xml": document})
    with pytest.raises((ValueError, SyntaxError, ExtractionError)):
        extract_docx(io.BytesIO(data), LIMITS)


def test_docx_character_limit_counts_tables_too() -> None:
    small = ExtractionLimits(10, 50, LIMITS.docx)
    with pytest.raises(ExtractionError):
        docx(para("x" * 11), small)
    with pytest.raises(ExtractionError):
        docx(table([["x" * 6, "y" * 6]]), small)


def test_docx_xml_part_limit_and_nesting_limit() -> None:
    small_xml = ExtractionLimits(
        10_000, 50, DocxLimits(1000, 10_000_000, 100, max_xml_part_bytes=100)
    )
    with pytest.raises(ExtractionError) as caught:
        docx(para("x" * 200), small_xml)
    assert caught.value.reason is FailureReason.LIMIT_EXCEEDED
    with pytest.raises(ExtractionError):
        docx("<w:sdt>" * 300 + para("deep") + "</w:sdt>" * 300)


def test_clean_text() -> None:
    assert clean_text("a\r\nb\rc\x00d\x07e\tf\ud800") == "a\nb\ncde\tf"
    assert clean_text(UKRAINIAN) == UKRAINIAN


# --- model --------------------------------------------------------------------


def test_result_model_enforces_consistency() -> None:
    base = {"document_id": uuid4(), "content_type": "x", "character_count": 0}
    with pytest.raises(ValidationError):
        ExtractedText(status=ExtractionStatus.SUCCESS, blocks=[], **base)
    with pytest.raises(ValidationError):
        ExtractedText(status=ExtractionStatus.FAILED, blocks=[], **base)
    with pytest.raises(ValidationError):
        ExtractedText(
            status=ExtractionStatus.EMPTY,
            failure_reason=FailureReason.UNREADABLE,
            blocks=[],
            **base,
        )


# --- service ------------------------------------------------------------------


@pytest.fixture
def storage(tmp_path: Path) -> LocalDocumentStorage:
    result = LocalDocumentStorage(tmp_path / "docs")
    result.initialize()
    return result


def store(storage: LocalDocumentStorage, data: bytes, content_type: str):  # noqa: ANN201
    metadata, _ = describe(data, "f", content_type)
    storage.save(metadata, io.BytesIO(data))
    return metadata


def test_service_extracts_from_storage_without_changing_it(
    storage: LocalDocumentStorage,
) -> None:
    data = make_text_pdf([UKRAINIAN])
    metadata = store(storage, data, PDF_MIME_TYPE)
    directory = storage.root / str(metadata.document_id)
    before = {
        p.name: hashlib.sha256(p.read_bytes()).digest() for p in directory.iterdir()
    }

    result = extract_stored_document(storage, metadata.document_id, LIMITS)

    assert result.status is ExtractionStatus.SUCCESS
    assert result.document_id == metadata.document_id
    assert result.content_type == PDF_MIME_TYPE
    assert result.character_count == len(UKRAINIAN)
    after = {
        p.name: hashlib.sha256(p.read_bytes()).digest() for p in directory.iterdir()
    }
    assert after == before


def test_service_docx(storage: LocalDocumentStorage) -> None:
    metadata = store(storage, make_text_docx(para(UKRAINIAN)), DOCX_MIME_TYPE)
    result = extract_stored_document(storage, metadata.document_id, LIMITS)
    assert [b.text for b in result.blocks] == [UKRAINIAN]


def test_unknown_document(storage: LocalDocumentStorage) -> None:
    with pytest.raises(DocumentNotFoundError):
        extract_stored_document(storage, uuid4(), LIMITS)


def test_stored_garbage_is_a_failed_result_not_an_exception(
    storage: LocalDocumentStorage,
) -> None:
    metadata = store(storage, make_text_pdf(["hello"]), PDF_MIME_TYPE)
    content = storage.root / str(metadata.document_id) / "content.pdf"
    content.write_bytes(b"x" * metadata.size_bytes)  # same size, no PDF

    result = extract_stored_document(storage, metadata.document_id, LIMITS)

    assert result.status is ExtractionStatus.FAILED
    assert result.failure_reason is FailureReason.UNREADABLE
    assert result.blocks == []


def test_limit_failure_is_reported(storage: LocalDocumentStorage) -> None:
    metadata = store(storage, make_text_pdf(["x" * 50]), PDF_MIME_TYPE)
    result = extract_stored_document(
        storage, metadata.document_id, ExtractionLimits(10, 50, LIMITS.docx)
    )
    assert result.failure_reason is FailureReason.LIMIT_EXCEEDED


def test_stream_is_closed_after_extraction(
    storage: LocalDocumentStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = store(storage, make_text_pdf(["a"]), PDF_MIME_TYPE)
    opened = []
    real = storage.open_content

    def spy(document_id):  # noqa: ANN001, ANN202
        result = real(document_id)
        opened.append(result[1])
        return result

    monkeypatch.setattr(storage, "open_content", spy)
    extract_stored_document(storage, metadata.document_id, LIMITS)
    assert opened and opened[0].closed


@pytest.mark.parametrize("damage", ["metadata", "size", "mismatch", "link"])
def test_damaged_storage_entries_are_storage_errors(
    storage: LocalDocumentStorage, damage: str
) -> None:
    metadata = store(storage, make_text_pdf(["a"]), PDF_MIME_TYPE)
    directory = storage.root / str(metadata.document_id)
    if damage == "metadata":
        (directory / "metadata.json").write_bytes(b"{not json")
    elif damage == "size":
        (directory / "content.pdf").write_bytes(b"short")
    elif damage == "mismatch":
        other = metadata.model_copy(update={"document_id": uuid4()})
        (directory / "metadata.json").write_text(other.model_dump_json())
    else:
        (directory / "content.pdf").unlink()
        target = storage.root / "elsewhere.pdf"
        target.write_bytes(make_text_pdf(["a"]))
        try:
            (directory / "content.pdf").symlink_to(target)
        except OSError:
            pytest.skip("cannot create a symbolic link")
    with pytest.raises(StorageError):
        extract_stored_document(storage, metadata.document_id, LIMITS)
