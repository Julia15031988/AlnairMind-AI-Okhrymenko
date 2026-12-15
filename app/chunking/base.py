"""The chunking contract. Strategies are replaceable; the rest of the code only
knows this protocol and the signature string stored with the chunks."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.schemas.extraction import TextBlock


@dataclass(frozen=True)
class ChunkDraft:
    """One chunk before it is stored. Indexes are assigned by position."""

    text: str
    page_start: int | None
    page_end: int | None
    headings: tuple[str, ...]
    block_start: int
    block_end: int


class Chunker(Protocol):
    @property
    def signature(self) -> str:
        """Identifies the strategy and its parameters. Same blocks and same
        signature must always give the same chunks."""
        ...

    def chunk(self, blocks: Sequence[TextBlock]) -> list[ChunkDraft]: ...
