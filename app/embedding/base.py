"""The embedding contract. Model choice is behind this protocol."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


class EmbeddingError(Exception):
    """The model could not be loaded or run. No details are exposed."""


class InputTooLongError(Exception):
    """Some inputs exceed the model's token limit. Nothing is truncated.

    ``indices`` are the positions of the offending inputs; the text is not kept.
    """

    def __init__(self, indices: list[int], limit: int) -> None:
        super().__init__(f"{len(indices)} input(s) exceed {limit} tokens")
        self.indices = indices
        self.limit = limit


@dataclass(frozen=True)
class EmbeddingConfig:
    """Everything that determines the vectors a model produces."""

    model_name: str
    revision: str
    dimension: int
    normalized: bool = True
    query_prefix: str = "query: "
    passage_prefix: str = "passage: "

    @property
    def signature(self) -> str:
        """Equal signatures mean vectors can be compared with each other."""
        return (
            f"{self.model_name}@{self.revision}|dim={self.dimension}"
            f"|norm={int(self.normalized)}"
            f"|q={self.query_prefix!r}|p={self.passage_prefix!r}"
        )


class Embedder(Protocol):
    @property
    def config(self) -> EmbeddingConfig: ...

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors for document chunks, in order. Raises ``InputTooLongError``."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """The vector of a search query. Raises ``InputTooLongError``."""
        ...
