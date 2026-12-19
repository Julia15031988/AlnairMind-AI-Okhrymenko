"""The evaluation runner and report, offline, with the fake embedder.

The in-memory retriever is a stand-in: these tests check the machinery (raw
results, consistency checks, report structure), not retrieval quality. Held-out
queries are never searched here.
"""

import json
from functools import cache
from pathlib import Path

import pytest

from eval import run as run_module
from eval.dataset import dataset_dir, load_corpus, load_queries, read_manifest
from eval.metrics import METRIC_NAMES
from eval.pipeline import chunk_lookup, index_corpus, resolve_queries
from eval.report import ReportError, build_report, format_table
from eval.retrievers import Hit, InMemorySemanticRetriever, RetrievalError
from eval.runner import TOP_K, read_raw, run_queries, write_raw
from eval.setup import frozen_pipeline
from tests.fake_embedder import FakeEmbedder

DIRECTORY = dataset_dir("v1")


@cache
def setup():  # noqa: ANN201
    corpus = load_corpus(DIRECTORY)
    chunker, limits = frozen_pipeline(read_manifest(DIRECTORY)["pipeline"])
    indexed = index_corpus(corpus, chunker, limits)
    queries = load_queries(DIRECTORY, "dev", corpus)
    chunks = chunk_lookup(indexed)
    retriever = InMemorySemanticRetriever(
        FakeEmbedder(max_words=1000), list(chunks.values())
    )
    return corpus, indexed, queries, chunks, retriever


def records(passes: int = 2):  # noqa: ANN201
    _, _, queries, chunks, retriever = setup()
    return run_queries(retriever, queries, chunks, passes=passes, warmup=1)


def test_run_records_every_query_in_every_pass() -> None:
    _, _, queries, _, _ = setup()
    result = records(passes=2)
    assert len(result) == 2 * len(queries)
    assert {r["pass"] for r in result} == {0, 1}
    assert all(len(r["results"]) == TOP_K and r["latency_ms"] >= 0 for r in result)


def test_latency_uses_the_given_clock_and_skips_warmup() -> None:
    _, _, queries, chunks, retriever = setup()
    ticks = iter(range(0, 10_000))
    result = run_queries(
        retriever,
        queries[:3],
        chunks,
        passes=1,
        warmup=2,
        clock=lambda: next(ticks) / 1000,
    )
    assert [r["latency_ms"] for r in result] == [1.0, 1.0, 1.0]
    assert len(result) == 3  # warm-up searches are not recorded


def test_report_structure_and_negative_queries_are_separate() -> None:
    corpus, indexed, queries, _, _ = setup()
    report = build_report(resolve_queries(queries, indexed), records(), corpus.by_key())
    assert (report["n_queries"], report["n_positive"], report["n_negative"]) == (
        60,
        51,
        9,
    )
    assert set(report["overall"]) == {"n", *METRIC_NAMES}
    assert report["overall"]["n"] == 51
    for name in METRIC_NAMES:
        entry = report["overall"][name]
        assert 0.0 <= entry["ci95"][0] <= entry["mean"] <= entry["ci95"][1] <= 1.0
    assert report["negative_queries"]["n"] == 9
    assert set(report["slices"]) == {
        "query_type",
        "query_language",
        "document_language",
        "document_format",
    }
    assert set(report["slices"]["query_type"]) == {"exact", "paraphrase", "cross_lang"}
    assert report["latency_ms"]["count"] == 120.0
    assert report["unstable_queries"] == []
    assert "recall@5" in format_table(report)


def test_report_is_deterministic_for_the_same_raw_results() -> None:
    corpus, indexed, queries, _, _ = setup()
    resolved = resolve_queries(queries, indexed)
    raw = records()
    assert build_report(resolved, raw, corpus.by_key()) == build_report(
        resolved, raw, corpus.by_key()
    )


def test_a_known_ranking_gives_known_metrics() -> None:
    corpus, indexed, queries, _, _ = setup()
    resolved = resolve_queries(queries, indexed)
    raw = []
    for entry in resolved:
        results: list[dict] = []
        if entry.items:  # perfect retrieval: first chunk of every item, best first
            for item in sorted(entry.items, key=lambda i: -i.grade):
                doc, index = sorted(item.chunks)[0]
                results.append({"doc": doc, "chunk": index, "score": 1.0})
        else:
            results.append({"doc": "uk-pdf-library-rules", "chunk": 0, "score": 0.6})
        raw.append(
            {
                "query_id": entry.query.id,
                "pass": 0,
                "latency_ms": 1.0,
                "results": results,
            }
        )
    report = build_report(resolved, raw, corpus.by_key())
    overall = report["overall"]
    for name in METRIC_NAMES:
        if name not in {"recall@1", "hit_rate@1"}:  # two-item queries cannot reach 1
            assert overall[name]["mean"] == pytest.approx(1.0), name
    assert overall["hit_rate@1"]["mean"] == pytest.approx(1.0)
    assert overall["recall@1"]["mean"] < 1.0
    assert report["negative_queries"]["top1_score_median"] == 0.6


def test_report_rejects_results_that_do_not_match_the_dataset() -> None:
    corpus, indexed, queries, _, _ = setup()
    resolved = resolve_queries(queries, indexed)
    with pytest.raises(ReportError):
        build_report(
            resolved,
            [r for r in records() if r["query_id"] != queries[0].id],
            corpus.by_key(),
        )


def test_unstable_rankings_are_reported() -> None:
    corpus, indexed, queries, _, _ = setup()
    raw = records()
    changed = next(r for r in raw if r["pass"] == 1)
    changed["results"] = list(reversed(changed["results"]))
    report = build_report(resolve_queries(queries, indexed), raw, corpus.by_key())
    assert report["unstable_queries"] == [changed["query_id"]]


class WrongText:
    name = "wrong"

    def search(self, query: str, k: int) -> list[Hit]:
        return [Hit(("uk-pdf-library-rules", 0), 1.0, "not the frozen chunk text")]


class UnknownChunk:
    name = "unknown"

    def search(self, query: str, k: int) -> list[Hit]:
        return [Hit(("uk-pdf-library-rules", 999), 1.0)]


@pytest.mark.parametrize("retriever", [WrongText(), UnknownChunk()])
def test_a_retriever_that_searched_another_index_is_stopped(retriever) -> None:  # noqa: ANN001
    _, _, queries, chunks, _ = setup()
    with pytest.raises(RetrievalError):
        run_queries(retriever, queries[:1], chunks, passes=1, warmup=0)


def test_raw_results_are_written_once_and_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "raw_results.jsonl"
    data = records(passes=1)
    write_raw(path, data)
    assert read_raw(path) == json.loads(json.dumps(data))
    with pytest.raises(FileExistsError):
        write_raw(path, data)


def test_heldout_needs_an_explicit_confirmation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        run_module.main(
            ["--split", "heldout", "--server-url", "postgresql+psycopg://x"]
        )
        == 2
    )
    assert "--confirm-heldout" in capsys.readouterr().out
    assert run_module.main(["--split", "dev"]) == 2  # no server URL
