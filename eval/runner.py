"""Run a retriever over queries and keep the raw results.

Raw results are written once and never edited; metrics are always recomputed from
them (``eval.report``). A retrieval method never sees the annotations.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.dataset import Query
from eval.pipeline import ChunkKey, CorpusChunk, normalize
from eval.retrievers import Hit, RetrievalError, Retriever

TOP_K = 10


def run_queries(
    retriever: Retriever,
    queries: Sequence[Query],
    chunks: Mapping[ChunkKey, CorpusChunk],
    *,
    passes: int = 3,
    warmup: int = 2,
    clock: Callable[[], float] = time.perf_counter,
) -> list[dict[str, Any]]:
    """One record per query and pass: the ranking and the latency in milliseconds.

    ``warmup`` searches (the first queries, not recorded) load the model and warm
    caches first. A hit must be a known chunk, and its text, when the retriever
    returns it, must equal the frozen chunk: otherwise the retriever searched a
    different index than the one the annotations were resolved against.
    """
    if passes < 1:
        raise ValueError("passes must be at least 1")
    for query in list(queries)[:warmup]:
        retriever.search(query.text, TOP_K)
    records: list[dict[str, Any]] = []
    for number in range(passes):
        for query in queries:
            started = clock()
            hits = retriever.search(query.text, TOP_K)
            elapsed = (clock() - started) * 1000
            _check(hits, chunks)
            records.append(
                {
                    "query_id": query.id,
                    "pass": number,
                    "latency_ms": elapsed,
                    "results": [
                        {"doc": h.key[0], "chunk": h.key[1], "score": h.score}
                        for h in hits
                    ],
                }
            )
    return records


def _check(hits: Sequence[Hit], chunks: Mapping[ChunkKey, CorpusChunk]) -> None:
    if len(hits) > TOP_K:
        raise RetrievalError("A retriever returned more than the requested results.")
    for hit in hits:
        chunk = chunks.get(hit.key)
        if chunk is None:
            raise RetrievalError("A retrieved chunk is not in the frozen corpus.")
        if hit.text is not None and normalize(hit.text) != chunk.normalized:
            raise RetrievalError("A retrieved chunk differs from the frozen chunking.")


def write_raw(path: Path, records: Sequence[Mapping[str, Any]]) -> None:
    """Write JSON lines to a new file; an existing file is never overwritten."""
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def read_raw(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
