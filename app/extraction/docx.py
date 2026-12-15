"""Text extraction from DOCX documents.

Only ``word/document.xml`` is read, as a stream of XML events (no tree is built),
with DTDs forbidden by defusedxml. Nothing is executed or fetched, and no archive
entry is written anywhere. Synchronous; do not call on the event loop.

Included: body paragraphs in order, headings (``Heading N``/``Title`` styles or an
outline level), tables as rows of cells (nested tables are flattened into their
cell), tabs and line breaks. Not included: headers, footers, footnotes, comments,
text boxes, deleted text and field codes.
"""

import re
import zipfile
from typing import BinaryIO

from defusedxml.ElementTree import DefusedXMLParser

from app.extraction.base import (
    CharacterBudget,
    ExtractionError,
    ExtractionLimits,
    ParsedDocument,
    clean_text,
)
from app.schemas.extraction import (
    BlockKind,
    ExtractionStatus,
    FailureReason,
    TextBlock,
)

_DOCUMENT_PART = "word/document.xml"
_CHUNK = 64 * 1024
_MAX_DEPTH = 200
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
# Alternative content, text boxes, field codes and deleted text are not extracted.
_SKIPPED = {"txbxContent", "instrText", "delText"}
_HEADING = re.compile(r"heading\s*([1-9])", re.IGNORECASE)


def extract_docx(stream: BinaryIO, limits: ExtractionLimits) -> ParsedDocument:
    stream.seek(0)
    collector = _Collector(CharacterBudget(limits.max_characters))
    with zipfile.ZipFile(stream) as archive:
        info = archive.getinfo(_DOCUMENT_PART)
        if info.file_size > limits.docx.max_xml_part_bytes:
            raise ExtractionError(FailureReason.LIMIT_EXCEEDED)
        parser = DefusedXMLParser(target=collector, forbid_dtd=True)
        read = 0
        with archive.open(info) as part:
            while chunk := part.read(_CHUNK):
                read += len(chunk)
                if read > limits.docx.max_xml_part_bytes:
                    raise ExtractionError(FailureReason.LIMIT_EXCEEDED)
                parser.feed(chunk)
        parser.close()
    blocks = collector.blocks
    status = ExtractionStatus.SUCCESS if blocks else ExtractionStatus.EMPTY
    return ParsedDocument(status=status, blocks=blocks)


class _Collector:
    """``XMLParser`` target that turns WordprocessingML events into blocks."""

    def __init__(self, budget: CharacterBudget) -> None:
        self.budget = budget
        self.blocks: list[TextBlock] = []
        self._namespace: str | None = None
        self._stack: list[str] = []
        self._skip_depth: int | None = None
        self._paragraph: list[str] | None = None
        self._style: str | None = None
        self._outline: int | None = None
        self._in_text = False
        self._table_depth = 0
        self._rows: list[list[str]] = []
        self._row: list[str] = []
        self._cell: list[str] | None = None

    def _local(self, tag: str) -> str:
        namespace, _, name = tag[1:].partition("}")
        return name if namespace == self._namespace else tag

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if self._namespace is None:
            self._namespace = tag[1:].partition("}")[0]
            if self._local(tag) != "document":
                raise ExtractionError(FailureReason.UNREADABLE)
        name = self._local(tag)
        if len(self._stack) >= _MAX_DEPTH:
            raise ExtractionError(FailureReason.LIMIT_EXCEEDED)
        parent = self._stack[-1] if self._stack else ""
        self._stack.append(name)
        if self._skip_depth is not None:
            return
        if tag == f"{{{_MC}}}Fallback" or name in _SKIPPED:
            self._skip_depth = len(self._stack)
        elif name == "p":
            self._paragraph, self._style, self._outline = [], None, None
        elif name == "pStyle":
            self._style = self._attribute(attributes, "val")
        elif name == "outlineLvl":
            value = self._attribute(attributes, "val")
            self._outline = int(value) if value and value.isdigit() else None
        elif name == "t":
            self._in_text = True
        elif name == "tab" and parent == "r" and self._paragraph is not None:
            self._paragraph.append("\t")
        elif name in {"br", "cr"} and parent == "r" and self._paragraph is not None:
            self._paragraph.append("\n")
        elif name == "tbl":
            self._table_depth += 1
            if self._table_depth == 1:
                self._rows = []
        elif name == "tr" and self._table_depth == 1:
            self._row = []
        elif name == "tc" and self._table_depth == 1:
            self._cell = []

    def _attribute(self, attributes: dict[str, str], name: str) -> str | None:
        for key, value in attributes.items():
            if self._local(key) == name:
                return value
        return None

    def data(self, text: str) -> None:
        if self._skip_depth is None and self._in_text and self._paragraph is not None:
            self._paragraph.append(text)

    def end(self, tag: str) -> None:
        name = self._stack.pop()
        if self._skip_depth is not None:
            if self._skip_depth == len(self._stack) + 1:
                self._skip_depth = None
            return
        if name == "t":
            self._in_text = False
        elif name == "p":
            self._finish_paragraph()
        elif name == "tc" and self._table_depth == 1 and self._cell is not None:
            self._row.append("\n".join(self._cell))
            self._cell = None
        elif name == "tr" and self._table_depth == 1:
            self._rows.append(self._row)
        elif name == "tbl":
            self._table_depth -= 1
            if self._table_depth == 0:
                self._finish_table()

    def _finish_paragraph(self) -> None:
        text = clean_text("".join(self._paragraph or [])).strip()
        self._paragraph = None
        if not text:
            return
        if self._table_depth:
            if self._cell is not None:
                self._cell.append(text)
            return
        level = self._heading_level()
        self.budget.spend(len(text))
        kind = BlockKind.PARAGRAPH if level is None else BlockKind.HEADING
        self.blocks.append(TextBlock(kind=kind, text=text, level=level))

    def _heading_level(self) -> int | None:
        if self._style:
            match = _HEADING.fullmatch(self._style)
            if match:
                return int(match.group(1))
            if self._style.casefold() == "title":
                return 1
        if self._outline is not None and 0 <= self._outline <= 8:
            return self._outline + 1
        return None

    def _finish_table(self) -> None:
        rows = [row for row in self._rows if any(cell for cell in row)]
        self._rows = []
        if not rows:
            return
        text = "\n".join("\t".join(row) for row in rows)
        self.budget.spend(len(text))
        self.blocks.append(TextBlock(kind=BlockKind.TABLE, text=text, rows=rows))

    def close(self) -> None:
        if self._namespace is None:
            raise ExtractionError(FailureReason.UNREADABLE)
