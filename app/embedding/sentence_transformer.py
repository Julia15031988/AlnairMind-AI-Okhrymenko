"""Local embeddings with Sentence Transformers (PyTorch).

The model is loaded on first use, once, and reused. PyTorch and Sentence
Transformers are imported only then, so the application starts without them.
Blocking and heavy: call through a worker thread (``embedding_limiter``).
"""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.embedding.base import EmbeddingConfig, EmbeddingError, InputTooLongError

logger = logging.getLogger("app.embedding")


@dataclass
class LoadedModel:
    """What the embedder needs from a loaded model (replaceable in tests)."""

    encode: Callable[[list[str], int], list[list[float]]]
    count_tokens: Callable[[list[str]], list[int]]
    max_tokens: int
    dimension: int
    device: str


def resolve_device(requested: str, cuda_available: bool) -> str:
    """``auto`` uses CUDA when present; an unavailable ``cuda`` falls back to CPU."""
    if requested == "cpu":
        return "cpu"
    if cuda_available:
        return "cuda"
    if requested == "cuda":
        logger.warning("CUDA was requested but is not available; using the CPU.")
    return "cpu"


def dimension_of(model: Any) -> int:
    """Renamed in newer Sentence Transformers; accept both names."""
    getter = getattr(model, "get_embedding_dimension", None)
    return int((getter or model.get_sentence_embedding_dimension)())


def load_sentence_transformer(
    config: EmbeddingConfig, requested_device: str
) -> LoadedModel:
    import torch
    from sentence_transformers import SentenceTransformer

    device = resolve_device(requested_device, torch.cuda.is_available())
    try:
        model = SentenceTransformer(
            config.model_name, revision=config.revision, device=device
        )
    except Exception as error:
        if device == "cpu":
            raise
        logger.warning(
            "Loading on %s failed (%s); using the CPU.", device, type(error).__name__
        )
        device = "cpu"
        model = SentenceTransformer(
            config.model_name, revision=config.revision, device=device
        )
    model.eval()
    tokenizer = model.tokenizer

    def encode(texts: list[str], batch_size: int) -> list[list[float]]:
        with torch.inference_mode():
            vectors = model.encode(
                texts,
                batch_size=batch_size,
                normalize_embeddings=config.normalized,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        return [[float(x) for x in row] for row in vectors]

    def count_tokens(texts: list[str]) -> list[int]:
        encoded = tokenizer(texts, add_special_tokens=True, truncation=False)
        return [len(ids) for ids in encoded["input_ids"]]

    return LoadedModel(
        encode=encode,
        count_tokens=count_tokens,
        max_tokens=int(model.max_seq_length),
        dimension=dimension_of(model),
        device=device,
    )


Loader = Callable[[EmbeddingConfig, str], LoadedModel]


class SentenceTransformerEmbedder:
    def __init__(
        self,
        config: EmbeddingConfig,
        *,
        device: str = "auto",
        batch_size: int = 32,
        loader: Loader = load_sentence_transformer,
    ) -> None:
        self._config = config
        self._device = device
        self._batch_size = batch_size
        self._loader = loader
        self._model: LoadedModel | None = None
        self._lock = threading.Lock()

    @property
    def config(self) -> EmbeddingConfig:
        return self._config

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _get_model(self) -> LoadedModel:
        with self._lock:
            if self._model is None:
                try:
                    model = self._loader(self._config, self._device)
                except Exception as error:
                    logger.error(
                        "Embedding model failed to load: %s", type(error).__name__
                    )
                    raise EmbeddingError(
                        "The embedding model is unavailable."
                    ) from None
                if model.dimension != self._config.dimension:
                    raise EmbeddingError("The model has an unexpected dimension.")
                logger.info("Embedding model loaded on %s.", model.device)
                self._model = model
            return self._model

    @property
    def device(self) -> str | None:
        return self._model.device if self._model else None

    def _embed(self, texts: Sequence[str], prefix: str) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        prefixed = [prefix + text for text in texts]
        try:
            counts = model.count_tokens(prefixed)
        except Exception as error:
            logger.error("Tokenization failed: %s", type(error).__name__)
            raise EmbeddingError("The embedding model failed.") from None
        too_long = [i for i, count in enumerate(counts) if count > model.max_tokens]
        if too_long:
            # Truncating would silently drop text from the index.
            raise InputTooLongError(too_long, model.max_tokens)
        try:
            return model.encode(prefixed, self._batch_size)
        except Exception as error:
            logger.error("Embedding failed: %s", type(error).__name__)
            raise EmbeddingError("The embedding model failed.") from None

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(texts, self._config.passage_prefix)

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], self._config.query_prefix)[0]
