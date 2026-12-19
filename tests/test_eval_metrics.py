"""Metric correctness of the evaluation framework (hand-computed examples)."""

import math

import pytest

from eval.metrics import (
    bootstrap_ci,
    credits,
    evaluate_query,
    percentile,
    summarize,
    summarize_latency,
    summarize_negative,
)
from eval.pipeline import ResolvedItem


def item(grade: int, *chunks: int, doc: str = "d") -> ResolvedItem:
    return ResolvedItem(doc, "evidence", grade, frozenset((doc, c) for c in chunks))


def ranking(*chunks: int, doc: str = "d") -> list[tuple[str, int]]:
    return [(doc, c) for c in chunks]


def test_recall_is_retrieved_relevant_over_all_relevant() -> None:
    items = [item(2, 1), item(2, 2), item(1, 3), item(1, 4)]
    values = evaluate_query(ranking(9, 1, 8, 7, 3, 6, 5, 4), items).values
    assert values["recall@1"] == 0.0
    assert values["recall@5"] == 2 / 4  # items found at ranks 2 and 5
    assert values["recall@10"] == 3 / 4  # chunk 4 at rank 8; chunk 2 never
    assert values["hit_rate@1"] == 0.0
    assert values["hit_rate@5"] == 1.0


def test_hit_rate_and_recall_differ_when_several_items_are_relevant() -> None:
    items = [item(2, 1), item(2, 2)]
    values = evaluate_query(ranking(1, 9, 9), items).values
    assert values["hit_rate@1"] == 1.0
    assert values["recall@1"] == 0.5


def test_mrr_uses_the_first_relevant_rank_and_is_zero_beyond_ten() -> None:
    assert evaluate_query(ranking(9, 9, 1), [item(2, 1)]).values["mrr@10"] == 1 / 3
    far = ranking(*range(100, 110), 1)  # relevant chunk at rank 11
    values = evaluate_query(far, [item(2, 1)]).values
    assert values["mrr@10"] == 0.0 and values["recall@10"] == 0.0


def test_ndcg_with_graded_relevance() -> None:
    items = [item(2, 1), item(1, 2)]  # gains 3 and 1
    # Best order: grade 2 first. Reversed order is worse.
    best = evaluate_query(ranking(1, 2), items).values["ndcg@10"]
    worse = evaluate_query(ranking(2, 1), items).values["ndcg@10"]
    assert best == pytest.approx(1.0)
    ideal = 3 / math.log2(2) + 1 / math.log2(3)
    assert worse == pytest.approx((1 / math.log2(2) + 3 / math.log2(3)) / ideal)
    assert worse < best


def test_ndcg_is_zero_without_hits_and_never_above_one() -> None:
    items = [item(2, 1), item(2, 2), item(1, 3)]
    assert evaluate_query(ranking(7, 8), items).values["ndcg@10"] == 0.0
    for order in ([1, 2, 3], [3, 2, 1], [1, 1, 2, 2, 3, 3]):
        assert evaluate_query(ranking(*order), items).values["ndcg@10"] <= 1.0 + 1e-12


def test_overlap_duplicates_do_not_inflate_any_metric() -> None:
    """Two chunks contain the same evidence (overlap): it is still one item."""
    items = [item(2, 1, 2), item(2, 5)]
    with_duplicate = evaluate_query(ranking(1, 2, 5), items).values
    without = evaluate_query(ranking(1, 5), items).values
    assert with_duplicate["recall@5"] == 1.0  # not more than all items
    assert credits(ranking(1, 2, 5), items) == [(1, 0), (3, 1)]
    assert with_duplicate["recall@1"] == without["recall@1"] == 0.5
    # The duplicate keeps its rank, so the second item is one position later.
    assert with_duplicate["ndcg@10"] < without["ndcg@10"]
    only_duplicates = evaluate_query(ranking(1, 2), [item(2, 1, 2)]).values
    assert only_duplicates["recall@10"] == 1.0
    assert only_duplicates["ndcg@10"] == pytest.approx(1.0)


def test_a_repeated_chunk_is_credited_once() -> None:
    values = evaluate_query(ranking(1, 1, 1), [item(2, 1), item(2, 2)]).values
    assert values["recall@10"] == 0.5


def test_query_without_relevant_items_has_no_relevance_metrics() -> None:
    with pytest.raises(ValueError):
        evaluate_query(ranking(1), [])


def test_chunks_of_another_document_do_not_match() -> None:
    values = evaluate_query(ranking(1, doc="other"), [item(2, 1)]).values
    assert values["hit_rate@10"] == 0.0


def test_percentile_is_nearest_rank() -> None:
    values = [15.0, 20.0, 35.0, 40.0, 50.0]
    assert percentile(values, 50) == 35.0
    assert percentile(values, 95) == 50.0
    assert percentile(values, 20) == 15.0
    assert percentile([7.0], 95) == 7.0
    with pytest.raises(ValueError):
        percentile([], 50)


def test_latency_summary() -> None:
    summary = summarize_latency([float(n) for n in range(1, 101)])
    assert summary["p50_ms"] == 50.0 and summary["p95_ms"] == 95.0
    assert summary["count"] == 100.0 and summary["max_ms"] == 100.0


def test_bootstrap_is_seeded_and_brackets_the_mean() -> None:
    values = [0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0]
    first = bootstrap_ci(values, seed=7)
    assert first == bootstrap_ci(values, seed=7)
    wide = [float(n % 7) for n in range(40)]
    assert bootstrap_ci(wide, seed=1) != bootstrap_ci(wide, seed=2)
    assert first[0] <= sum(values) / len(values) <= first[1]
    assert bootstrap_ci([1.0, 1.0, 1.0], seed=1) == (1.0, 1.0)


def test_summarize_reports_every_metric() -> None:
    per_query = [
        evaluate_query(ranking(1), [item(2, 1)]),
        evaluate_query(ranking(9), [item(2, 1)]),
    ]
    summary = summarize(per_query, seed=1)
    assert summary["n"] == 2
    assert summary["recall@1"]["mean"] == 0.5  # type: ignore[index]


def test_negative_queries_are_summarised_by_score_only() -> None:
    assert summarize_negative([]) == {"n": 0}
    summary = summarize_negative([0.7, 0.8, 0.9])
    assert summary["top1_score_median"] == 0.8
    assert summary["top1_score_max"] == 0.9
