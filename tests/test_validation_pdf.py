"""Unit tests for PDF signature and structural validation."""

import contextlib
import io
import logging
import tempfile
from typing import Any

import pytest
from pypdf import PageObject, PdfWriter, get_configuration

from app.validation import pdf as pdf_module
from app.validation.errors import DocumentValidationError, ErrorCode
from app.validation.pdf import validate_pdf
from tests.factories import (
    CATALOG,
    PAGE,
    PAGE_TREE,
    build_pdf,
    make_encrypted_pdf,
    make_pdf,
    make_xref_stream_pdf,
    pdf_of_size,
)

MAX_PAGES = 3
VALID = make_pdf()
# AES-256 encryption dictionary with dummy keys: opening it needs a crypto library.
AES_DICTIONARY = (
    b"<< /Filter /Standard /V 5 /R 6 /Length 256 /P -4 "
    b"/CF << /StdCF << /CFM /AESV3 /Length 32 >> >> /StmF /StdCF /StrF /StdCF "
    + b"".join(
        b"/%s <%s> " % (name, b"00" * length)
        for name, length in [
            (b"O", 48),
            (b"U", 48),
            (b"OE", 32),
            (b"UE", 32),
            (b"Perms", 16),
        ]
    )
    + b">>"
)


def rejection(data: bytes, max_pages: int = MAX_PAGES) -> ErrorCode:
    with pytest.raises(DocumentValidationError) as error:
        validate_pdf(io.BytesIO(data), max_pages=max_pages)
    return error.value.code


def incremental_update(data: bytes) -> bytes:
    writer = PdfWriter(io.BytesIO(data), incremental=True)
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "data",
    [
        VALID,
        make_pdf(MAX_PAGES),
        pdf_of_size(1000),
        build_pdf([CATALOG, PAGE_TREE, PAGE]),
        make_xref_stream_pdf(),
        incremental_update(VALID),
        VALID + b"\n" * 100,
    ],
    ids=[
        "one-page",
        "pages-at-limit",
        "padded",
        "hand-built",
        "xref-stream",
        "incremental-update",
        "trailing-newlines",
    ],
)
def test_valid_pdf_is_accepted(data: bytes) -> None:
    validate_pdf(io.BytesIO(data), max_pages=MAX_PAGES)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"this is plain text",
        b"PK\x03\x04 a zip archive",
        b"%PDF-",
        b"%PDF-1.7\n",
        b"%PDF-1.7\n%%EOF\n",
        b"%PDF-1.7\nhello world\n%%EOF\n",
    ],
    ids=["empty", "text", "zip", "prefix", "magic", "magic-eof", "magic-text"],
)
def test_fake_pdf_is_rejected(data: bytes) -> None:
    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize(
    "data",
    [
        b" " + VALID,
        b"\n" + VALID,
        b"\xef\xbb\xbf" + VALID,
        b"GIF89a" + VALID,
        VALID.replace(b"%PDF-", b"%pdf-", 1),
        VALID.replace(b"%PDF-1.", b"%PDF-9.", 1),
        VALID.replace(b"%PDF-1.", b"%PDF-x.", 1),
    ],
    ids=["space", "newline", "bom", "polyglot", "lowercase", "version", "no-version"],
)
def test_signature_must_start_the_file(data: bytes) -> None:
    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


MALFORMED = {
    "half": VALID[: len(VALID) // 2],
    "cut-before-startxref": VALID[: VALID.rindex(b"startxref")],
    "no-end-marker": VALID.replace(b"%%EOF", b""),
    "data-after-end-marker": VALID + b"x" * 2000,
    "wrong-startxref": VALID[: VALID.rindex(b"startxref")] + b"startxref\n5\n%%EOF\n",
    "shifted-offsets": VALID.replace(b"\n", b"\n%shift\n", 1),
    "no-root": build_pdf([CATALOG, PAGE_TREE, PAGE], trailer=b"/Roof 1 0 R"),
    "no-page-tree": build_pdf([b"<< /Type /Catalog >>"]),
    "missing-page-object": build_pdf([CATALOG, PAGE_TREE]),
    "cyclic-page-tree": build_pdf(
        [CATALOG, b"<< /Type /Pages /Kids [2 0 R] /Count 1 >>"]
    ),
    "deeply-nested-array": build_pdf(
        [CATALOG, PAGE_TREE, b"<< /Type /Page /X " + b"[" * 5000 + b"]" * 5000 + b" >>"]
    ),
    "bad-encrypt-entry": build_pdf(
        [CATALOG, PAGE_TREE, PAGE], trailer=b"/Root 1 0 R /Encrypt 5"
    ),
}


@pytest.mark.parametrize("name", MALFORMED)
def test_malformed_or_truncated_pdf_is_rejected(name: str) -> None:
    assert rejection(MALFORMED[name]) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize(
    "data",
    [
        make_encrypted_pdf("secret"),
        make_encrypted_pdf(""),
        build_pdf(
            [CATALOG, PAGE_TREE, PAGE, AES_DICTIONARY],
            trailer=b"/Root 1 0 R /Encrypt 4 0 R /ID [<00><00>]",
        ),
    ],
    ids=["password", "empty-password", "aes-256"],
)
def test_encrypted_pdf_is_rejected(data: bytes) -> None:
    assert rejection(data) == ErrorCode.ENCRYPTED_DOCUMENT


def test_certificate_encrypted_pdf_is_rejected_as_invalid() -> None:
    """Public-key security handlers are unsupported by the parser."""
    handler = b"<< /Filter /Adobe.PubSec /V 1 /SubFilter /adbe.pkcs7.s4 >>"
    data = build_pdf(
        [CATALOG, PAGE_TREE, PAGE, handler],
        trailer=b"/Root 1 0 R /Encrypt 4 0 R /ID [<00><00>]",
    )

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_pdf_without_pages_is_rejected() -> None:
    assert rejection(make_pdf(0)) == ErrorCode.INVALID_DOCUMENT


def test_pdf_over_the_page_limit_is_rejected() -> None:
    code = rejection(make_pdf(MAX_PAGES + 1))

    assert code == ErrorCode.PDF_PAGE_LIMIT_EXCEEDED


def test_pages_are_counted_not_taken_from_the_declared_count() -> None:
    tree = b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 1 >>"
    data = build_pdf([CATALOG, tree, PAGE, PAGE])

    assert rejection(data, max_pages=1) == ErrorCode.PDF_PAGE_LIMIT_EXCEEDED


def many_pages(count: int) -> bytes:
    kids = b" ".join(b"%d 0 R" % (number + 3) for number in range(count))
    tree = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (count, kids)
    return build_pdf([CATALOG, tree, *[PAGE] * count])


def test_page_tree_walk_stops_soon_after_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    visited: list[None] = []
    original = PageObject.__init__

    def counting_init(self: PageObject, *args: Any, **kwargs: Any) -> None:
        visited.append(None)
        original(self, *args, **kwargs)

    data = many_pages(2000)
    monkeypatch.setattr(PageObject, "__init__", counting_init)

    assert rejection(data, max_pages=10) == ErrorCode.PDF_PAGE_LIMIT_EXCEEDED
    assert len(visited) <= 10 * 2 + 100


def test_parser_configuration_is_restored() -> None:
    before = get_configuration()

    rejection(many_pages(200), max_pages=1)

    assert get_configuration() is before


@pytest.mark.parametrize(
    "exception", [KeyError, TypeError, ValueError, RecursionError, AssertionError]
)
def test_unexpected_parser_errors_become_invalid_document(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exception: type[Exception],
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise exception("secret document content")

    monkeypatch.setattr(pdf_module, "PdfReader", fail)

    with caplog.at_level(logging.INFO), pytest.raises(DocumentValidationError) as error:
        validate_pdf(io.BytesIO(VALID), max_pages=MAX_PAGES)

    assert error.value.code == ErrorCode.INVALID_DOCUMENT
    assert "secret" not in error.value.detail
    assert exception.__name__ in caplog.text
    assert "secret" not in caplog.text


def test_memory_errors_are_not_reported_as_a_bad_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise MemoryError

    monkeypatch.setattr(pdf_module, "PdfReader", fail)

    with pytest.raises(MemoryError):
        validate_pdf(io.BytesIO(VALID), max_pages=MAX_PAGES)


@pytest.mark.parametrize(
    "data",
    [VALID, b"not a pdf", MALFORMED["half"], make_encrypted_pdf("x"), make_pdf(4)],
    ids=["accepted", "signature", "malformed", "encrypted", "too-many-pages"],
)
@pytest.mark.parametrize("position", [0, 5])
def test_stream_position_is_restored_and_stream_stays_open(
    data: bytes, position: int
) -> None:
    with tempfile.SpooledTemporaryFile(max_size=10) as stream:
        stream.write(data)
        stream.seek(position)

        with contextlib.suppress(DocumentValidationError):
            validate_pdf(stream, max_pages=MAX_PAGES)

        assert stream.tell() == position
        assert not stream.closed


@pytest.mark.parametrize("child", [b"(SECRET-TEXT)", b"[/SECRET-TEXT]"])
def test_document_content_is_not_logged(
    caplog: pytest.LogCaptureFixture, child: bytes
) -> None:
    """pypdf warns about such page tree entries and quotes them."""
    tree = b"<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>"
    data = build_pdf([CATALOG, tree, PAGE, child])

    with caplog.at_level(logging.DEBUG):
        validate_pdf(io.BytesIO(data), max_pages=10)

    assert "SECRET" not in caplog.text
