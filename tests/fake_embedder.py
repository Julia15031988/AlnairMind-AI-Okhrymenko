"""A deterministic, lightweight embedder for routine tests (no model, no torch).

Texts become hashed bags of words: texts that share words are similar, so search
ordering is meaningful and predictable. It follows the E5 prefix convention.
"""

import hashlib
import math
import re
from collections.abc import Sequence

from app.db.vector import EMBEDDING_DIMENSION
from app.embedding.base import EmbeddingConfig, InputTooLongError

FAKE_CONFIG = EmbeddingConfig(
    model_name="fake/bag-of-words", revision="r1", dimension=EMBEDDING_DIMENSION
)
WORD = re.compile(r"\w+", re.UNICODE)


def _vector(text: str) -> list[float]:
    values = [0.0] * EMBEDDING_DIMENSION
    for word in WORD.findall(text.lower()):
        digest = hashlib.sha256(word.encode()).digest()
        values[int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSION] += 1.0
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


class FakeEmbedder:
    def __init__(
        self, config: EmbeddingConfig = FAKE_CONFIG, max_words: int = 100
    ) -> None:
        self._config = config
        self.max_words = max_words
        self.passage_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    @property
    def config(self) -> EmbeddingConfig:
        return self._config

    def _check(self, texts: Sequence[str]) -> None:
        too_long = [
            i for i, t in enumerate(texts) if len(WORD.findall(t)) > self.max_words
        ]
        if too_long:
            raise InputTooLongError(too_long, self.max_words)

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        self._check(texts)
        self.passage_calls.append(list(texts))
        return [_vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self._check([text])
        self.query_calls.append(text)
        return _vector(text)
