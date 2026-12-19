"""Run the Phase 7 baseline on a frozen dataset.

    python -m eval.run --split dev --server-url postgresql+psycopg://...

The corpus is uploaded, processed and embedded through the application's own
endpoints into a throw-away database, then every query is sent to ``POST /search``
(in-process, no network). Needs PostgreSQL with pgvector and, for the real
baseline, the embedding model (optional torch stack). Held-out queries need
``--confirm-heldout`` and are meant to be run rarely, after development has ended.

Results go to a new directory ``eval/runs/<run id>/`` (ignored by Git):
``config.json``, ``raw_results.jsonl`` (never edited) and ``metrics.json``.
"""

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from eval.database import temporary_database
from eval.dataset import (
    DatasetError,
    dataset_dir,
    load_corpus,
    load_queries,
    verify_manifest,
)
from eval.environment import collect
from eval.pipeline import (
    IndexedDocument,
    chunk_lookup,
    index_corpus,
    normalize,
    resolve_queries,
)
from eval.report import build_report, format_table
from eval.retrievers import ApiSemanticRetriever
from eval.runner import run_queries, write_raw
from eval.setup import frozen_pipeline

RUNS_ROOT = Path(__file__).parent / "runs"
HELDOUT_LOG = "heldout_log.jsonl"


def ingest(client: TestClient, indexed: dict[str, IndexedDocument]) -> dict[str, str]:
    """Upload, process and embed every document; check the stored chunks.

    Returns the document ids by key. Stops if the application chunked a document
    differently from the frozen offline pipeline.
    """
    ids: dict[str, str] = {}
    for key, entry in indexed.items():
        document = entry.document
        response = client.post(
            "/documents/upload",
            files={
                "file": (document.filename, document.render(), document.content_type)
            },
        )
        _require(response.status_code == 200, f"upload of {key}")
        document_id = response.json()["document_id"]
        _require(
            client.post(f"/documents/{document_id}/process").status_code == 200,
            f"processing of {key}",
        )
        _require(
            client.post(f"/documents/{document_id}/embed").status_code == 200,
            f"embedding of {key}",
        )
        stored = client.get(f"/documents/{document_id}/chunks").json()["chunks"]
        expected = [chunk.normalized for chunk in entry.chunks]
        _require(
            [normalize(item["text"]) for item in stored] == expected,
            f"chunking of {key} matching the frozen pipeline",
        )
        ids[key] = document_id
    return ids


def _require(condition: bool, what: str) -> None:
    if not condition:
        raise DatasetError(f"The application failed at: {what}.")


def parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m eval.run", description=__doc__)
    parser.add_argument("--version", default="v1", help="dataset version")
    parser.add_argument("--split", choices=("dev", "heldout"), default="dev")
    parser.add_argument(
        "--server-url",
        default=os.environ.get("ALNAIR_EVAL_SERVER_URL"),
        help="PostgreSQL server URL that may create databases "
        "(or ALNAIR_EVAL_SERVER_URL)",
    )
    parser.add_argument("--passes", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--runs-dir", type=Path, default=RUNS_ROOT)
    parser.add_argument("--confirm-heldout", action="store_true")
    parser.add_argument("--keep-database", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse(argv)
    if not args.server_url:
        print("A PostgreSQL server URL is required (--server-url).")
        return 2
    if args.split == "heldout" and not args.confirm_heldout:
        print("Held-out queries are for the final comparison; pass --confirm-heldout.")
        return 2

    directory = dataset_dir(args.version)
    manifest = verify_manifest(directory, (args.split,))
    chunker, limits = frozen_pipeline(manifest["pipeline"])
    corpus = load_corpus(directory)
    queries = load_queries(directory, args.split, corpus)
    indexed = index_corpus(corpus, chunker, limits)
    resolved = resolve_queries(queries, indexed)

    started = datetime.now(UTC)
    run_id = f"{started:%Y%m%dT%H%M%SZ}_{args.version}_{args.split}"
    run_dir = args.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    if args.split == "heldout":
        _log_heldout(args.runs_dir, run_id, manifest)

    with (
        temporary_database(args.server_url, keep=args.keep_database) as database_url,
        tempfile.TemporaryDirectory(prefix="alnair-eval-") as storage,
    ):
        settings = Settings(
            storage_root=Path(storage) / "documents",
            database_url=database_url,  # type: ignore[arg-type]
            chunk_size=manifest["pipeline"]["chunk_size"],
            chunk_overlap=manifest["pipeline"]["chunk_overlap"],
        )
        with TestClient(create_app(settings)) as client:
            ingest(client, indexed)
            retriever = ApiSemanticRetriever(
                client, {c.document.filename: key for key, c in indexed.items()}
            )
            records = run_queries(
                retriever,
                queries,
                chunk_lookup(indexed),
                passes=args.passes,
                warmup=args.warmup,
            )
            embedder = client.app.state.embedder  # type: ignore[attr-defined]
            device = getattr(getattr(embedder, "_model", None), "device", None)
            config = _config(args, manifest, settings, embedder, retriever.name, run_id)
            config["environment"] = collect(database_url=database_url, device=device)

    write_raw(run_dir / "raw_results.jsonl", records)
    (run_dir / "config.json").write_text(
        json.dumps(config, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    report = build_report(resolved, records, corpus.by_key())
    (run_dir / "metrics.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(format_table(report))
    print(f"Run: {run_dir}")
    return 0


def _config(
    args: argparse.Namespace,
    manifest: dict[str, Any],
    settings: Settings,
    embedder: Any,  # noqa: ANN401
    retriever: str,
    run_id: str,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "split": args.split,
        "retriever": retriever,
        "passes": args.passes,
        "warmup": args.warmup,
        "top_k": 10,
        "dataset": {
            "version": manifest["dataset_version"],
            "sha256": manifest["dataset_sha256"],
            "files": manifest["files"],
            "pipeline": manifest["pipeline"],
        },
        "embedding": {
            "signature": embedder.config.signature,
            "model": embedder.config.model_name,
            "revision": embedder.config.revision,
            "dimension": embedder.config.dimension,
            "batch_size": settings.embedding_batch_size,
        },
        "latency_note": (
            "Wall time of POST /search through an in-process TestClient: query "
            "embedding, exact pgvector search and the thread hop; no network."
        ),
    }


def _log_heldout(runs_dir: Path, run_id: str, manifest: dict[str, Any]) -> None:
    """Append-only record of every held-out run (dataset hash, time)."""
    entry = {
        "run_id": run_id,
        "dataset_sha256": manifest["dataset_sha256"],
        "time_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    with (runs_dir / HELDOUT_LOG).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
