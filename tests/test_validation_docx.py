"""Unit tests for DOCX archive and package validation."""

import contextlib
import io
import logging
import stat
import struct
import zipfile
import zlib
from typing import Any

import pytest

from app.validation import docx
from app.validation.docx import RATIO_CHECK_THRESHOLD, DocxLimits, validate_docx
from app.validation.errors import DocumentValidationError, ErrorCode
from tests.factories import (
    MAIN_CONTENT_TYPE,
    STRICT,
    TRANSITIONAL,
    docx_parts,
    make_docx,
    make_ole,
    make_raw_zip,
    make_zip,
    patch_entry,
)

MIB = 1024 * 1024
TYPES = "[Content_Types].xml"
RELS = "_rels/.rels"
DOCUMENT = "word/document.xml"


def limits(**overrides: int) -> DocxLimits:
    values = {
        "max_entries": 1000,
        "max_uncompressed_bytes": 100 * MIB,
        "max_compression_ratio": 100,
        "max_xml_part_bytes": 20 * MIB,
    }
    return DocxLimits(**(values | overrides))


def rejection(data: bytes, **overrides: int) -> ErrorCode:
    with pytest.raises(DocumentValidationError) as caught:
        validate_docx(io.BytesIO(data), limits=limits(**overrides))
    return caught.value.code


def accept(data: bytes, **overrides: int) -> None:
    validate_docx(io.BytesIO(data), limits=limits(**overrides))


def changed(part: str, old: str, new: str) -> bytes:
    content = docx_parts()[part]
    assert old.encode() in content
    return make_docx({part: content.replace(old.encode(), new.encode())})


def with_entry(entry: str | zipfile.ZipInfo, content: bytes = b"x") -> bytes:
    return make_zip([*docx_parts().items(), (entry, content)])


@pytest.mark.parametrize("variant", [TRANSITIONAL, STRICT], ids=["trans", "strict"])
@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_minimal_docx_is_accepted(variant: tuple[str, str], compression: int) -> None:
    accept(make_docx(variant=variant, compression=compression))


def test_docx_with_additional_parts_is_accepted() -> None:
    directory = zipfile.ZipInfo("word/media/")
    directory.external_attr = (stat.S_IFDIR | 0o755) << 16
    regular = zipfile.ZipInfo("word/styles.xml")
    regular.external_attr = (stat.S_IFREG | 0o644) << 16
    entries = [
        *docx_parts().items(),
        (directory, b""),
        (regular, b"<styles/>"),
        ("word/media/image1.png", bytes(range(256)) * 10),
        ("docProps/Назва.xml", b"<p/>"),
    ]

    accept(make_zip(entries))


def test_archive_with_data_descriptors_is_accepted() -> None:
    """Writers that cannot seek put sizes after each entry's data."""

    class Unseekable(io.RawIOBase):
        def __init__(self) -> None:
            self.content = bytearray()

        def writable(self) -> bool:
            return True

        def write(self, data: Any) -> int:
            self.content += data
            return len(data)

    output = Unseekable()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in docx_parts().items():
            archive.writestr(name, content)

    accept(bytes(output.content))


@pytest.mark.parametrize(
    "data",
    [
        b"plain text with a DOCX name",
        b"PK\x05\x06" + bytes(18),
        b"PK\x03\x04",
        b"PK\x03\x04" + b"junk" * 100,
        make_docx()[:-1],
        make_docx()[:200],
        make_docx() + b"trailing",
        b"leading" + make_docx(),
        b"PK\x03\x04" + make_docx(),
    ],
    ids=[
        "text",
        "empty-zip",
        "magic",
        "magic-junk",
        "cut-end",
        "truncated",
        "trailing",
        "leading",
        "magic-prefix",
    ],
)
def test_broken_or_fake_archive_is_rejected(data: bytes) -> None:
    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_archive_comment_is_rejected() -> None:
    buffer = io.BytesIO(make_docx())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.comment = b"note"

    assert rejection(buffer.getvalue()) == ErrorCode.INVALID_DOCUMENT


def test_data_hidden_between_entries_is_rejected() -> None:
    data = bytearray(make_docx())
    # Insert bytes before the central directory and keep the end record valid.
    end = len(data) - 22
    offset = int.from_bytes(data[end + 16 : end + 20], "little")
    data[end + 16 : end + 20] = (offset + 8).to_bytes(4, "little")
    data[offset:offset] = b"hidden!!"

    assert rejection(bytes(data)) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize("missing", [TYPES, RELS, DOCUMENT])
def test_missing_required_part_is_rejected(missing: str) -> None:
    parts = docx_parts()
    del parts[missing]

    assert rejection(make_zip(list(parts.items()))) == ErrorCode.INVALID_DOCUMENT


def test_required_part_names_are_exact() -> None:
    parts = docx_parts()
    parts["Word/Document.xml"] = parts.pop(DOCUMENT)

    assert rejection(make_zip(list(parts.items()))) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("part", [TYPES, RELS, DOCUMENT])
@pytest.mark.parametrize(
    "content",
    [b"", b"not xml", b"<open>", b"<a/><b/>", b"<a></b>"],
    ids=["empty", "text", "unclosed", "two-roots", "mismatch"],
)
def test_malformed_xml_is_rejected(part: str, content: bytes) -> None:
    assert rejection(make_docx({part: content})) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("part", [TYPES, RELS, DOCUMENT])
@pytest.mark.parametrize(
    "doctype",
    [
        "<!DOCTYPE r>",
        '<!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>',
        '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
        '<!DOCTYPE r SYSTEM "http://example.invalid/x.dtd">',
    ],
    ids=["bare", "expansion", "external-entity", "external-dtd"],
)
def test_dtd_and_entities_are_rejected(part: str, doctype: str) -> None:
    content = docx_parts()[part]
    start = content.find(b"?>") + 2 if content.startswith(b"<?xml") else 0
    data = make_docx({part: content[:start] + doctype.encode() + content[start:]})

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize(
    ("part", "old", "new"),
    [
        (TYPES, "package/2006/content-types", "package/2006/other"),
        (TYPES, "Types", "Kinds"),
        (TYPES, MAIN_CONTENT_TYPE, "application/xml"),
        (TYPES, "/word/document.xml", "/word/other.xml"),
        (TYPES, "<Override", "<Ignored"),
        (RELS, "package/2006/relationships", "package/2006/other"),
        (RELS, "Relationships", "Relations"),
        (RELS, '/officeDocument"', '/styles"'),
        (RELS, 'Target="word/document.xml"', 'Target="word/other.xml"'),
        (RELS, 'Target="word/document.xml"', 'Target="http://example.invalid/d"'),
        (RELS, "Target=", 'TargetMode="External" Target='),
        (DOCUMENT, "wordprocessingml/2006/main", "wordprocessingml/2006/other"),
        (DOCUMENT, "w:document", "w:other"),
        (DOCUMENT, "w:body", "w:notbody"),
        (DOCUMENT, "</w:body>", "</w:body><w:body/>"),
    ],
)
def test_wrong_package_structure_is_rejected(part: str, old: str, new: str) -> None:
    assert rejection(changed(part, old, new)) == ErrorCode.INVALID_DOCUMENT


def test_two_main_document_relationships_are_rejected() -> None:
    content = docx_parts()[RELS].decode()
    relationship = content[content.index("<Relationship ") : content.index("</Rel")]
    data = changed(RELS, relationship, relationship * 2)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_strict_relationship_requires_the_strict_namespace() -> None:
    data = make_docx({DOCUMENT: docx_parts(TRANSITIONAL)[DOCUMENT]}, variant=STRICT)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_absolute_relationship_target_is_accepted() -> None:
    accept(changed(RELS, 'Target="word', 'Target="/word'))


@pytest.mark.parametrize("name", [DOCUMENT, "WORD/document.XML"], ids=["same", "case"])
def test_duplicate_entry_names_are_rejected(name: str) -> None:
    assert rejection(with_entry(name)) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "word/../../evil",
        "word/..",
        "./word/x",
        "word//x",
        "/etc/passwd",
        "C:/Windows/x",
        "c:evil",
        "word/a\nb",
        "word/a\x7fb",
    ],
)
def test_unsafe_entry_names_are_rejected(name: str) -> None:
    assert rejection(with_entry(name)) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize("character", [b"\\", b"\x00"], ids=["backslash", "nul"])
def test_names_that_zipfile_rewrites_are_rejected(character: bytes) -> None:
    # zipfile would change these while writing, so patch the stored bytes.
    data = with_entry("word/aQb").replace(b"word/aQb", b"word/a" + character + b"b")

    assert rejection(data) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize(
    "kind", [stat.S_IFLNK, stat.S_IFCHR, stat.S_IFIFO, stat.S_IFSOCK]
)
def test_special_entry_types_are_rejected(kind: int) -> None:
    entry = zipfile.ZipInfo("word/link")
    entry.external_attr = (kind | 0o644) << 16

    assert rejection(with_entry(entry)) == ErrorCode.UNSAFE_ARCHIVE


def test_directory_entry_with_content_is_rejected() -> None:
    assert rejection(with_entry("word/folder/")) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize("flags", [0x1, 0x41])
def test_encrypted_entry_is_rejected(flags: int) -> None:
    data = patch_entry(make_docx(), DOCUMENT, flags=flags)

    assert rejection(data) == ErrorCode.ENCRYPTED_DOCUMENT


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_unsupported_compression_is_rejected(compression: int) -> None:
    assert rejection(make_docx(compression=compression)) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize(
    "fields",
    [{"method": 0}, {"flags": 1}, {"crc": 1}, {"file_size": 1}],
    ids=["method", "flags", "crc", "size"],
)
def test_local_header_must_agree_with_the_directory(fields: dict[str, int]) -> None:
    data = patch_entry(make_docx(), DOCUMENT, central=False, **fields)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_crc_corruption_is_rejected() -> None:
    data = make_docx(compression=zipfile.ZIP_STORED)

    assert rejection(data.replace(b"Hello", b"Hellp")) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("declared", [10, 100_000], ids=["understated", "overstated"])
def test_declared_size_must_match_the_data(declared: int) -> None:
    content = b"a" * 5000
    data = make_docx({"word/extra.bin": content})
    # A checksum that matches the truncated data defeats the CRC check alone.
    crc = zlib.crc32(content[:declared])
    data = patch_entry(data, "word/extra.bin", file_size=declared, crc=crc)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


def test_actual_size_is_limited_even_when_the_declaration_is_small() -> None:
    data = make_docx({"word/extra.bin": bytes(3 * MIB)})
    data = patch_entry(data, "word/extra.bin", file_size=10)

    assert rejection(data) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED


def test_entry_count_limit() -> None:
    accept(make_docx(), max_entries=3)
    assert rejection(make_docx(), max_entries=2) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED


def test_oversized_directory_is_rejected_before_it_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = make_zip([(f"{number:0200d}", b"") for number in range(100)])

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("zipfile must not read this directory")

    monkeypatch.setattr(docx.zipfile, "ZipFile", fail)

    assert rejection(data, max_entries=2) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED


def test_total_uncompressed_size_limit() -> None:
    total = sum(map(len, docx_parts().values()))

    accept(make_docx(), max_uncompressed_bytes=total)
    assert (
        rejection(make_docx(), max_uncompressed_bytes=total - 1)
        == ErrorCode.ARCHIVE_LIMIT_EXCEEDED
    )


@pytest.mark.parametrize("name", ["word/extra.xml", "word/_rels/a.RELS"])
def test_xml_part_size_limit(name: str) -> None:
    data = make_docx({name: b"x" * 2000})

    accept(data, max_xml_part_bytes=2000)
    assert rejection(data, max_xml_part_bytes=1999) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED


def test_xml_part_limit_does_not_apply_to_other_parts() -> None:
    accept(make_docx({"word/media/a.png": b"x" * 2000}), max_xml_part_bytes=1000)


def test_compression_ratio_applies_only_to_large_entries() -> None:
    small = make_docx({"word/extra.bin": bytes(RATIO_CHECK_THRESHOLD)})
    large = make_docx({"word/extra.bin": bytes(RATIO_CHECK_THRESHOLD + 1)})

    accept(small)
    assert rejection(large) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED
    accept(large, max_compression_ratio=2000)


def test_deeply_nested_xml_is_rejected() -> None:
    nested = "<w:p>" * 300 + "</w:p>" * 300
    data = changed(DOCUMENT, "<w:p>", nested + "<w:p>")

    assert rejection(data) == ErrorCode.ARCHIVE_LIMIT_EXCEEDED


@pytest.mark.parametrize(
    "name", ["word/vbaProject.bin", "word/VBAPROJECT.BIN", "word/vbaData.xml"]
)
def test_vba_parts_are_rejected(name: str) -> None:
    assert rejection(with_entry(name)) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize(
    "content_type",
    [
        "application/vnd.ms-word.document.macroEnabled.main+xml",
        "application/vnd.ms-word.template.macroEnabledTemplate.main+xml",
        "application/vnd.ms-office.vbaProject",
        "application/vnd.ms-word.vbaData+xml",
    ],
)
def test_macro_content_types_are_rejected(content_type: str) -> None:
    default = f'<Default Extension="dat" ContentType="{content_type}"/></Types>'

    assert rejection(changed(TYPES, "</Types>", default)) == ErrorCode.UNSAFE_ARCHIVE
    assert (
        rejection(changed(TYPES, MAIN_CONTENT_TYPE, content_type))
        == ErrorCode.UNSAFE_ARCHIVE
    )


def test_encrypted_office_container_is_reported_as_encrypted() -> None:
    data = make_ole("EncryptionInfo", "EncryptedPackage")

    assert rejection(data) == ErrorCode.ENCRYPTED_DOCUMENT


@pytest.mark.parametrize(
    "streams",
    [("WordDocument",), ("EncryptionInfo",), ("EncryptedPackage",), ()],
)
def test_other_ole_files_are_invalid_not_encrypted(streams: tuple[str, ...]) -> None:
    assert rejection(make_ole(*streams)) == ErrorCode.INVALID_DOCUMENT


def test_names_in_ole_content_are_not_evidence_of_encryption() -> None:
    text = "EncryptionInfo EncryptedPackage".encode("utf-16-le")

    assert rejection(make_ole("WordDocument") + text) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("exception", [KeyError, RecursionError, zlib.error, OSError])
def test_parser_exceptions_are_reported_as_invalid_without_their_message(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exception: type[Exception],
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise exception("secret document content")

    data = make_docx()
    monkeypatch.setattr(docx.zipfile, "ZipFile", fail)

    with caplog.at_level(logging.INFO), pytest.raises(DocumentValidationError) as error:
        validate_docx(io.BytesIO(data), limits=limits())

    assert error.value.code == ErrorCode.INVALID_DOCUMENT
    assert "secret" not in error.value.detail + caplog.text


def test_memory_error_is_not_reported_as_an_invalid_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise MemoryError

    data = make_docx()
    monkeypatch.setattr(docx.zipfile, "ZipFile", fail)

    with pytest.raises(MemoryError):
        accept(data)


@pytest.mark.parametrize(
    "data",
    [make_docx(), make_docx()[:100], make_ole(), b""],
    ids=["valid", "truncated", "ole", "empty"],
)
@pytest.mark.parametrize("position", [0, 5])
def test_stream_position_is_restored_and_stream_stays_open(
    data: bytes, position: int
) -> None:
    stream = io.BytesIO(data)
    stream.seek(position)

    with contextlib.suppress(DocumentValidationError):
        validate_docx(stream, limits=limits())

    assert stream.tell() == position
    assert not stream.closed


@pytest.mark.parametrize("data", [make_docx(), with_entry("word/vbaProject.bin")])
def test_archive_is_closed_and_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, data: bytes
) -> None:
    opened: list[zipfile.ZipFile] = []

    class Recording(zipfile.ZipFile):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr(docx.zipfile, "ZipFile", Recording)
    monkeypatch.chdir(tmp_path)

    with contextlib.suppress(DocumentValidationError):
        accept(data)

    assert [archive.fp for archive in opened] == [None]
    assert list(tmp_path.iterdir()) == []


def test_non_zip_data_is_rejected_before_zipfile_reads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"XX" + make_docx()[2:]
    calls: list[object] = []
    monkeypatch.setattr(docx.zipfile, "ZipFile", calls.append)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT
    assert calls == []


@pytest.mark.parametrize("field", [4, 6], ids=["disk", "directory-disk"])
def test_multi_disk_archive_is_rejected(field: int) -> None:
    data = bytearray(make_docx())
    data[len(data) - 22 + field] = 1

    assert rejection(bytes(data)) == ErrorCode.INVALID_DOCUMENT


def test_data_hidden_before_an_entry_is_rejected() -> None:
    data = make_docx()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        offsets = [entry.header_offset for entry in archive.infolist()]
    hidden = b"hidden!!"
    result = bytearray(data[: offsets[1]] + hidden + data[offsets[1] :])
    # Move every later offset so that the archive itself stays consistent.
    end = len(result) - 22
    directory = int.from_bytes(result[end + 16 : end + 20], "little") + len(hidden)
    result[end + 16 : end + 20] = directory.to_bytes(4, "little")
    record = directory
    for offset in offsets:
        assert result[record : record + 4] == b"PK\x01\x02"
        if offset >= offsets[1]:
            moved = offset + len(hidden)
            result[record + 42 : record + 46] = moved.to_bytes(4, "little")
        record = result.find(b"PK\x01\x02", record + 4)
    with zipfile.ZipFile(io.BytesIO(bytes(result))) as archive:
        assert archive.testzip() is None

    assert rejection(bytes(result)) == ErrorCode.UNSAFE_ARCHIVE


def test_missing_part_is_reported_as_missing() -> None:
    parts = docx_parts()
    del parts[DOCUMENT]

    with pytest.raises(DocumentValidationError) as caught:
        accept(make_zip(list(parts.items())))

    assert caught.value.detail == "The DOCX package is missing required parts."


def deflate(data: bytes, *, final: bool = True) -> bytes:
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    mode = zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH
    return packer.compress(data) + packer.flush(mode)


@pytest.mark.parametrize(
    "packed",
    [
        deflate(b"abc") + b"hidden",
        deflate(b"abc", final=False),
        deflate(b"abc") + deflate(b"second stream"),
    ],
    ids=["trailing-bytes", "unterminated", "two-streams"],
)
def test_compressed_data_must_be_exactly_one_deflate_stream(packed: bytes) -> None:
    accept(make_raw_zip({"word/a.bin": (b"abc", deflate(b"abc"))}))
    data = make_raw_zip({"word/a.bin": (b"abc", packed)})

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("signature", [True, False], ids=["signed", "unsigned"])
def test_data_descriptor_with_correct_values_is_accepted(signature: bool) -> None:
    accept(make_raw_zip({}, descriptor=signature))


@pytest.mark.parametrize("junk", [b"hidden bytes", b"sixteen hidden b"])
def test_data_descriptor_cannot_carry_other_bytes(junk: bytes) -> None:
    data = make_raw_zip({}, descriptor=True, descriptor_override=junk)

    assert rejection(data) == ErrorCode.UNSAFE_ARCHIVE


@pytest.mark.parametrize("name", [b"word/vbaProject.bin", b"../../evil"])
@pytest.mark.parametrize("where", ["central", "local"])
def test_second_name_in_an_extra_field_is_rejected(name: bytes, where: str) -> None:
    field = struct.pack("<HHBL", 0x7075, 5 + len(name), 1, 0) + name
    data = make_raw_zip(
        {"word/a.png": (b"x", deflate(b"x"))}, extra={where: ("word/a.png", field)}
    )

    assert rejection(data) == ErrorCode.UNSAFE_ARCHIVE


def test_matching_unicode_path_field_is_accepted() -> None:
    name = "word/фото.png".encode()
    field = struct.pack("<HHBL", 0x7075, 5 + len(name), 1, zlib.crc32(name)) + name
    part = ("word/фото.png", field)

    accept(
        make_raw_zip(
            {"word/фото.png": (b"x", deflate(b"x"))},
            extra={"central": part, "local": part},
        )
    )


def test_local_name_must_match_the_directory() -> None:
    data = make_docx().replace(b"word/document.xml", b"word/documenT.xml", 1)

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT


@pytest.mark.parametrize("field", ["crc", "file_size"])
def test_local_header_cannot_contradict_the_data_descriptor(field: str) -> None:
    data = patch_entry(
        make_raw_zip({}, descriptor=True), DOCUMENT, central=False, **{field: 5}
    )

    assert rejection(data) == ErrorCode.INVALID_DOCUMENT
