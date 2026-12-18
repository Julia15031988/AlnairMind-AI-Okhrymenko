"""Embedding storage and semantic search against real PostgreSQL + pgvector.

A deterministic fake embedder stands in for the model, so these tests are fast
and need no download. Real-model checks are in ``test_real_model.py``.
"""

import math
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.config import Settings
from app.embedding.base import EmbeddingConfig, EmbeddingError
from app.main import create_app
from app.services import processing
from app.validation.common import DOCX_MIME_TYPE, PDF_MIME_TYPE
from tests.factories import make_text_docx, make_text_pdf, para
from tests.fake_embedder import FAKE_CONFIG, FakeEmbedder
from tests.helpers import UPLOAD_URL

PAYMENT = "Оплата послуг здійснюється протягом десяти днів після підписання акта. "
WEATHER = "Weather tomorrow will be sunny with light wind and warm temperature. "
DELIVERY = "Delivery of goods takes five working days to the warehouse address. "


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def make_app(tmp_path: Path, clean_database: str, embedder: FakeEmbedder):  # noqa: ANN201
    def build(**overrides: object) -> FastAPI:
        values: dict[str, object] = {
            "storage_root": tmp_path / "store",
            "database_url": clean_database,
            "chunk_size": 200,
            "chunk_overlap": 40,
        } | overrides
        application = create_app(Settings(**values))  # type: ignore[arg-type]
        application.state.embedder = embedder
        return application

    return build


@pytest.fixture
def application(make_app) -> FastAPI:  # noqa: ANN001
    return make_app()


@pytest.fixture
def client(application: FastAPI) -> Iterator[TestClient]:
    with TestClient(application) as test_client:
        yield test_client


def upload(
    client: TestClient, data: bytes, name: str = "a.pdf", mime: str = PDF_MIME_TYPE
) -> str:
    response = client.post(UPLOAD_URL, files={"file": (name, data, mime)})
    assert response.status_code == 200, response.text
    return response.json()["document_id"]


def ingest(client: TestClient, pages: list[str], name: str = "a.pdf") -> str:
    document_id = upload(client, make_text_pdf(pages), name)
    assert client.post(f"/documents/{document_id}/process").status_code == 200
    return document_id


def embed(client: TestClient, document_id: str) -> dict:  # noqa: ANN401
    response = client.post(f"/documents/{document_id}/embed")
    assert response.status_code == 200, response.text
    return response.json()


def search(client: TestClient, query: str, **extra: object) -> dict:  # noqa: ANN401
    response = client.post("/search", json={"query": query, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def sql(url: str, statement: str, **params: object) -> list[tuple]:  # noqa: ANN401
    engine = create_engine(url)
    with engine.begin() as connection:
        result = connection.execute(text(statement), params)
        rows = [tuple(r) for r in result] if result.returns_rows else []
    engine.dispose()
    return rows


# --- pgvector -----------------------------------------------------------------------


def test_pgvector_extension_and_exact_distance_operator(database_url: str) -> None:
    [(name,)] = sql(
        database_url, "SELECT extname FROM pg_extension WHERE extname = 'vector'"
    )
    assert name == "vector"
    [(distance,)] = sql(database_url, "SELECT '[1,0,0]'::vector <=> '[0,1,0]'::vector")
    assert distance == 1.0
    [(columns,)] = sql(
        database_url,
        "SELECT atttypmod FROM pg_attribute"
        " WHERE attrelid = 'chunk_embeddings'::regclass"
        " AND attname = 'embedding'",
    )
    assert columns == 384
    # No approximate index in the MVP: search is exact.
    assert (
        sql(
            database_url,
            "SELECT 1 FROM pg_indexes"
            " WHERE indexdef ILIKE '%hnsw%' OR indexdef ILIKE '%ivfflat%'",
        )
        == []
    )


# --- embedding ----------------------------------------------------------------------


def test_embed_stores_one_normalized_vector_per_chunk(
    client: TestClient, clean_database: str, embedder: FakeEmbedder
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    chunks = client.get(f"/documents/{document_id}/chunks").json()["chunks"]

    result = embed(client, document_id)

    assert result["reused"] is False and result["chunk_count"] == len(chunks) > 2
    assert (result["model_name"], result["model_revision"], result["dimension"]) == (
        "fake/bag-of-words",
        "r1",
        384,
    )
    rows = sql(
        clean_database,
        "SELECT c.chunk_index, vector_dims(ce.embedding), ce.embedding <=> ce.embedding"
        " FROM chunk_embeddings ce JOIN chunks c ON c.id = ce.chunk_id"
        " WHERE ce.document_id = :d ORDER BY c.chunk_index",
        d=document_id,
    )
    assert [r[0] for r in rows] == list(range(len(chunks)))
    assert {r[1] for r in rows} == {384}
    assert all(abs(r[2]) < 1e-6 for r in rows)
    [(signature, chunked_with, count)] = sql(
        clean_database,
        "SELECT config_signature, chunked_with, chunk_count FROM document_embeddings"
        " WHERE document_id = :d",
        d=document_id,
    )
    assert signature == FAKE_CONFIG.signature
    assert chunked_with == "structure-v1:200:40" and count == len(chunks)
    # The chunk texts, not other text, were embedded; the embedder adds prefixes.
    assert embedder.passage_calls == [[c["text"] for c in chunks]]


def test_repeated_embedding_is_idempotent(
    client: TestClient, clean_database: str, embedder: FakeEmbedder
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    embed(client, document_id)
    before = sql(
        clean_database,
        "SELECT chunk_id, embedding::text FROM chunk_embeddings ORDER BY 1",
    )
    stamp = sql(clean_database, "SELECT embedded_at FROM document_embeddings")

    again = embed(client, document_id)

    assert again["reused"] is True
    assert len(embedder.passage_calls) == 1  # no second inference
    assert (
        sql(
            clean_database,
            "SELECT chunk_id, embedding::text FROM chunk_embeddings ORDER BY 1",
        )
        == before
    )
    assert sql(clean_database, "SELECT embedded_at FROM document_embeddings") == stamp


def test_embed_errors(client: TestClient) -> None:
    missing = client.post(f"/documents/{uuid.uuid4()}/embed")
    assert missing.status_code == 404 and missing.json()["code"] == "document_not_found"
    assert client.post("/documents/nope/embed").status_code == 422

    unprocessed = upload(client, make_text_pdf(["x"]))
    response = client.post(f"/documents/{unprocessed}/embed")
    assert (response.status_code, response.json()["code"]) == (
        409,
        "document_not_processed",
    )


def test_documents_without_chunks_cannot_be_embedded(client: TestClient) -> None:
    from tests.factories import make_pdf

    blank = upload(client, make_pdf())
    client.post(f"/documents/{blank}/process")
    response = client.post(f"/documents/{blank}/embed")
    assert (response.status_code, response.json()["code"]) == (
        409,
        "document_not_processed",
    )


def test_chunk_over_the_token_limit_is_an_error_and_stores_nothing(
    application: FastAPI,
    client: TestClient,
    clean_database: str,
    embedder: FakeEmbedder,
) -> None:
    embedder.max_words = 3
    document_id = ingest(client, [PAYMENT * 3])

    response = client.post(f"/documents/{document_id}/embed")

    assert (response.status_code, response.json()["code"]) == (422, "input_too_long")
    assert (
        "ALNAIR" not in response.json()["detail"]
        or "CHUNK_SIZE" in response.json()["detail"]
    )
    assert sql(clean_database, "SELECT count(*) FROM chunk_embeddings") == [(0,)]
    assert sql(clean_database, "SELECT count(*) FROM document_embeddings") == [(0,)]


def test_embedding_failure_is_503_and_keeps_the_previous_vectors(
    client: TestClient,
    clean_database: str,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    embed(client, document_id)
    before = sql(
        clean_database,
        "SELECT chunk_id, embedding::text FROM chunk_embeddings ORDER BY 1",
    )
    # A different revision forces recomputation, which then fails.
    other = FakeEmbedder(EmbeddingConfig("fake/bag-of-words", "r2", 384))

    def broken(texts):  # noqa: ANN001, ANN202
        raise EmbeddingError("CUDA out of memory at C:\\secret")

    monkeypatch.setattr(other, "embed_passages", broken)
    client.app.state.embedder = other  # type: ignore[attr-defined]
    response = client.post(f"/documents/{document_id}/embed")

    assert response.status_code == 503
    assert response.json()["code"] == "embedding_unavailable"
    assert "secret" not in response.text and "CUDA" not in response.text
    assert (
        sql(
            clean_database,
            "SELECT chunk_id, embedding::text FROM chunk_embeddings ORDER BY 1",
        )
        == before
    )


def test_new_model_revision_replaces_the_vectors(
    client: TestClient, clean_database: str
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    embed(client, document_id)
    client.app.state.embedder = FakeEmbedder(  # type: ignore[attr-defined]
        EmbeddingConfig("fake/bag-of-words", "r2", 384)
    )

    result = embed(client, document_id)

    assert result["reused"] is False and result["model_revision"] == "r2"
    assert (
        sql(
            clean_database,
            "SELECT model_revision, config_signature FROM document_embeddings",
        )[0][0]
        == "r2"
    )
    assert sql(clean_database, "SELECT count(*) FROM document_embeddings") == [(1,)]


def test_embedding_while_chunks_change_is_a_conflict(
    make_app,
    client: TestClient,
    clean_database: str,
    embedder: FakeEmbedder,  # noqa: ANN001
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    real = embedder.embed_passages

    def rechunk_meanwhile(texts):  # noqa: ANN001, ANN202
        vectors = real(texts)
        with TestClient(make_app(chunk_size=100, chunk_overlap=10)) as other:
            assert other.post(f"/documents/{document_id}/process").status_code == 200
        return vectors

    embedder.embed_passages = rechunk_meanwhile  # type: ignore[method-assign]
    response = client.post(f"/documents/{document_id}/embed")

    assert (response.status_code, response.json()["code"]) == (409, "concurrent_change")
    assert sql(clean_database, "SELECT count(*) FROM chunk_embeddings") == [(0,)]


# --- staleness ------------------------------------------------------------------------


def test_rechunking_makes_embeddings_stale_and_removes_them(
    make_app,
    client: TestClient,
    clean_database: str,  # noqa: ANN001
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    embed(client, document_id)
    assert search(client, "оплата послуг")["results"]

    with TestClient(make_app(chunk_size=100, chunk_overlap=10)) as other:
        other.post(f"/documents/{document_id}/process")
        # The old record is removed with the old chunks, not just hidden.
        assert sql(clean_database, "SELECT count(*) FROM document_embeddings") == [(0,)]
        assert search(other, "оплата послуг")["results"] == []  # stale: not searched
        assert search(other, "оплата послуг")["indexed_documents"] == 0
        response = other.post(
            "/search", json={"query": "x", "document_id": document_id}
        )
        assert (response.status_code, response.json()["code"]) == (
            409,
            "document_not_indexed",
        )
        assert embed(other, document_id)["reused"] is False

    assert sql(clean_database, "SELECT count(*) FROM chunk_embeddings") != [(0,)]


def test_vectors_of_another_model_are_never_searched(client: TestClient) -> None:
    document_id = ingest(client, [PAYMENT * 4])
    embed(client, document_id)
    client.app.state.embedder = FakeEmbedder(  # type: ignore[attr-defined]
        EmbeddingConfig("fake/bag-of-words", "r2", 384)
    )
    body = search(client, "оплата")
    assert body["results"] == [] and body["indexed_documents"] == 0


def test_a_tampered_chunking_marker_hides_the_document(
    client: TestClient, clean_database: str
) -> None:
    document_id = ingest(client, [PAYMENT * 4])
    embed(client, document_id)
    sql(clean_database, "UPDATE document_embeddings SET chunked_with = 'old'")
    assert search(client, "оплата")["results"] == []


def test_new_extraction_removes_embeddings(
    client: TestClient, clean_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = ingest(client, [PAYMENT * 4])
    embed(client, document_id)
    monkeypatch.setattr(processing, "EXTRACTOR_VERSION", 2)
    client.post(f"/documents/{document_id}/process")
    assert sql(clean_database, "SELECT count(*) FROM chunk_embeddings") == [(0,)]
    assert sql(clean_database, "SELECT count(*) FROM document_embeddings") == [(0,)]


# --- search ---------------------------------------------------------------------


@pytest.fixture
def library(client: TestClient) -> dict[str, str]:
    ids = {
        "payment": ingest(
            client, [PAYMENT * 3, PAYMENT + "Другий аркуш."], "договір.pdf"
        ),
        "weather": ingest(client, [WEATHER * 4], "weather.pdf"),
        "delivery": ingest(client, [DELIVERY * 4], "delivery.pdf"),
    }
    docx = (
        para("Умови оплати", "Heading1")
        + para(PAYMENT * 2)
        + para("Доставка", "Heading2")
        + para(DELIVERY * 2)
    )
    ids["docx"] = upload(client, make_text_docx(docx), "умови.docx", DOCX_MIME_TYPE)
    client.post(f"/documents/{ids['docx']}/process")
    for document_id in ids.values():
        embed(client, document_id)
    return ids


def test_results_are_ordered_by_similarity(
    client: TestClient, library: dict[str, str]
) -> None:
    body = search(client, "Оплата послуг протягом десяти днів", top_k=10)

    scores = [hit["score"] for hit in body["results"]]
    assert scores == sorted(scores, reverse=True)
    assert all(-1.0 <= s <= 1.0 for s in scores)
    assert body["results"][0]["document_id"] in {library["payment"], library["docx"]}
    assert body["results"][0]["score"] > 0.5
    unrelated = [h for h in body["results"] if h["document_id"] == library["weather"]]
    assert unrelated and unrelated[0]["score"] < body["results"][0]["score"] / 2
    assert body["indexed_documents"] == 4 and body["query"].startswith("Оплата")


def test_english_query_finds_english_chunks(
    client: TestClient, library: dict[str, str]
) -> None:
    body = search(client, "sunny weather and warm temperature", top_k=3)
    assert {h["document_id"] for h in body["results"][:2]} == {library["weather"]}


def test_top_k_limits_results(client: TestClient, library: dict[str, str]) -> None:
    assert len(search(client, "оплата", top_k=1)["results"]) == 1
    assert len(search(client, "оплата", top_k=3)["results"]) == 3
    assert len(search(client, "оплата")["results"]) == 5  # the default


def test_filter_by_document(client: TestClient, library: dict[str, str]) -> None:
    body = search(client, "оплата послуг", top_k=20, document_id=library["delivery"])
    assert body["indexed_documents"] == 1
    assert body["results"] and {h["document_id"] for h in body["results"]} == {
        library["delivery"]
    }
    chunks = client.get(f"/documents/{library['delivery']}/chunks").json()[
        "chunk_count"
    ]
    assert len(body["results"]) == chunks


def test_source_references_are_preserved(
    client: TestClient, library: dict[str, str]
) -> None:
    pdf_hits = search(client, "Другий аркуш", top_k=20, document_id=library["payment"])[
        "results"
    ]
    page_two = [h for h in pdf_hits if h["page_end"] == 2]
    assert page_two and all(h["filename"] == "договір.pdf" for h in pdf_hits)
    assert all(h["page_start"] is not None and h["headings"] == [] for h in pdf_hits)

    docx_hits = search(
        client, "доставка товарів", top_k=20, document_id=library["docx"]
    )["results"]
    assert all(h["page_start"] is None and h["page_end"] is None for h in docx_hits)
    assert any(h["headings"] == ["Умови оплати", "Доставка"] for h in docx_hits)
    stored = {
        c["chunk_index"]: c
        for c in client.get(f"/documents/{library['docx']}/chunks").json()["chunks"]
    }
    for hit in docx_hits:
        original = stored[hit["chunk_index"]]
        assert hit["text"] == original["text"]
        assert (hit["block_start"], hit["block_end"]) == (
            original["block_start"],
            original["block_end"],
        )


def test_search_matches_a_brute_force_computation(
    client: TestClient,
    library: dict[str, str],
    clean_database: str,
    embedder: FakeEmbedder,
) -> None:
    query = "оплата послуг після підписання"
    q = embedder.embed_query(query)
    rows = sql(
        clean_database,
        "SELECT c.document_id::text, c.chunk_index, ce.embedding::text"
        " FROM chunk_embeddings ce JOIN chunks c ON c.id = ce.chunk_id",
    )
    expected = sorted(
        (
            (
                sum(
                    a * b
                    for a, b in zip(
                        q, [float(x) for x in vec.strip("[]").split(",")], strict=True
                    )
                ),
                doc,
                index,
            )
            for doc, index, vec in rows
        ),
        key=lambda item: (-round(item[0], 6), item[1], item[2]),
    )[:8]

    hits = search(client, query, top_k=8)["results"]

    assert [(h["document_id"], h["chunk_index"]) for h in hits] == [
        (d, i) for _, d, i in expected
    ]
    for hit, (score, _, _) in zip(hits, expected, strict=True):
        assert math.isclose(hit["score"], score, abs_tol=1e-5)


def test_documents_without_embeddings_are_ignored(
    client: TestClient, library: dict[str, str]
) -> None:
    extra = ingest(
        client, ["Оплата послуг оплата послуг оплата послуг " * 3], "new.pdf"
    )
    body = search(client, "оплата послуг", top_k=50)
    assert extra not in {h["document_id"] for h in body["results"]}
    assert body["indexed_documents"] == 4


def test_search_with_nothing_indexed_is_empty(client: TestClient) -> None:
    assert search(client, "anything") | {} == {
        "query": "anything",
        "top_k": 5,
        "indexed_documents": 0,
        "results": [],
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"query": ""},
        {"query": "   \n\t "},
        {"query": "x" * 2001},
        {"query": "ok", "top_k": 0},
        {"query": "ok", "top_k": 51},
        {"query": "ok", "top_k": "many"},
        {"query": "ok", "document_id": "nope"},
        {"query": "ok", "unexpected": 1},
        {},
    ],
)
def test_invalid_search_requests_are_rejected(
    client: TestClient, payload: dict
) -> None:  # noqa: ANN401
    assert client.post("/search", json=payload).status_code == 422


def test_unknown_filter_document_and_unindexed_filter(client: TestClient) -> None:
    unknown = client.post(
        "/search", json={"query": "x", "document_id": str(uuid.uuid4())}
    )
    assert (unknown.status_code, unknown.json()["code"]) == (404, "document_not_found")
    document_id = ingest(client, [PAYMENT])
    unindexed = client.post("/search", json={"query": "x", "document_id": document_id})
    assert (unindexed.status_code, unindexed.json()["code"]) == (
        409,
        "document_not_indexed",
    )


def test_query_over_the_token_limit_is_rejected(
    client: TestClient, embedder: FakeEmbedder
) -> None:
    embedder.max_words = 5
    response = client.post("/search", json={"query": "one two three four five six"})
    assert (response.status_code, response.json()["code"]) == (422, "input_too_long")


def test_query_embedding_failure_is_503(
    client: TestClient, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(text: str) -> list[float]:
        raise EmbeddingError("boom")

    monkeypatch.setattr(embedder, "embed_query", broken)
    response = client.post("/search", json={"query": "x"})
    assert (response.status_code, response.json()["code"]) == (
        503,
        "embedding_unavailable",
    )
    assert "boom" not in response.text


def test_query_is_stripped_and_prefixed_by_the_embedder(
    client: TestClient, embedder: FakeEmbedder
) -> None:
    search(client, "  оплата  ")
    assert embedder.query_calls == ["оплата"]


def test_without_a_database_search_and_embed_answer_503(tmp_path: Path) -> None:
    application = create_app(Settings(storage_root=tmp_path / "s"))
    application.state.embedder = FakeEmbedder()
    with TestClient(application) as client:
        document_id = upload(client, make_text_pdf(["x"]))
        assert (
            client.post("/search", json={"query": "x"}).json()["code"]
            == "database_unavailable"
        )
        assert client.post(f"/documents/{document_id}/embed").status_code == 503


def test_the_model_is_not_loaded_at_startup(tmp_path: Path) -> None:
    application = create_app(Settings(storage_root=tmp_path / "s"))
    with TestClient(application):
        assert application.state.embedder.loaded is False


def test_slot_is_released(application: FastAPI, client: TestClient) -> None:
    document_id = ingest(client, [PAYMENT])
    embed(client, document_id)
    search(client, "оплата")
    assert application.state.embedding_limiter.borrowed_tokens == 0


def test_same_chunker_but_replaced_chunks_is_a_conflict(
    client: TestClient,
    clean_database: str,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = ingest(client, [PAYMENT * 6])
    real = embedder.embed_passages

    def reprocess_meanwhile(texts):  # noqa: ANN001, ANN202
        vectors = real(texts)
        monkeypatch.setattr(processing, "EXTRACTOR_VERSION", 99)
        assert client.post(f"/documents/{document_id}/process").status_code == 200
        return vectors

    embedder.embed_passages = reprocess_meanwhile  # type: ignore[method-assign]
    response = client.post(f"/documents/{document_id}/embed")

    # Same chunker signature, but the chunks are new rows: old vectors must not be
    # attached to them.
    assert (response.status_code, response.json()["code"]) == (409, "concurrent_change")
    assert sql(clean_database, "SELECT count(*) FROM chunk_embeddings") == [(0,)]
