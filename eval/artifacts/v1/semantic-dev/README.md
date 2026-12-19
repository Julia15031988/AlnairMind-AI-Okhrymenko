# Archive: Phase 7 semantic baseline, dataset v1, development split

Byte-for-byte copies of the raw artifacts of one experiment. Do not edit them: their
SHA-256 hashes are published in
[`eval/reports/baseline-v1-dev-semantic-phase7.md`](../../../reports/baseline-v1-dev-semantic-phase7.md)
and checked by `tests/test_eval_artifacts.py`.

| Item | Value |
| ---- | ----- |
| Run id | `20261219T102947Z_v1_dev` |
| Retriever | Phase 7 `POST /search` (exact cosine, pgvector), `semantic-phase7-api` |
| Dataset | `v1`, split `dev` only, `dataset_sha256` `d5ea5ba2570c27090e86729b7b2f018329ab7d24c80f893700567bd276dcde32` |
| Model | `intfloat/multilingual-e5-small` at `614241f622f53c4eeff9890bdc4f31cfecc418b3` |
| Code | recorded on `bc6671c` with `git_dirty` = true (framework not yet committed) |

| File | Content |
| ---- | ------- |
| `raw_results.jsonl` | 180 searches (60 queries x 3 passes): ranking (document key, chunk index, score) and latency in ms |
| `config.json` | dataset hashes, pipeline, embedding signature, environment |
| `metrics.json` | metrics, intervals and slices computed from the raw results |

Provenance: copied from the ignored `eval/runs/20261219T102947Z_v1_dev/` after
checking the hashes. `eval/runs/` stays ignored; this directory is the kept record.
The files were inspected before archiving: they contain no credentials, database URLs
or personal paths, only synthetic document keys, scores, timings and generic machine
details (Windows build, CPU model, package versions).

Reproducibility limits:

- Quality metrics are deterministic for the same dataset, pipeline, model revision and
  device class; recomputing them from `raw_results.jsonl` with `python -m eval.report`
  needs a run directory (copy the three files into one). A rerun on another GPU or on
  the CPU may differ in the last decimals of the scores.
- Latencies are specific to this machine (CUDA, in-process client) and will not repeat.
- The run used an uncommitted working tree; the corresponding code is the Phase 8.1
  commit that contains this report, verified by file times and hashes (see the report).
- Held-out queries were not run. Development queries were inspected afterwards, so
  these results are not evidence of generalisation.
