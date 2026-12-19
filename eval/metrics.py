"""Retrieval metrics. Pure functions; no I/O.

Relevant *items* are the evidence spans of a query. A retrieved chunk credits an
item when it contains that item's span (``ResolvedItem.chunks``). An item is
credited once, at the best rank of any chunk containing it: a second chunk that
contains the same span (overlap duplicates it) adds nothing, though it still
occupies its rank. Cover sets of one query are disjoint (checked when the
annotations are resolved), so a chunk never credits two items.

    Recall@k   credited items in the top k / all items of the query
    HitRate@k  1 if at least one item is credited in the top k, else 0
    MRR@10     1 / rank of the first credited item (0 if none in the top 10)
    nDCG@10    discounted gain of credited items / the best possible, gain
               2**grade - 1 and discount 1 / log2(rank + 1)

Queries without relevant items (negative queries) have no such metrics; they
are summarised separately by ``summarize_negative``.
"""

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

from eval.pipeline import ChunkKey, ResolvedItem

KS = (1, 5, 10)
MAX_RANK = 10
METRIC_NAMES = (
    "recall@1",
    "recall@5",
    "recall@10",
    "hit_rate@1",
    "hit_rate@5",
    "hit_rate@10",
    "mrr@10",
    "ndcg@10",
)


@dataclass(frozen=True)
class QueryMetrics:
    values: dict[str, float]


def gain(grade: int) -> float:
    return float(2**grade - 1)


def credits(
    ranking: Sequence[ChunkKey], items: Sequence[ResolvedItem]
) -> list[tuple[int, int]]:
    """``(rank, item index)`` for each item at its best rank, rank from 1."""
    credited: dict[int, int] = {}
    for rank, key in enumerate(ranking[:MAX_RANK], 1):
        for index, item in enumerate(items):
            if index not in credited and key in item.chunks:
                credited[index] = rank
    return sorted((rank, index) for index, rank in credited.items())


def evaluate_query(
    ranking: Sequence[ChunkKey], items: Sequence[ResolvedItem]
) -> QueryMetrics:
    """All metrics of one query with at least one relevant item."""
    if not items:
        raise ValueError("A query without relevant items has no relevance metrics.")
    found = credits(ranking, items)
    values: dict[str, float] = {}
    for k in KS:
        credited_at_k = sum(1 for rank, _ in found if rank <= k)
        values[f"recall@{k}"] = credited_at_k / len(items)
        values[f"hit_rate@{k}"] = 1.0 if credited_at_k else 0.0
    values["mrr@10"] = 1.0 / found[0][0] if found else 0.0
    dcg = sum(gain(items[index].grade) / math.log2(rank + 1) for rank, index in found)
    ideal_gains = sorted((gain(item.grade) for item in items), reverse=True)
    idcg = sum(
        g / math.log2(position + 2) for position, g in enumerate(ideal_gains[:MAX_RANK])
    )
    values["ndcg@10"] = dcg / idcg
    return QueryMetrics(values)


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value with at least p% at or below."""
    if not values:
        raise ValueError("No values.")
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def bootstrap_ci(
    values: Sequence[float],
    *,
    seed: int,
    resamples: int = 1000,
    confidence: float = 0.95,
) -> tuple[float, float]:
    """Percentile bootstrap interval of the mean over queries (seeded)."""
    rng = random.Random(seed)
    count = len(values)
    means = sorted(
        mean([values[rng.randrange(count)] for _ in range(count)])
        for _ in range(resamples)
    )
    tail = (1 - confidence) / 2
    low = means[max(0, math.floor(tail * resamples))]
    high = means[min(resamples - 1, math.ceil((1 - tail) * resamples) - 1)]
    return low, high


def summarize(per_query: Sequence[QueryMetrics], *, seed: int) -> dict[str, object]:
    """Mean and bootstrap interval of every metric over the given queries."""
    summary: dict[str, object] = {"n": len(per_query)}
    for name in METRIC_NAMES:
        column = [metrics.values[name] for metrics in per_query]
        low, high = bootstrap_ci(column, seed=seed)
        summary[name] = {"mean": mean(column), "ci95": [low, high]}
    return summary


def summarize_negative(top_scores: Sequence[float]) -> dict[str, object]:
    """Top-1 scores of queries without an answer (higher: a likelier false hit)."""
    if not top_scores:
        return {"n": 0}
    return {
        "n": len(top_scores),
        "top1_score_median": percentile(top_scores, 50),
        "top1_score_p95": percentile(top_scores, 95),
        "top1_score_max": max(top_scores),
    }


def summarize_latency(latencies_ms: Sequence[float]) -> dict[str, float]:
    return {
        "count": float(len(latencies_ms)),
        "p50_ms": percentile(latencies_ms, 50),
        "p95_ms": percentile(latencies_ms, 95),
        "mean_ms": mean(latencies_ms),
        "min_ms": min(latencies_ms),
        "max_ms": max(latencies_ms),
    }
