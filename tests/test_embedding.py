"""The embedder: prefixes, batching, token limits, device, lazy loading.

No real model or PyTorch is needed: the loader is replaced, and for the default
loader fake ``torch`` and ``sentence_transformers`` modules are injected.
"""

import sys
import threading
import types
from typing import Any

import pytest

from app.config import Settings
from app.embedding.base import EmbeddingConfig, EmbeddingError, InputTooLongError
from app.embedding.sentence_transformer import (
    LoadedModel,
    SentenceTransformerEmbedder,
    load_sentence_transformer,
    resolve_device,
)
from tests.fake_embedder import FakeEmbedder

CONFIG = EmbeddingConfig("org/model", "abc123", 4)


def fake_loader(max_tokens: int = 10, dimension: int = 4, record: list | None = None):  # noqa: ANN201
    calls: list[Any] = [] if record is None else record

    def loader(config: EmbeddingConfig, device: str) -> LoadedModel:
        calls.append(("load", config.model_name, device))

        def encode(texts: list[str], batch_size: int) -> list[list[float]]:
            calls.append(("encode", list(texts), batch_size))
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

        return LoadedModel(
            encode=encode,
            count_tokens=lambda texts: [len(t.split()) for t in texts],
            max_tokens=max_tokens,
            dimension=dimension,
            device="cpu",
        )

    return loader, calls


def test_configuration_signature_tracks_everything_that_changes_vectors() -> None:
    base = CONFIG.signature
    assert "org/model@abc123" in base and "dim=4" in base
    for changed in (
        EmbeddingConfig("org/other", "abc123", 4),
        EmbeddingConfig("org/model", "def456", 4),
        EmbeddingConfig("org/model", "abc123", 8),
        EmbeddingConfig("org/model", "abc123", 4, normalized=False),
        EmbeddingConfig("org/model", "abc123", 4, query_prefix="q: "),
        EmbeddingConfig("org/model", "abc123", 4, passage_prefix="p: "),
    ):
        assert changed.signature != base


def test_default_settings_pin_the_model_and_revision() -> None:
    settings = Settings()
    assert settings.embedding_model == "intfloat/multilingual-e5-small"
    assert len(settings.embedding_model_revision) == 40
    assert settings.embedding_device == "auto" and settings.embedding_batch_size == 32
    config = EmbeddingConfig("a", "b", 384)
    assert (config.query_prefix, config.passage_prefix) == ("query: ", "passage: ")
    assert config.normalized is True


@pytest.mark.parametrize("value", ["tpu", "", "GPU"])
def test_invalid_device_is_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        Settings(embedding_device=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("size", [0, -1, 1025])
def test_invalid_batch_size_is_rejected(size: int) -> None:
    with pytest.raises(ValueError):
        Settings(embedding_batch_size=size)


def test_e5_prefixes_are_added_by_the_embedder() -> None:
    loader, calls = fake_loader()
    embedder = SentenceTransformerEmbedder(CONFIG, loader=loader, batch_size=7)

    embedder.embed_passages(["alpha", "beta"])
    embedder.embed_query("gamma")

    encodes = [c for c in calls if c[0] == "encode"]
    assert encodes[0] == ("encode", ["passage: alpha", "passage: beta"], 7)
    assert encodes[1] == ("encode", ["query: gamma"], 7)


def test_model_is_loaded_lazily_once_and_reused() -> None:
    loader, calls = fake_loader()
    embedder = SentenceTransformerEmbedder(CONFIG, device="cpu", loader=loader)
    assert calls == [] and embedder.loaded is False and embedder.device is None
    assert embedder.embed_passages([]) == []
    assert calls == []  # nothing to embed: still nothing loaded

    for _ in range(3):
        embedder.embed_query("x")

    assert [c for c in calls if c[0] == "load"] == [("load", "org/model", "cpu")]
    assert embedder.loaded and embedder.device == "cpu"


def test_concurrent_first_use_loads_once() -> None:
    loader, calls = fake_loader()
    embedder = SentenceTransformerEmbedder(CONFIG, loader=loader)
    threads = [
        threading.Thread(target=embedder.embed_query, args=("x",)) for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len([c for c in calls if c[0] == "load"]) == 1


def test_inputs_over_the_token_limit_are_rejected_not_truncated() -> None:
    loader, calls = fake_loader(max_tokens=5)
    embedder = SentenceTransformerEmbedder(CONFIG, loader=loader)
    # "passage: " adds one token (whitespace counting), so 4 words is the maximum.
    ok = "one two three four"
    too_long = "one two three four five"

    assert len(embedder.embed_passages([ok])) == 1
    calls.clear()
    with pytest.raises(InputTooLongError) as caught:
        embedder.embed_passages([ok, too_long, ok, too_long])
    assert caught.value.indices == [1, 3] and caught.value.limit == 5
    assert "five" not in str(caught.value)
    assert not [c for c in calls if c[0] == "encode"]  # nothing was embedded

    with pytest.raises(InputTooLongError):
        embedder.embed_query(too_long)


def test_load_failure_is_an_embedding_error_without_details() -> None:
    def broken(config: EmbeddingConfig, device: str) -> LoadedModel:
        raise OSError("C:\\secret\\path not found")

    embedder = SentenceTransformerEmbedder(CONFIG, loader=broken)
    for _ in range(2):  # a failed load is retried, not cached
        with pytest.raises(EmbeddingError) as caught:
            embedder.embed_query("x")
        assert "secret" not in str(caught.value)
    assert embedder.loaded is False


def test_inference_failure_is_an_embedding_error() -> None:
    def loader(config: EmbeddingConfig, device: str) -> LoadedModel:
        def encode(texts: list[str], batch_size: int) -> list[list[float]]:
            raise RuntimeError("CUDA out of memory at C:\\x")

        return LoadedModel(encode, lambda t: [1] * len(t), 10, 4, "cuda")

    with pytest.raises(EmbeddingError) as caught:
        SentenceTransformerEmbedder(CONFIG, loader=loader).embed_query("x")
    assert "CUDA" not in str(caught.value)


def test_wrong_model_dimension_is_refused() -> None:
    loader, _ = fake_loader(dimension=8)
    with pytest.raises(EmbeddingError):
        SentenceTransformerEmbedder(CONFIG, loader=loader).embed_query("x")


@pytest.mark.parametrize(
    ("requested", "cuda", "expected"),
    [
        ("auto", True, "cuda"),
        ("auto", False, "cpu"),
        ("cuda", True, "cuda"),
        ("cuda", False, "cpu"),
        ("cpu", True, "cpu"),
        ("cpu", False, "cpu"),
    ],
)
def test_device_resolution_with_cpu_fallback(
    requested: str, cuda: bool, expected: str
) -> None:
    assert resolve_device(requested, cuda) == expected


# --- the default loader, with fake torch and sentence_transformers ----------------


class FakeInferenceMode:
    entered = 0
    active = False

    def __enter__(self) -> None:
        FakeInferenceMode.entered += 1
        FakeInferenceMode.active = True

    def __exit__(self, *args: object) -> None:
        FakeInferenceMode.active = False


def install_fakes(
    monkeypatch: pytest.MonkeyPatch, *, cuda: bool, fail_on_cuda: bool = False
) -> dict[str, Any]:
    seen: dict[str, Any] = {"inits": [], "encodes": [], "eval": 0}

    class FakeModel:
        max_seq_length = 512

        def __init__(self, name: str, revision: str, device: str) -> None:
            if fail_on_cuda and device == "cuda":
                raise RuntimeError("no kernel image")
            seen["inits"].append((name, revision, device))
            self.tokenizer = lambda texts, **kw: {
                "input_ids": [[0] * len(t.split()) for t in texts]
            }

        def eval(self) -> None:
            seen["eval"] += 1

        def get_sentence_embedding_dimension(self) -> int:
            return 384

        def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
            seen["encodes"].append((texts, kwargs, FakeInferenceMode.active))
            return [[0.5] * 384 for _ in texts]

    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda)  # type: ignore[attr-defined]
    torch.inference_mode = FakeInferenceMode  # type: ignore[attr-defined]
    st = types.ModuleType("sentence_transformers")
    st.SentenceTransformer = FakeModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    return seen


def test_default_loader_uses_eval_inference_mode_and_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = install_fakes(monkeypatch, cuda=True)
    config = EmbeddingConfig("intfloat/multilingual-e5-small", "rev", 384)
    embedder = SentenceTransformerEmbedder(config, batch_size=16)

    vectors = embedder.embed_passages(["hello world"])

    assert seen["inits"] == [("intfloat/multilingual-e5-small", "rev", "cuda")]
    assert seen["eval"] == 1
    texts, kwargs, in_inference_mode = seen["encodes"][0]
    assert texts == ["passage: hello world"]
    assert kwargs["batch_size"] == 16 and kwargs["normalize_embeddings"] is True
    assert kwargs["show_progress_bar"] is False
    assert in_inference_mode is True and FakeInferenceMode.active is False
    assert len(vectors[0]) == 384 and embedder.device == "cuda"


def test_default_loader_falls_back_to_the_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = install_fakes(monkeypatch, cuda=False)
    embedder = SentenceTransformerEmbedder(CONFIG_384, device="cuda")
    embedder.embed_query("x")
    assert seen["inits"][0][2] == "cpu" and embedder.device == "cpu"

    seen = install_fakes(monkeypatch, cuda=True, fail_on_cuda=True)
    embedder = SentenceTransformerEmbedder(CONFIG_384)
    embedder.embed_query("x")
    assert seen["inits"][0][2] == "cpu" and embedder.device == "cpu"


def test_default_loader_without_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = install_fakes(monkeypatch, cuda=False)
    config = EmbeddingConfig("m", "r", 384, normalized=False)
    SentenceTransformerEmbedder(config).embed_query("x")
    assert seen["encodes"][0][1]["normalize_embeddings"] is False


def test_loader_is_importable_without_torch() -> None:
    # The application must start without the optional embedding stack.
    assert callable(load_sentence_transformer)


CONFIG_384 = EmbeddingConfig("m", "r", 384)


def test_fake_embedder_is_normalized_and_deterministic() -> None:
    fake = FakeEmbedder()
    [a] = fake.embed_passages(["Договір про оплату"])
    assert abs(sum(x * x for x in a) - 1) < 1e-9
    assert fake.embed_query("Договір про оплату") == a
    related = sum(
        x * y for x, y in zip(a, fake.embed_query("оплату договору"), strict=True)
    )
    same = sum(
        x * y for x, y in zip(a, fake.embed_query("договір оплату про"), strict=True)
    )
    other = sum(
        x * y for x, y in zip(a, fake.embed_query("sunny weather"), strict=True)
    )
    assert same > other and related >= other
