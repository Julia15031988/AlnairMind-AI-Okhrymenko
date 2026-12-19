"""The retriever interface and the Phase 7 semantic retrievers.

Every method under comparison (semantic, keyword, hybrid, reranked) implements
``Retriever`` and is scored by the same code on the same chunks and queries.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.embedding.base import Embedder
from eval.pipeline import ChunkKey, CorpusChunk


class RetrievalError(Exception):
    """A retriever could not answer. The message never quotes document text."""


@dataclass(frozen=True)
class Hit:
    key: ChunkKey
    score: float
    text: str | None = None  # when given, checked against the frozen chunk


class Retriever(Protocol):
    @property
    def name(self) -> str: ...

    def search(self, query: str, k: int) -> list[Hit]:
        """The ``k`` best chunks, best first."""
        ...


class ApiSemanticRetriever:
    """Phase 7 as the application serves it: ``POST /search`` (exact cosine).

    ``client`` is any object with a Starlette/httpx-style ``post``, normally an
    in-process ``TestClient`` (no network). Document keys are recovered from the
    file names that the corpus was uploaded under.
    """

    name = "semantic-phase7-api"

    def __init__(self, client: Any, key_by_filename: Mapping[str, str]) -> None:  # noqa: ANN401
        self._client = client
        self._key_by_filename = dict(key_by_filename)

    def search(self, query: str, k: int) -> list[Hit]:
        response = self._client.post("/search", json={"query": query, "top_k": k})
        if response.status_code != 200:
            raise RetrievalError(f"/search answered {response.status_code}")
        hits = []
        for item in response.json()["results"]:
            key = self._key_by_filename.get(item["filename"])
            if key is None:
                raise RetrievalError("/search returned a document outside the corpus")
            hits.append(
                Hit((key, item["chunk_index"]), float(item["score"]), item["text"])
            )
        return hits


class InMemorySemanticRetriever:
    """Brute-force cosine search in memory with any ``Embedder``.

    A reference for offline tests and for cross-checking the database path. It is
    not the Phase 7 implementation and must not be used for the baseline.
    """

    name = "semantic-in-memory-reference"

    def __init__(self, embedder: Embedder, chunks: Sequence[CorpusChunk]) -> None:
        self._embedder = embedder
        self._chunks = list(chunks)
        self._vectors = embedder.embed_passages([chunk.text for chunk in self._chunks])

    def search(self, query: str, k: int) -> list[Hit]:
        vector = self._embedder.embed_query(query)
        scores = [_cosine(vector, other) for other in self._vectors]
        order = sorted(
            range(len(self._chunks)), key=lambda i: (-scores[i], self._chunks[i].key)
        )
        return [
            Hit(self._chunks[i].key, scores[i], self._chunks[i].text) for i in order[:k]
        ]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
