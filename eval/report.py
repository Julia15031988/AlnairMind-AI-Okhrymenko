"""Compute metrics from raw results (and print them as a table).

    python -m eval.report <run directory>

The raw results are only read. The run directory names its dataset version and
split in ``config.json``, so the annotations are resolved again from the dataset.
"""

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.dataset import CorpusDocument
from eval.metrics import (
    METRIC_NAMES,
    QueryMetrics,
    evaluate_query,
    summarize,
    summarize_latency,
    summarize_negative,
)
from eval.pipeline import ChunkKey, ResolvedQuery

BOOTSTRAP_SEED = 20240601


class ReportError(Exception):
    """Raw results do not fit the dataset."""


def _group(records: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        grouped.setdefault(record["query_id"], []).append(record)
    for runs in grouped.values():
        runs.sort(key=lambda record: record["pass"])
    return grouped


def _ranking(record: Mapping[str, Any]) -> list[ChunkKey]:
    return [(item["doc"], item["chunk"]) for item in record["results"]]


def _document_slice(
    resolved: ResolvedQuery, documents: Mapping[str, CorpusDocument], attribute: str
) -> str:
    values = {getattr(documents[item.doc], attribute) for item in resolved.items}
    return values.pop() if len(values) == 1 else "mixed"


def build_report(
    resolved: Sequence[ResolvedQuery],
    records: Sequence[Mapping[str, Any]],
    documents: Mapping[str, CorpusDocument],
    *,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """Overall and per-slice metrics, negative-query scores, latency, stability.

    Quality uses the first pass (rankings of exact search are the same in every
    pass; ``unstable_queries`` lists any query where they were not). Latency uses
    every recorded search.
    """
    grouped = _group(records)
    expected = {item.query.id for item in resolved}
    if set(grouped) != expected:
        raise ReportError("The raw results do not cover exactly the dataset queries.")

    positive: list[tuple[ResolvedQuery, QueryMetrics]] = []
    negative_scores: list[float] = []
    negative_empty = 0
    for item in resolved:
        runs = grouped[item.query.id]
        first = runs[0]
        if item.items:
            positive.append((item, evaluate_query(_ranking(first), item.items)))
        elif first["results"]:
            negative_scores.append(float(first["results"][0]["score"]))
        else:
            negative_empty += 1

    slices: dict[str, dict[str, Any]] = {}
    keys = {
        "query_type": lambda r: r.query.type,
        "query_language": lambda r: r.query.language,
        "document_language": lambda r: _document_slice(r, documents, "language"),
        "document_format": lambda r: _document_slice(r, documents, "format"),
    }
    for name, label in keys.items():
        groups: dict[str, list[QueryMetrics]] = {}
        for item, metrics in positive:
            groups.setdefault(label(item), []).append(metrics)
        slices[name] = {
            value: summarize(groups[value], seed=seed) for value in sorted(groups)
        }

    unstable = sorted(
        query_id
        for query_id, runs in grouped.items()
        if any(_ranking(run) != _ranking(runs[0]) for run in runs[1:])
    )
    latencies = [float(r["latency_ms"]) for r in records]
    return {
        "n_queries": len(resolved),
        "n_positive": len(positive),
        "n_negative": len(resolved) - len(positive),
        "passes": len(next(iter(grouped.values()))),
        "overall": summarize([m for _, m in positive], seed=seed),
        "slices": slices,
        "negative_queries": {
            **summarize_negative(negative_scores),
            "returned_nothing": negative_empty,
        },
        "latency_ms": summarize_latency(latencies),
        "unstable_queries": unstable,
        "bootstrap": {"seed": seed, "resamples": 1000, "confidence": 0.95},
    }


def format_table(report: Mapping[str, Any]) -> str:
    """A plain-text summary of the overall metrics and the latency."""
    lines = [
        f"queries: {report['n_positive']} with answers, {report['n_negative']} without"
    ]
    for name in METRIC_NAMES:
        entry = report["overall"][name]
        low, high = entry["ci95"]
        lines.append(f"{name:<12} {entry['mean']:.3f}  [{low:.3f}, {high:.3f}]")
    latency = report["latency_ms"]
    lines.append(
        f"latency p50 {latency['p50_ms']:.1f} ms, p95 {latency['p95_ms']:.1f} ms"
    )
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    from eval.dataset import dataset_dir, load_corpus, load_queries
    from eval.pipeline import index_corpus, resolve_queries
    from eval.runner import read_raw
    from eval.setup import frozen_pipeline

    if len(argv) != 1:
        print("usage: python -m eval.report <run directory>")
        return 2
    run = Path(argv[0])
    config = json.loads((run / "config.json").read_text(encoding="utf-8"))
    directory = dataset_dir(config["dataset"]["version"])
    corpus = load_corpus(directory)
    queries = load_queries(directory, config["split"], corpus)
    chunker, limits = frozen_pipeline(config["dataset"]["pipeline"])
    resolved = resolve_queries(queries, index_corpus(corpus, chunker, limits))
    report = build_report(
        resolved, read_raw(run / "raw_results.jsonl"), corpus.by_key()
    )
    print(format_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
