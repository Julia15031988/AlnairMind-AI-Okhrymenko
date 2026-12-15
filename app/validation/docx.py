"""DOCX archive and package structure validation.

Passing these checks means that the file is a ZIP package within the configured
limits whose main parts are well-formed and linked like a WordprocessingML
document. It is not OOXML schema validation and not a malware scan. Nothing is
extracted to disk, no external resource is retrieved and nothing is executed.

This module is synchronous and CPU-bound; do not call it on the event loop.
"""

import io
import logging
import re
import stat
import struct
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

from defusedxml.ElementTree import DefusedXMLParser

from app.validation.errors import DocumentValidationError, ErrorCode

logger = logging.getLogger(__name__)

_ZIP_SIGNATURE = b"PK\x03\x04"
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# End of central directory record, and the locator that precedes it in ZIP64.
_END_RECORD = struct.Struct("<4s4H2LH")
_END_SIGNATURE = b"PK\x05\x06"
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE = 20
_LOCAL_HEADER = struct.Struct("<4s5H3L2H")
_DATA_DESCRIPTOR_FLAG = 0x8
# A data descriptor follows the data, with or without its optional signature.
_DATA_DESCRIPTOR = struct.Struct("<3L")
_DATA_DESCRIPTOR_SIGNATURE = b"PK\x07\x08"
_MAX_DESCRIPTOR_SIZE = len(_DATA_DESCRIPTOR_SIGNATURE) + _DATA_DESCRIPTOR.size
_UTF8_NAME_FLAG = 0x800
# Extra field that can give an entry a second name, which some readers prefer.
_UNICODE_PATH_FIELD = 0x7075
# Bounds what zipfile loads before the entry count can be checked.
_DIRECTORY_BYTES_PER_ENTRY = 512
_DIRECTORY_BYTES_MARGIN = 4096
_ENCRYPTED_FLAGS = 0x1 | 0x40
_COMPRESSION_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
_CHUNK_SIZE = 64 * 1024
# Small entries can have very high ratios without being a risk.
RATIO_CHECK_THRESHOLD = 1024 * 1024
_MAX_XML_DEPTH = 256
_DRIVE_PREFIX = re.compile(r"[A-Za-z]:")

_CONTENT_TYPES_PART = "[Content_Types].xml"
_ROOT_RELATIONSHIPS_PART = "_rels/.rels"
_DOCUMENT_PART = "word/document.xml"
_REQUIRED_PARTS = (_CONTENT_TYPES_PART, _ROOT_RELATIONSHIPS_PART, _DOCUMENT_PART)

_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_RELATIONSHIPS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_MAIN_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
# Transitional and Strict use different namespaces for the same structure.
_VARIANTS = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    "/officeDocument": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument": (
        "http://purl.oclc.org/ooxml/wordprocessingml/main"
    ),
}
_MACRO_PART_NAMES = {"vbaproject.bin", "vbadata.xml", "vbaprojectsignature.bin"}
_MACRO_CONTENT_TYPE_MARKERS = ("macroenabled", "vbaproject", "vbadata")


@dataclass(frozen=True)
class DocxLimits:
    max_entries: int
    max_uncompressed_bytes: int
    max_compression_ratio: int
    max_xml_part_bytes: int


def validate_docx(stream: BinaryIO, *, limits: DocxLimits) -> None:
    """Reject anything that is not an acceptable DOCX package within limits.

    The stream is read in place and left at the position it had on entry.
    """
    position = stream.tell()
    try:
        _check_signature(stream)
        directory_offset = _check_end_record(stream, limits)
        _check_package(stream, directory_offset, limits)
    except (DocumentValidationError, MemoryError):
        raise
    except Exception as error:
        # Malformed input can raise many exception types in zipfile, zlib or
        # expat. Only the type is logged: messages may quote document content.
        logger.info("DOCX rejected by the parser: %s", type(error).__name__)
        raise _invalid() from None
    finally:
        stream.seek(position)


def _inconsistent() -> Exception:
    return _invalid("The document archive is inconsistent.")


def _invalid(detail: str = "The file is not a valid DOCX document.") -> Exception:
    return DocumentValidationError(ErrorCode.INVALID_DOCUMENT, detail)


def _unsafe(detail: str = "The document archive has unsafe content.") -> Exception:
    return DocumentValidationError(ErrorCode.UNSAFE_ARCHIVE, detail)


def _macros() -> Exception:
    return _unsafe("Macro-enabled documents are not accepted.")


def _over_limit() -> Exception:
    return DocumentValidationError(
        ErrorCode.ARCHIVE_LIMIT_EXCEEDED,
        "The document archive exceeds the allowed resource limits.",
    )


def _encrypted() -> Exception:
    return DocumentValidationError(
        ErrorCode.ENCRYPTED_DOCUMENT, "Encrypted documents are not accepted."
    )


def _check_signature(stream: BinaryIO) -> None:
    stream.seek(0)
    head = stream.read(len(_OLE_SIGNATURE))
    if head == _OLE_SIGNATURE:
        if _is_encrypted_office_container(stream):
            raise _encrypted()
        raise _invalid("OLE files, including legacy .doc documents, are not DOCX.")
    if not head.startswith(_ZIP_SIGNATURE):
        raise _invalid()


def _is_encrypted_office_container(stream: BinaryIO) -> bool:
    """Look for both stream entries that an encrypted OOXML package contains.

    Directory entries are 128 bytes long and aligned: a UTF-16 name, its length
    in bytes including the terminator, then the entry type (2 for a stream).
    """
    missing = {
        (name + "\0").encode("utf-16-le")
        for name in ("EncryptionInfo", "EncryptedPackage")
    }
    stream.seek(0)
    while missing and (chunk := stream.read(_CHUNK_SIZE)):
        for offset in range(0, len(chunk) - 127, 128):
            length = int.from_bytes(chunk[offset + 64 : offset + 66], "little")
            if chunk[offset + 66 : offset + 67] == b"\x02":
                missing.discard(chunk[offset : offset + min(length, 64)])
    return not missing


def _check_end_record(stream: BinaryIO, limits: DocxLimits) -> int:
    """Require a plain ZIP ending before zipfile reads the central directory.

    No archive comment, trailing or leading data, or ZIP64 structures: each
    would let different ZIP readers see different content.
    """
    size = stream.seek(0, io.SEEK_END)
    if size < _END_RECORD.size:
        raise _invalid()
    start = size - _END_RECORD.size
    stream.seek(start)
    signature, disk, directory_disk, _, _, directory_size, directory_offset, comment = (
        _END_RECORD.unpack(stream.read(_END_RECORD.size))
    )
    if signature != _END_SIGNATURE or disk or directory_disk or comment:
        raise _invalid()
    if directory_offset + directory_size != start:
        raise _invalid()
    if start >= _ZIP64_LOCATOR_SIZE:
        stream.seek(start - _ZIP64_LOCATOR_SIZE)
        if stream.read(4) == _ZIP64_LOCATOR_SIGNATURE:
            raise _invalid()
    maximum = limits.max_entries * _DIRECTORY_BYTES_PER_ENTRY + _DIRECTORY_BYTES_MARGIN
    if directory_size > maximum:
        raise _over_limit()
    return directory_offset


def _check_package(stream: BinaryIO, directory_offset: int, limits: DocxLimits) -> None:
    stream.seek(0)
    with zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        _check_entries(entries, limits)
        data_offsets = _check_layout(stream, entries, directory_offset)
        names = {entry.orig_filename for entry in entries}
        if not names.issuperset(_REQUIRED_PARTS):
            raise _invalid("The DOCX package is missing required parts.")

        content_types = _ContentTypes()
        relationships = _Relationships()
        document = _MainDocument()
        inspectors: dict[str, _XmlTarget] = {
            _CONTENT_TYPES_PART: content_types,
            _ROOT_RELATIONSHIPS_PART: relationships,
            _DOCUMENT_PART: document,
        }
        total = 0
        # Every entry is decompressed to verify its real size and checksum.
        for entry, offset in zip(entries, data_offsets, strict=True):
            total += _read_entry(
                stream,
                entry,
                offset,
                inspectors.get(entry.orig_filename),
                total,
                limits,
            )

    _check_structure(content_types, relationships, document)


def _check_entries(entries: list[zipfile.ZipInfo], limits: DocxLimits) -> None:
    """Check the central directory before decompressing anything."""
    if len(entries) > limits.max_entries:
        raise _over_limit()

    seen: set[str] = set()
    for entry in entries:
        # ``filename`` is altered by zipfile (NUL truncation, and backslashes on
        # Windows), so the name stored in the archive is checked.
        name = entry.orig_filename
        _check_name(name)
        # Part names are case-insensitive in OOXML packages.
        if name.casefold() in seen:
            raise _unsafe()
        seen.add(name.casefold())

        if entry.flag_bits & _ENCRYPTED_FLAGS:
            raise _encrypted()
        if entry.compress_type not in _COMPRESSION_METHODS:
            raise _unsafe("The document archive uses unsupported compression.")
        # Unix mode bits: only regular files and directories are acceptable.
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise _unsafe()
        if entry.is_dir() and entry.file_size:
            raise _unsafe()
        if name.rsplit("/", 1)[-1].casefold() in _MACRO_PART_NAMES:
            raise _macros()


def _check_layout(
    stream: BinaryIO, entries: list[zipfile.ZipInfo], directory_offset: int
) -> list[int]:
    """Require local headers that agree with the directory and leave no gaps.

    Readers that follow local headers must see the same entries as readers that
    follow the central directory: no hidden, overlapping or leading data.

    Returns where the data of each entry starts, in the order of ``entries``.
    """
    end = 0
    # What may stand between the previous entry's data and the next header.
    allowed_gaps: tuple[bytes, ...] = (b"",)
    data_offsets: dict[int, int] = {}
    for entry in sorted(entries, key=lambda item: item.header_offset):
        _check_gap(stream, end, entry.header_offset, allowed_gaps)
        stream.seek(entry.header_offset)
        header = _LOCAL_HEADER.unpack(stream.read(_LOCAL_HEADER.size))
        signature, _, flags, method, _, _, crc, compressed, size, name, extra = header
        encoding = "utf-8" if entry.flag_bits & _UTF8_NAME_FLAG else "cp437"
        raw_name = entry.orig_filename.encode(encoding)
        relevant = _ENCRYPTED_FLAGS | _DATA_DESCRIPTOR_FLAG | _UTF8_NAME_FLAG
        if (
            signature != _ZIP_SIGNATURE
            or method != entry.compress_type
            or flags & relevant != entry.flag_bits & relevant
            or stream.read(name) != raw_name
        ):
            raise _inconsistent()
        _check_extra(stream.read(extra), raw_name)
        _check_extra(entry.extra, raw_name)

        local = (crc, compressed, size)
        declared = (entry.CRC, entry.compress_size, entry.file_size)
        if flags & _DATA_DESCRIPTOR_FLAG:
            # The header holds zeros; the descriptor holds the real values.
            if any(
                value not in (0, real)
                for value, real in zip(local, declared, strict=True)
            ):
                raise _inconsistent()
            descriptor = _DATA_DESCRIPTOR.pack(*declared)
            allowed_gaps = (descriptor, _DATA_DESCRIPTOR_SIGNATURE + descriptor)
        else:
            if local != declared:
                raise _inconsistent()
            allowed_gaps = (b"",)
        start = entry.header_offset + _LOCAL_HEADER.size + name + extra
        data_offsets[entry.header_offset] = start
        end = start + entry.compress_size
    _check_gap(stream, end, directory_offset, allowed_gaps)
    return [data_offsets[entry.header_offset] for entry in entries]


def _check_gap(
    stream: BinaryIO, start: int, end: int, allowed: tuple[bytes, ...]
) -> None:
    if not 0 <= end - start <= _MAX_DESCRIPTOR_SIZE:
        raise _unsafe()
    stream.seek(start)
    if stream.read(end - start) not in allowed:
        raise _unsafe()


def _check_extra(extra: bytes, name: bytes) -> None:
    """Reject an extra field that gives the entry a different name."""
    position = 0
    while position + 4 <= len(extra):
        kind, length = struct.unpack_from("<HH", extra, position)
        value = extra[position + 4 : position + 4 + length]
        # The name follows a version byte and a checksum of the header name.
        if kind == _UNICODE_PATH_FIELD and value[5:] != name:
            raise _unsafe()
        position += 4 + length


def _check_name(name: str) -> None:
    parts = name.removesuffix("/").split("/")
    if (
        "\\" in name
        or _DRIVE_PREFIX.match(name)
        or any(part in ("", ".", "..") for part in parts)
        or any(unicodedata.category(character) == "Cc" for character in name)
    ):
        raise _unsafe()


class _XmlTarget:
    """Receives parser events without building a tree."""

    def __init__(self) -> None:
        self.depth = 0
        self.root = ""

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        self.depth += 1
        if self.depth > _MAX_XML_DEPTH:
            raise _over_limit()
        if self.depth == 1:
            self.root = tag
        else:
            self.child(tag, attributes)

    def child(self, tag: str, attributes: dict[str, str]) -> None:
        pass

    def end(self, tag: str) -> None:
        self.depth -= 1

    def data(self, text: str) -> None:
        pass

    def close(self) -> None:
        pass


class _ContentTypes(_XmlTarget):
    def __init__(self) -> None:
        super().__init__()
        self.document_types: list[str] = []

    def child(self, tag: str, attributes: dict[str, str]) -> None:
        content_type = attributes.get("ContentType", "")
        if any(m in content_type.casefold() for m in _MACRO_CONTENT_TYPE_MARKERS):
            raise _macros()
        part = attributes.get("PartName", "").casefold()
        if tag == f"{{{_TYPES_NS}}}Override" and part == f"/{_DOCUMENT_PART}":
            self.document_types.append(content_type)


class _Relationships(_XmlTarget):
    def __init__(self) -> None:
        super().__init__()
        self.main_documents: list[tuple[str, str, str]] = []

    def child(self, tag: str, attributes: dict[str, str]) -> None:
        kind = attributes.get("Type", "")
        if tag == f"{{{_RELATIONSHIPS_NS}}}Relationship" and kind in _VARIANTS:
            self.main_documents.append(
                (kind, attributes.get("Target", ""), attributes.get("TargetMode", ""))
            )


class _MainDocument(_XmlTarget):
    def __init__(self) -> None:
        super().__init__()
        self.bodies = 0

    def child(self, tag: str, attributes: dict[str, str]) -> None:
        namespace = self.root[1:].partition("}")[0]
        if self.depth == 2 and tag == f"{{{namespace}}}body":
            self.bodies += 1


def _decompress(
    stream: BinaryIO, entry: zipfile.ZipInfo, offset: int
) -> Iterator[bytes]:
    """Yield an entry's content, which must use exactly its compressed bytes.

    ``zipfile`` is not used for this: it ignores bytes after the end of a
    deflate stream and accepts a stream that never ends.
    """
    stream.seek(offset)
    remaining = entry.compress_size
    if entry.compress_type == zipfile.ZIP_STORED:
        while remaining:
            chunk = stream.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                raise _inconsistent()
            remaining -= len(chunk)
            yield chunk
        return

    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
    while not inflater.eof:
        data = inflater.unconsumed_tail
        if not data:
            data = stream.read(min(_CHUNK_SIZE, remaining))
            remaining -= len(data)
        chunk = inflater.decompress(data, _CHUNK_SIZE)
        if chunk:
            yield chunk
        elif not data and not inflater.eof:
            raise _inconsistent()
    if remaining or inflater.unused_data:
        raise _inconsistent()


def _read_entry(
    stream: BinaryIO,
    entry: zipfile.ZipInfo,
    offset: int,
    target: _XmlTarget | None,
    total_so_far: int,
    limits: DocxLimits,
) -> int:
    """Decompress one entry in chunks, enforcing limits on the actual bytes."""
    is_xml = entry.orig_filename.casefold().endswith((".xml", ".rels"))
    feed: Callable[[bytes], object] | None = None
    parser = None
    if target is not None:
        # OOXML does not use DTDs, so any DTD or entity is refused.
        parser = DefusedXMLParser(target=target, forbid_dtd=True)
        feed = parser.feed

    size = checksum = 0
    for chunk in _decompress(stream, entry, offset):
        size += len(chunk)
        checksum = zlib.crc32(chunk, checksum)
        if total_so_far + size > limits.max_uncompressed_bytes:
            raise _over_limit()
        if is_xml and size > limits.max_xml_part_bytes:
            raise _over_limit()
        if (
            size > RATIO_CHECK_THRESHOLD
            and size > limits.max_compression_ratio * entry.compress_size
        ):
            raise _over_limit()
        if feed is not None:
            feed(chunk)
    if size != entry.file_size or checksum != entry.CRC:
        raise _inconsistent()
    if parser is not None:
        parser.close()
    return size


def _check_structure(
    content_types: _ContentTypes,
    relationships: _Relationships,
    document: _MainDocument,
) -> None:
    if content_types.root != f"{{{_TYPES_NS}}}Types":
        raise _invalid()
    if content_types.document_types != [_MAIN_CONTENT_TYPE]:
        raise _invalid("The main document part has the wrong content type.")

    if relationships.root != f"{{{_RELATIONSHIPS_NS}}}Relationships":
        raise _invalid()
    if len(relationships.main_documents) != 1:
        raise _invalid("The package does not identify one main document.")
    kind, target, mode = relationships.main_documents[0]
    if mode.casefold() == "external" or target.removeprefix("/") != _DOCUMENT_PART:
        raise _invalid("The package does not identify one main document.")

    if document.root != f"{{{_VARIANTS[kind]}}}document" or document.bodies != 1:
        raise _invalid("The main document part has an unexpected structure.")
