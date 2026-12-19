# Baseline report: Phase 7 semantic search on dataset v1 (development split)

Status: **measured, development split only**. The held-out split has not been run.

This report restates the results of one run; the raw artifacts are the source of
truth. Nothing here was recomputed or adjusted by hand: the tables are generated
from `metrics.json` and `config.json` of the run.

## What was measured

| Item | Value |
| ---- | ----- |
| Run id | `20261219T102947Z_v1_dev` |
| Retriever | `semantic-phase7-api`: `POST /search`, exact cosine (`<=>`) in PostgreSQL with pgvector, no approximate index |
| Dataset | `v1`, `dataset_sha256` = `d5ea5ba2570c27090e86729b7b2f018329ab7d24c80f893700567bd276dcde32` |
| Split | `dev`: 60 queries (51 with an answer, 9 negative) |
| Pipeline | chunker `structure-v1:1000:150`, extractor version 1 |
| Embedding model | `intfloat/multilingual-e5-small`, revision `614241f622f53c4eeff9890bdc4f31cfecc418b3`, 384 dimensions, batch size 32 |
| Embedding signature | `intfloat/multilingual-e5-small@614241f622f53c4eeff9890bdc4f31cfecc418b3\|dim=384\|norm=1\|q='query: '\|p='passage: '` |
| Search | `top_k` = 10, 3 passes after 2 warm-up searches |

## Code under test and its provenance

- The run recorded `git_commit` = `bc6671cd45934ffb54500de0cf010cdbf645a34e` (branch `develop`)
  and **`git_dirty` = true**: the evaluation framework (`eval/`), its tests and
  the documentation were not yet committed. `app/` and `migrations/` had no changes
  relative to `bc6671c`.
- The framework is committed in the Phase 8.1 commit that contains this report. No file
  under `eval/` (code or dataset) was modified between the end of the edits
  (12:16 local time) and the start of the run (12:29 local time), checked by file
  modification times. SHA-256 over the sorted list of the framework's `.py` files and
  all dataset files (excluding `eval/runs/` and `eval/reports/`) at commit time:
  `4cdd0fb564b9e68155596448aba1131bc9129771cb801331b9098a234a39ec92`.
- The frozen manifest was verified before the run by the runner and again afterwards
  (`verify_manifest`, all corpus, query and generated-document hashes match).
  The run's recorded dataset hash equals the committed `manifest.json`.

## Results (development split, 51 queries with an answer)

Mean over queries with 95% percentile-bootstrap interval (seed 20240601, 1000 resamples).

| Metric | Mean [95% CI] |
| ------ | ------------- |
| Recall@1 | 0.667 [0.539, 0.794] |
| Recall@5 | 0.843 [0.725, 0.941] |
| Recall@10 | 0.922 [0.843, 0.980] |
| Hit Rate@1 | 0.686 [0.549, 0.804] |
| Hit Rate@5 | 0.843 [0.725, 0.941] |
| Hit Rate@10 | 0.922 [0.843, 0.980] |
| MRR@10 | 0.770 [0.662, 0.866] |
| nDCG@10 | 0.804 [0.706, 0.887] |

**Latency** of `POST /search` (180 measurements, in-process client, CUDA): p50 **19.8 ms**, p95 **28.6 ms**
(min 14.0, mean 20.8, max 34.0). Nearest-rank percentiles.
Rankings were identical in all passes (`unstable_queries` is empty).

### By query type (mean [95% CI])

| Metric | exact (n=15) | paraphrase (n=21) | cross_lang (n=15) |
| ------ | ----- | ----- | ----- |
| Recall@1 | 0.900 [0.733, 1.000] | 0.643 [0.429, 0.810] | 0.467 [0.200, 0.667] |
| Recall@5 | 0.933 [0.800, 1.000] | 0.952 [0.857, 1.000] | 0.600 [0.333, 0.800] |
| Recall@10 | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 0.733 [0.533, 0.933] |
| Hit Rate@1 | 0.933 [0.800, 1.000] | 0.667 [0.429, 0.857] | 0.467 [0.200, 0.667] |
| Hit Rate@5 | 0.933 [0.800, 1.000] | 0.952 [0.857, 1.000] | 0.600 [0.333, 0.800] |
| Hit Rate@10 | 1.000 [1.000, 1.000] | 1.000 [1.000, 1.000] | 0.733 [0.533, 0.933] |
| MRR@10 | 0.943 [0.829, 1.000] | 0.808 [0.679, 0.921] | 0.544 [0.322, 0.756] |
| nDCG@10 | 0.952 [0.859, 1.000] | 0.852 [0.754, 0.933] | 0.590 [0.371, 0.781] |

### By query language (mean; intervals are in `metrics.json`)

| Metric | en (n=24) | uk (n=27) |
| ------ | ----- | ----- |
| Recall@1 | 0.667 | 0.667 |
| Recall@5 | 0.833 | 0.852 |
| Recall@10 | 0.958 | 0.889 |
| Hit Rate@1 | 0.667 | 0.704 |
| Hit Rate@5 | 0.833 | 0.852 |
| Hit Rate@10 | 0.958 | 0.889 |
| MRR@10 | 0.763 | 0.777 |
| nDCG@10 | 0.810 | 0.799 |

### By document language (mean; intervals are in `metrics.json`)

| Metric | en (n=25) | uk (n=26) |
| ------ | ----- | ----- |
| Recall@1 | 0.680 | 0.654 |
| Recall@5 | 0.840 | 0.846 |
| Recall@10 | 0.880 | 0.962 |
| Hit Rate@1 | 0.680 | 0.692 |
| Hit Rate@5 | 0.840 | 0.846 |
| Hit Rate@10 | 0.880 | 0.962 |
| MRR@10 | 0.766 | 0.775 |
| nDCG@10 | 0.794 | 0.814 |

### By document format (mean; intervals are in `metrics.json`)

| Metric | docx (n=26) | pdf (n=25) |
| ------ | ----- | ----- |
| Recall@1 | 0.692 | 0.640 |
| Recall@5 | 0.808 | 0.880 |
| Recall@10 | 0.846 | 1.000 |
| Hit Rate@1 | 0.692 | 0.680 |
| Hit Rate@5 | 0.808 | 0.880 |
| Hit Rate@10 | 0.846 | 1.000 |
| MRR@10 | 0.755 | 0.786 |
| nDCG@10 | 0.778 | 0.831 |

### Negative queries (9, excluded from the metrics above)

Top-1 score: median 0.871, 95th percentile 0.899, maximum 0.899.
Every negative query returned ten results. E5 cosine scores are compressed into a high band,
so no refusal threshold can be read off these figures; that is a Phase 9 question.

## Cross-check of pgvector against an in-memory reference

The same 60 development queries were also run through `InMemorySemanticRetriever` (brute-force cosine,
same model, same frozen chunks) and compared with the first pass of this run:
the top-10 order was identical for all 60 queries, the maximum absolute score difference was
1.9e-7 (float32 storage), and all eight metrics agreed to six decimals. This check was a one-off script and is
not stored in the repository.

## Observations (development split only)

- `cross_lang` is the weakest category (Recall@1 0.47, Recall@10 0.73); four of its 15 queries
  (dev-038, dev-039, dev-040, dev-046) have no relevant chunk in the top 10.
- On `paraphrase` the right chunk is usually in the top 5 but often not first.
- Differences between slices, formats and languages are mostly within the confidence intervals.

## Limitations

- **Small corpus:** 24 documents and 75 chunks. The top 10 is 13% of the corpus, so Recall@10 and
  Hit Rate@10 are near their ceiling and cannot separate methods; use Recall@1, MRR and nDCG.
- **Small sample:** 51 queries; the intervals are about +/-0.12 wide. Differences of a few points
  between methods are noise. Slices of 15 to 27 queries are only indicative.
- **Synthetic, template-like text** and one annotator; the author of the dataset also wrote the
  queries. The development split was inspected after the run (the observations above), so
  it must not be used to claim generalisation. Only the held-out split can, and only once.
- Relevance is judged only by the annotated evidence spans; only 3 of 51 development queries use both grades.
- Latency is in-process, on one machine (CUDA, 16 logical CPUs, Windows), one query at a time, and
  excludes network and HTTP server overhead. It is not a production figure.
- The experiment ran on an uncommitted working tree (`git_dirty` = true); see the provenance section.
- Document deletion does not exist yet. If it changes retrieval behaviour, repeat this baseline before comparing methods.
- Not stored in Git: `eval/runs/` is ignored. The raw artifacts below are kept locally; their hashes
  allow them to be verified if they are archived elsewhere.

## Environment (from `config.json`)

| Item | Value |
| ---- | ----- |
| Platform | Windows-11-10.0.26300-SP0 (AMD64), 16 logical CPUs |
| Python | 3.12.3 (tags/v3.12.3:f6650f9, Apr  9 2024, 14:05:25) [MSC v.1938 64 bit (AMD64)] |
| PostgreSQL / pgvector | 17.12 / 0.8.0 |
| Embedding device | cuda |
| Packages | alembic 1.20.1, defusedxml 0.7.1, fastapi 0.142.2, numpy 2.5.5, psycopg 3.3.10, pydantic 2.14.4, pypdf 7.4.0, sentence-transformers 6.3.0, sqlalchemy 2.1.10, starlette 1.10.0, torch 2.6.0+cu124, transformers 5.27.1 |
| Run started | 2026-12-19T10:30:03+00:00 (UTC) |

## Raw artifacts (SHA-256, unmodified)

| File (in `eval/runs/20261219T102947Z_v1_dev/`) | SHA-256 |
| ---- | ------- |
| `raw_results.jsonl` | `0969035fd886b9bf7372e22ac7e3834d78bb84d3dd69287275a3326ff320bd2e` |
| `config.json` | `bf4e34070ecd98a2a7b438bdc2e63667f1cc068c92233b7269fd154bbda61ace` |
| `metrics.json` | `7258412fdff8fd24c2086fb4e99a6f5a521027d2f9a543258b1a46ee8a2e9798` |

Recompute the summary from the raw results with `python -m eval.report <run directory>`.

## How to repeat

```powershell
$env:ALNAIR_EVAL_SERVER_URL = "postgresql+psycopg://user:password@127.0.0.1:5433/postgres"
.\.venv\Scripts\python.exe -m eval.run --split dev --passes 3 --warmup 2
```

Quality metrics are deterministic for the same model revision and device class; latency is not.
