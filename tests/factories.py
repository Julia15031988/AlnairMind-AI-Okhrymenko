"""Programmatically generated PDF and DOCX documents. No binary fixtures."""

import io
import struct
import warnings
import zipfile
import zlib
from functools import cache

from pypdf import PdfWriter

CATALOG = b"<< /Type /Catalog /Pages 2 0 R >>"
PAGE_TREE = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
PAGE = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] >>"


@cache
def make_pdf(pages: int = 1) -> bytes:
    """Return a valid PDF with ``pages`` blank pages."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_encrypted_pdf(user_password: str) -> bytes:
    """Return an RC4-encrypted PDF. An empty user password opens it freely."""
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.encrypt(
        user_password=user_password, owner_password="owner", algorithm="RC4-128"
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def build_pdf(
    objects: list[bytes], *, trailer: bytes = b"/Root 1 0 R", padding: int = 0
) -> bytes:
    """Assemble numbered objects with a correct classic cross-reference table.

    Used to create documents with one specific defect. ``padding`` adds a comment
    of that many characters after the header.
    """
    out = bytearray(b"%PDF-1.7\n")
    if padding:
        out += b"%" + b"x" * padding + b"\n"
    offsets = []
    for number, content in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    xref_offset = len(out)
    size = len(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {size} ".encode() + trailer
    out += f" >>\nstartxref\n{xref_offset}\n%%EOF\n".encode()
    return bytes(out)


def pdf_of_size(size: int) -> bytes:
    """Return a valid one-page PDF that is exactly ``size`` bytes long."""
    objects = [CATALOG, PAGE_TREE, PAGE]
    padding = size - len(build_pdf(objects)) - 2
    # A longer file can also need more digits for the cross-reference offset.
    for candidate in range(padding, padding - 8, -1):
        if candidate > 0:
            data = build_pdf(objects, padding=candidate)
            if len(data) == size:
                return data
    raise ValueError(f"cannot build a PDF of exactly {size} bytes")


def make_xref_stream_pdf() -> bytes:
    """Return a valid PDF 1.5 document that uses a cross-reference stream."""
    out = bytearray(b"%PDF-1.5\n")
    offsets = []
    for number, content in enumerate([CATALOG, PAGE_TREE, PAGE], 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + content + b"\nendobj\n"
    xref_offset = len(out)
    entries = [(0, 0, 65535), *[(1, offset, 0) for offset in [*offsets, xref_offset]]]
    table = b"".join(
        kind.to_bytes(1) + offset.to_bytes(4) + generation.to_bytes(2)
        for kind, offset, generation in entries
    )
    out += (
        f"4 0 obj\n<< /Type /XRef /Size 5 /W [1 4 2] /Root 1 0 R "
        f"/Length {len(table)} >>\nstream\n"
    ).encode()
    out += table + b"\nendstream\nendobj\n"
    out += f"startxref\n{xref_offset}\n%%EOF\n".encode()
    return bytes(out)


TRANSITIONAL = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
)
STRICT = (
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)
MAIN_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)


def docx_parts(variant: tuple[str, str] = TRANSITIONAL) -> dict[str, bytes]:
    """Return the three required parts of a minimal DOCX package."""
    namespace, relationships = variant
    return {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types"><Default Extension="rels" ContentType="application/'
            'vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" '
            f'ContentType="{MAIN_CONTENT_TYPE}"/></Types>'
        ).encode(),
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            f'relationships"><Relationship Id="rId1" '
            f'Type="{relationships}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ).encode(),
        "word/document.xml": (
            f'<w:document xmlns:w="{namespace}"><w:body><w:p><w:r><w:t>Hello'
            "</w:t></w:r></w:p></w:body></w:document>"
        ).encode(),
    }


def make_zip(
    entries: list[tuple[str | zipfile.ZipInfo, bytes]],
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        # Duplicate names are written deliberately by some tests.
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w", compression) as archive:
            for name, content in entries:
                archive.writestr(name, content)
    return buffer.getvalue()


def make_docx(
    extra: dict[str, bytes] | None = None,
    *,
    variant: tuple[str, str] = TRANSITIONAL,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    """Return a DOCX package. ``extra`` adds or replaces parts."""
    parts = docx_parts(variant) | (extra or {})
    return make_zip(list(parts.items()), compression)


def patch_entry(
    data: bytes,
    name: str,
    *,
    local: bool = True,
    central: bool = True,
    flags: int | None = None,
    method: int | None = None,
    crc: int | None = None,
    file_size: int | None = None,
) -> bytes:
    """Overwrite header fields of one ZIP entry, to create inconsistent archives."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        offset = archive.getinfo(name).header_offset
    result = bytearray(data)
    record = data.index(b"PK\x01\x02")
    while struct.unpack_from("<L", data, record + 42)[0] != offset:
        record = data.index(b"PK\x01\x02", record + 4)
    for enabled, start in ((local, offset + 6), (central, record + 8)):
        if not enabled:
            continue
        # Flags, method, time, date, CRC, compressed size, size: same layout.
        for value, position, layout in (
            (flags, 0, "<H"),
            (method, 2, "<H"),
            (crc, 8, "<L"),
            (file_size, 16, "<L"),
        ):
            if value is not None:
                struct.pack_into(layout, result, start + position, value)
    return bytes(result)


def make_ole(*streams: str) -> bytes:
    """Return a minimal OLE compound file header with named directory entries."""
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1".ljust(512, b"\x00")
    directory = b""
    for name in ("Root Entry", *streams):
        encoded = (name + "\0").encode("utf-16-le")
        kind = 5 if name == "Root Entry" else 2
        entry = encoded.ljust(64, b"\x00") + struct.pack("<HB", len(encoded), kind)
        directory += entry.ljust(128, b"\x00")
    return header + directory.ljust(512, b"\x00")


def make_raw_zip(
    parts: dict[str, tuple[bytes, bytes]],
    *,
    descriptor: bool | None = None,
    descriptor_override: bytes | None = None,
    extra: dict[str, tuple[str, bytes]] | None = None,
) -> bytes:
    """Write a DOCX package byte by byte, for layouts ``zipfile`` cannot create.

    ``parts`` adds entries as name to (content, compressed bytes). With
    ``descriptor`` set, sizes follow the data, signed if it is true. ``extra``
    maps "central" or "local" to (entry name, extra field).
    """
    entries = {
        name: (content, zlib.compress(content, wbits=-15))
        for name, content in docx_parts().items()
    } | parts
    extra = extra or {}
    body, directory = bytearray(), bytearray()
    for name, (content, packed) in entries.items():
        encoded = name.encode()
        flags = (0 if name.isascii() else 0x800) | (0 if descriptor is None else 8)
        values = (zlib.crc32(content), len(packed), len(content))
        fields = {
            where: field for where, (part, field) in extra.items() if part == name
        }
        local, central = fields.get("local", b""), fields.get("central", b"")
        offset = len(body)
        body += struct.pack(
            "<4s5H3L2H",
            b"PK\x03\x04",
            20,
            flags,
            8,
            0,
            0,
            *(values if descriptor is None else (0, 0, 0)),
            len(encoded),
            len(local),
        )
        body += encoded + local + packed
        if descriptor is not None:
            signature = b"PK\x07\x08" if descriptor else b""
            body += descriptor_override or signature + struct.pack("<3L", *values)
        directory += struct.pack(
            "<4s6H3L5H2L",
            b"PK\x01\x02",
            20,
            20,
            flags,
            8,
            0,
            0,
            *values,
            len(encoded),
            len(central),
            0,
            0,
            0,
            0,
            offset,
        )
        directory += encoded + central
    end = struct.pack(
        "<4s4H2LH",
        b"PK\x05\x06",
        0,
        0,
        len(entries),
        len(entries),
        len(directory),
        len(body),
        0,
    )
    return bytes(body + directory + end)


def _cmap(codes: dict[str, int]) -> bytes:
    entries = [
        f"<{code:04X}> <{char.encode('utf-16-be').hex().upper()}>"
        for char, code in codes.items()
    ]
    groups = []
    for start in range(0, len(entries), 100):
        chunk = entries[start : start + 100]
        groups.append(f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar")
    return (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        + "\n".join(groups)
        + "\nendcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode()


def _stream(dictionary: str, data: bytes) -> bytes:
    return (
        f"<< {dictionary} /Length {len(data)} >>\nstream\n".encode()
        + data
        + b"\nendstream"
    )


def make_text_pdf(pages: list[str]) -> bytes:
    """Return a PDF whose pages hold the given text (lines split on newlines).

    A non-embedded Type0 font with a ToUnicode map is used, so any Unicode text,
    Cyrillic included, can be extracted without font files or new dependencies.
    """
    codes: dict[str, int] = {}
    for text in pages:
        for char in text.replace("\n", ""):
            codes.setdefault(char, len(codes) + 1)
    first_page = 6
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            f"<< /Type /Pages /Count {len(pages)} /Kids ["
            + " ".join(f"{first_page + 2 * i} 0 R" for i in range(len(pages)))
            + "] >>"
        ).encode(),
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Arial /Encoding /Identity-H "
        b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>",
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Arial /DW 600 "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>",
        _stream("", _cmap(codes)),
    ]
    for index, text in enumerate(pages):
        number = first_page + 2 * index
        lines = ["BT /F1 12 Tf 14 260 Td 14 TL"]
        for line in text.split("\n"):
            hexed = "".join(f"{codes[c]:04X}" for c in line)
            lines.append(f"<{hexed}> Tj T*")
        lines.append("ET")
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents "
                f"{number + 1} 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
            ).encode()
        )
        objects.append(_stream("", "\n".join(lines).encode()))
    return build_pdf(objects)


def make_scanned_pdf() -> bytes:
    """Return a one-page PDF that only shows an image, as a scan would."""
    objects = [
        CATALOG,
        PAGE_TREE,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 72 72] /Contents 4 0 R "
        b"/Resources << /XObject << /Im0 5 0 R >> >> >>",
        _stream("", b"q 72 0 0 72 0 0 cm /Im0 Do Q"),
        _stream(
            "/Type /XObject /Subtype /Image /Width 1 /Height 1 "
            "/ColorSpace /DeviceGray /BitsPerComponent 8",
            b"\x80",
        ),
    ]
    return build_pdf(objects)


W_NS = TRANSITIONAL[0]


def para(text: str, style: str | None = None, outline: int | None = None) -> str:
    """One WordprocessingML paragraph."""
    properties = ""
    if style:
        properties += f'<w:pStyle w:val="{style}"/>'
    if outline is not None:
        properties += f'<w:outlineLvl w:val="{outline}"/>'
    ppr = f"<w:pPr>{properties}</w:pPr>" if properties else ""
    return f'<w:p>{ppr}<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def table(rows: list[list[str]]) -> str:
    """A WordprocessingML table whose cells hold one paragraph each."""
    body = "".join(
        "<w:tr>" + "".join(f"<w:tc>{para(cell)}</w:tc>" for cell in row) + "</w:tr>"
        for row in rows
    )
    return f"<w:tbl>{body}</w:tbl>"


def make_text_docx(
    body: str, *, variant: tuple[str, str] = TRANSITIONAL, extra_namespaces: str = ""
) -> bytes:
    """Return a DOCX whose body is the given WordprocessingML."""
    document = (
        f'<w:document xmlns:w="{variant[0]}" {extra_namespaces}>'
        f"<w:body>{body}</w:body></w:document>"
    )
    return make_docx({"word/document.xml": document.encode()}, variant=variant)
