"""Deterministic, structure-aware, character-based chunking.

Blocks (PDF pages, DOCX paragraphs, headings and tables) are packed in order
into chunks of at most ``max_chars`` characters, without splitting a block unless
it alone is too long. Long blocks are cut at the best boundary found in the
second half of the allowed length: paragraph break, line break, sentence end,
space, and only then in the middle of a word. Consecutive chunks share up to
``overlap`` characters, taken from the end of the previous chunk. A heading is
kept together with the text that follows it. Tables are split by rows, repeating
the header row; a table that fits stays whole.

A chunk's ``headings`` are those in force where its new (non-overlap) text
starts. Its pages and blocks cover everything it contains, overlap included.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.chunking.base import ChunkDraft
from app.schemas.extraction import BlockKind, TextBlock

_SENTENCE_END = re.compile(r"[.!?…][\"'»”’)\]]*\s")
_MIN_FRACTION = 0.5


@dataclass(frozen=True)
class _Piece:
    """A slice of one block, at most ``max_chars`` long."""

    text: str
    sep: str  # what joins it to the previous piece in the same chunk
    block: int
    page: int | None
    headings: tuple[str, ...]
    is_heading: bool


def split_text(text: str, max_chars: int) -> list[tuple[str, str]]:
    """Cut ``text`` into pieces of at most ``max_chars``; returns (piece, sep).

    ``sep`` is the separator that was between the piece and the one before it
    ("\\n" if the cut removed a line break, otherwise a space).
    """
    pieces: list[tuple[str, str]] = []
    rest = text.strip()
    sep = ""
    while len(rest) > max_chars:
        cut = _best_cut(rest, max_chars)
        piece = rest[:cut].rstrip()
        remainder = rest[cut:]
        removed = remainder[: len(remainder) - len(remainder.lstrip())]
        pieces.append((piece, sep))
        sep = "\n" if "\n" in removed else " "
        rest = remainder.lstrip()
    if rest:
        pieces.append((rest, sep))
    return pieces


def _best_cut(text: str, max_chars: int) -> int:
    window = text[: max_chars + 1]
    floor = int(max_chars * _MIN_FRACTION)
    for marker in ("\n\n", "\n"):
        position = window.rfind(marker)
        if position >= floor:
            return position
    # A match ends after one whitespace character; cut at that whitespace.
    ends = [m.end() - 1 for m in _SENTENCE_END.finditer(window) if m.end() > floor]
    if ends:
        return ends[-1]
    for index in range(len(window) - 1, floor - 1, -1):
        if window[index].isspace():
            return index
    return max_chars


class StructureChunker:
    def __init__(self, max_chars: int = 1000, overlap: int = 150) -> None:
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        if not 0 <= overlap < max_chars:
            raise ValueError("overlap must be at least 0 and below max_chars")
        self.max_chars = max_chars
        self.overlap = overlap

    @property
    def signature(self) -> str:
        return f"structure-v1:{self.max_chars}:{self.overlap}"

    def chunk(self, blocks: Sequence[TextBlock]) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        carry: list[_Piece] = []  # overlap copied from the previous chunk
        current: list[_Piece] = []  # new text of the chunk being built
        for piece in self._pieces(blocks):
            if current and self._length(carry, current, piece) > self.max_chars:
                emitted, current = self._emit(chunks, carry, current, piece)
                first = current[0] if current else piece
                room = (
                    self.max_chars - self._length([], current, piece) - len(first.sep)
                )
                carry = self._overlap_from(emitted, min(self.overlap, room))
            current.append(piece)
        if current:
            self._emit(chunks, carry, current, None)
        return chunks

    # -- building pieces -----------------------------------------------------

    def _pieces(self, blocks: Sequence[TextBlock]) -> list[_Piece]:
        result: list[_Piece] = []
        path: list[tuple[int, str]] = []
        for index, block in enumerate(blocks):
            if block.kind is BlockKind.HEADING:
                level = block.level or 1
                while path and path[-1][0] >= level:
                    path.pop()
                path.append((level, block.text))
            headings = tuple(text for _, text in path)
            heading = block.kind is BlockKind.HEADING
            for position, (text, sep) in enumerate(self._split_block(block)):
                if not text.strip():
                    continue
                result.append(
                    _Piece(
                        text=text,
                        sep=sep if position else "\n\n",
                        block=index,
                        page=block.page,
                        headings=headings,
                        is_heading=heading,
                    )
                )
        return result

    def _split_block(self, block: TextBlock) -> list[tuple[str, str]]:
        if block.kind is not BlockKind.TABLE or not block.rows:
            return split_text(block.text, self.max_chars)
        lines = ["\t".join(row) for row in block.rows]
        if len("\n".join(lines)) <= self.max_chars:
            return [("\n".join(lines), "")]
        return self._split_table(lines)

    def _split_table(self, lines: list[str]) -> list[tuple[str, str]]:
        """Group rows into pieces; every piece after the first repeats the header."""
        header = lines[0]
        # A header taking half the space would leave little room for rows.
        prefix_size = len(header) + 1 if len(header) * 2 < self.max_chars else 0
        pieces: list[tuple[str, str]] = []
        group: list[str] = []

        def flush() -> None:
            if group:
                prefix = [header] if prefix_size and pieces else []
                pieces.append(("\n".join(prefix + group), "\n" if pieces else ""))
                group.clear()

        for number, line in enumerate(lines):
            if len(line) + (prefix_size if number else 0) > self.max_chars:
                flush()  # a row that cannot fit with the header is cut as text
                pieces.extend(
                    (cut, "\n") for cut, _ in split_text(line, self.max_chars)
                )
                continue
            size = (prefix_size if pieces else 0) + sum(len(x) + 1 for x in group)
            if group and size + len(line) > self.max_chars:
                flush()
            group.append(line)
        flush()
        return pieces

    # -- packing -------------------------------------------------------------

    @staticmethod
    def _length(carry: list[_Piece], current: list[_Piece], extra: _Piece) -> int:
        parts = [*carry, *current, extra]
        return len(parts[0].text) + sum(len(p.sep) + len(p.text) for p in parts[1:])

    def _emit(
        self,
        chunks: list[ChunkDraft],
        carry: list[_Piece],
        current: list[_Piece],
        following: _Piece | None,
    ) -> tuple[list[_Piece], list[_Piece]]:
        """Append a chunk. Returns its pieces and what starts the next chunk.

        A trailing heading moves to the next chunk if it fits there.
        """
        moved: list[_Piece] = []
        if (
            following is not None
            and len(current) > 1
            and current[-1].is_heading
            and self._length([], [current[-1]], following) <= self.max_chars
        ):
            moved = [current.pop()]
        parts = [*carry, *current]
        text = parts[0].text + "".join(p.sep + p.text for p in parts[1:])
        pages = [p.page for p in parts if p.page is not None]
        chunks.append(
            ChunkDraft(
                text=text,
                page_start=min(pages) if pages else None,
                page_end=max(pages) if pages else None,
                headings=current[0].headings,
                block_start=min(p.block for p in parts),
                block_end=max(p.block for p in parts),
            )
        )
        return parts, moved

    @staticmethod
    def _overlap_from(parts: list[_Piece], limit: int) -> list[_Piece]:
        """The end of ``parts``, at most ``limit`` characters, cut at a word start."""
        taken: list[_Piece] = []
        size = 0
        for piece in reversed(parts):
            joint = len(taken[0].sep) if taken else 0
            room = limit - size - joint
            if room <= 0:
                break
            if len(piece.text) <= room:
                taken.insert(0, piece)
                size += len(piece.text) + joint
                continue
            text = piece.text[-room:]
            if not piece.text[-room - 1].isspace():
                match = re.search(r"\s", text)
                text = text[match.end() :] if match else ""
            text = text.lstrip()
            if text:
                taken.insert(
                    0,
                    _Piece(
                        text, piece.sep, piece.block, piece.page, piece.headings, False
                    ),
                )
            break
        return taken
