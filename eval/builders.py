"""Deterministic PDF and DOCX files for the evaluation corpus.

The same document specification always gives the same bytes: no dates, no
random identifiers, DOCX entries stored (not deflated, so the result does not
depend on the zlib version) with a fixed timestamp. PDFs reuse the test factory,
which writes a non-embedded font with a ToUnicode map, so Cyrillic text can be
extracted without font files.
"""

import io
import zipfile
from collections.abc import Mapping
from typing import Any
from xml.sax.saxutils import escape

from tests.factories import docx_parts, make_text_pdf, para, table

# Mapping of ZIP "no timestamp" (the earliest value the format can hold).
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)
_PDF_SECTIONS_PER_PAGE = 2
# Table cells are separated by two spaces in a PDF; extraction output is compared
# with whitespace collapsed, which makes it equal to the tab-separated DOCX form.
_PDF_CELL_SEPARATOR = "  "


def deterministic_zip(parts: Mapping[str, bytes]) -> bytes:
    """A ZIP archive of the given parts with fixed metadata, in the given order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, content in parts.items():
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3  # fixed, independent of the build platform
            info.external_attr = 0o600 << 16
            archive.writestr(info, content)
    return buffer.getvalue()


def _section_lines(section: Mapping[str, Any]) -> list[str]:
    lines = [section["heading"], *section["paragraphs"]]
    for row in section.get("table") or []:
        lines.append(_PDF_CELL_SEPARATOR.join(row))
    lines.extend(section.get("after") or [])
    return lines


def build_pdf(document: Mapping[str, Any]) -> bytes:
    """One page per ``_PDF_SECTIONS_PER_PAGE`` sections; the title opens page one."""
    sections = document["sections"]
    pages: list[list[str]] = []
    for start in range(0, len(sections), _PDF_SECTIONS_PER_PAGE):
        lines: list[str] = []
        if not pages:
            lines.append(document["title"])
        for section in sections[start : start + _PDF_SECTIONS_PER_PAGE]:
            lines.extend(_section_lines(section))
        pages.append(lines)
    return make_text_pdf(["\n".join(lines) for lines in pages])


def build_docx(document: Mapping[str, Any]) -> bytes:
    """Title, then headings (Heading1), paragraphs and tables in order."""
    body = [para(escape(document["title"]), style="Title")]
    for section in document["sections"]:
        body.append(para(escape(section["heading"]), style="Heading1"))
        body.extend(para(escape(text)) for text in section["paragraphs"])
        if section.get("table"):
            body.append(
                table([[escape(cell) for cell in row] for row in section["table"]])
            )
        body.extend(para(escape(text)) for text in section.get("after") or [])
    parts = docx_parts()
    parts["word/document.xml"] = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
        f'2006/main"><w:body>{"".join(body)}</w:body></w:document>'
    ).encode()
    return deterministic_zip(parts)


def build_document(document: Mapping[str, Any]) -> bytes:
    """The bytes of a corpus document, by its ``format``."""
    if document["format"] == "pdf":
        return build_pdf(document)
    if document["format"] == "docx":
        return build_docx(document)
    raise ValueError("unknown document format")
