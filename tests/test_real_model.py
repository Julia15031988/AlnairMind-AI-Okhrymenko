"""Smoke tests with the real multilingual-e5-small model.

Run separately; they download about 470 MB on first use and need the optional
dependencies (requirements-embeddings.txt):

    $env:ALNAIR_RUN_MODEL_TESTS = "1"; python -m pytest tests/test_real_model.py -v

They are skipped otherwise, and CI does not run them (no routine model download).
"""

import math
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.vector import EMBEDDING_DIMENSION
from app.embedding.base import EmbeddingConfig, InputTooLongError
from app.embedding.sentence_transformer import SentenceTransformerEmbedder
from app.main import create_app
from tests.factories import make_text_pdf
from tests.helpers import UPLOAD_URL

# Read at import: the autouse fixture clears ALNAIR_ variables per test.
ENABLED = os.environ.get("ALNAIR_RUN_MODEL_TESTS") == "1"
pytestmark = pytest.mark.skipif(not ENABLED, reason="set ALNAIR_RUN_MODEL_TESTS=1")

SETTINGS = Settings()


@pytest.fixture(scope="module")
def embedder() -> SentenceTransformerEmbedder:
    pytest.importorskip("torch")
    pytest.importorskip("sentence_transformers")
    return SentenceTransformerEmbedder(
        EmbeddingConfig(
            SETTINGS.embedding_model,
            SETTINGS.embedding_model_revision,
            EMBEDDING_DIMENSION,
        ),
        device="auto",
        batch_size=8,
    )


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


PASSAGES = [
    "Оплата послуг здійснюється протягом десяти днів після підписання акта.",
    "Завтра буде сонячно, температура повітря близько двадцяти градусів.",
    "Delivery of the goods takes five working days after the order is confirmed.",
    "Орендар зобов'язаний повернути приміщення у належному стані.",
]


def test_dimension_normalization_and_batching(
    embedder: SentenceTransformerEmbedder,
) -> None:
    vectors = embedder.embed_passages(PASSAGES * 5)  # 20 texts, batches of 8
    assert len(vectors) == 20 and all(len(v) == EMBEDDING_DIMENSION for v in vectors)
    assert all(math.isclose(dot(v, v), 1.0, abs_tol=1e-4) for v in vectors)
    assert vectors[0] == pytest.approx(vectors[4], abs=1e-4)  # same text, any batch
    assert embedder.device in {"cpu", "cuda"}


def test_ukrainian_query_finds_the_right_passage(
    embedder: SentenceTransformerEmbedder,
) -> None:
    passages = embedder.embed_passages(PASSAGES)
    cases = {
        "коли потрібно сплатити за послуги": 0,
        "яка буде погода завтра": 1,
        "how long does shipping take": 2,
        "обов'язки орендаря щодо приміщення": 3,
    }
    for query, expected in cases.items():
        scores = [dot(embedder.embed_query(query), p) for p in passages]
        assert scores.index(max(scores)) == expected, (query, scores)


def test_prefix_changes_the_vector(embedder: SentenceTransformerEmbedder) -> None:
    text = "умови оплати"
    assert dot(embedder.embed_query(text), embedder.embed_passages([text])[0]) < 0.9999


def test_over_long_input_is_rejected_not_truncated(
    embedder: SentenceTransformerEmbedder,
) -> None:
    with pytest.raises(InputTooLongError) as caught:
        embedder.embed_passages(["слово " * 600, "коротко"])
    assert caught.value.indices == [0] and caught.value.limit == 512


def test_end_to_end_with_the_real_model(
    tmp_path: Path, clean_database: str, embedder: SentenceTransformerEmbedder
) -> None:
    settings = Settings(
        storage_root=tmp_path / "s",
        database_url=clean_database,
        chunk_size=300,
        chunk_overlap=50,
    )
    application = create_app(settings)
    application.state.embedder = embedder
    with TestClient(application) as client:
        ids = {}
        for name, text in {
            "pay.pdf": [PASSAGES[0] + " " + PASSAGES[3]],
            "weather.pdf": [PASSAGES[1]],
        }.items():
            response = client.post(
                UPLOAD_URL,
                files={"file": (name, make_text_pdf(text), "application/pdf")},
            )
            ids[name] = response.json()["document_id"]
            client.post(f"/documents/{ids[name]}/process")
            assert client.post(f"/documents/{ids[name]}/embed").status_code == 200
        hits = client.post(
            "/search", json={"query": "строки оплати", "top_k": 2}
        ).json()
    assert hits["results"][0]["document_id"] == ids["pay.pdf"]
    assert hits["results"][0]["page_start"] == 1
    assert hits["results"][0]["score"] > hits["results"][1]["score"]
