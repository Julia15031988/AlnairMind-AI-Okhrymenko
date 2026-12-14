"""Programmatically generated PDF documents. No binary fixtures are stored."""

import io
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
