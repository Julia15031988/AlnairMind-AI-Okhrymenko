# Retrieval evaluation (Phase 8.1)

A reproducible protocol for measuring retrieval quality. Its first use is the
**baseline of the Phase 7 semantic search** (exact cosine, `multilingual-e5-small`).
Later phases (keyword search, hybrid retrieval, reranking) are scored by the
same code on the same data. Nothing in `app/` imports this package, and it
is not a web feature.

**Status.** The framework, dataset v1 and offline tests are implemented. The
Phase 7 baseline was measured on the **development split** only (run
`20261219T102947Z_v1_dev`, report in
[reports/baseline-v1-dev-semantic-phase7.md](reports/baseline-v1-dev-semantic-phase7.md):
Recall@1 0.667, Recall@10 0.922, MRR@10 0.770, nDCG@10 0.804, latency p50 19.8 ms,
p95 28.6 ms). The held-out split has not been run.

## Dataset v1 (frozen)

`eval/datasets/v1/`

| Part | Content |
| ---- | ------- |
| `corpus/*.json` | 24 synthetic documents (6 topics x 4), as text and structure |
| `queries/dev.jsonl` | 60 development queries with evidence annotations |
| `queries/heldout.jsonl` | 60 held-out queries with evidence annotations |
| `manifest.json` | SHA-256 of every file and every generated document, frozen pipeline |

- **Documents:** 6 Ukrainian PDF, 6 Ukrainian DOCX, 6 English PDF, 6 English
  DOCX; about 50,000 characters, **75 chunks** (277 to 999 characters, mean 772)
  with the default chunker. Topics: service agreements, security policies,
  technical specifications, HR handbooks, financial reports, public services.
  Within a topic, sibling documents hold the same kinds of facts with different
  values (payment terms, retention periods, warranties), which are the
  distractors. All names, figures and addresses are invented; the corpus has no
  real or sensitive data.
- **Queries per split:** 15 `exact` (terminology, numbers, names), 21
  `paraphrase` (same language, different words), 15 `cross_lang` (Ukrainian
  query for an English document or the reverse), 9 `negative` (no answer in the
  corpus). Query language is balanced within each type (to within one query).
- **Annotations.** Evidence is a text span of a document with a grade: 2 (answers
  the query) or 1 (partly relevant). It is stored as text, not as a chunk
  index, so it can be reviewed by reading it and survives a change of chunker.
  `eval/pipeline.py` resolves it to the chunks that contain the whole span and
  fails if a span is missing, occurs twice in its document, is cut by a chunk
  boundary, or shares a chunk with another span of the same query.
- **Freezing.** `manifest.json` holds the hashes, the counts and the pipeline
  (chunker `structure-v1:1000:150`, extractor version, character limit). A
  dataset is never edited: a change is a new directory `v2`, created with
  `python -m eval.freeze v2`, which refuses to overwrite a manifest. Runs refuse
  a dataset or a pipeline that differs from the manifest.
- **Deterministic generation.** `eval/builders.py` writes PDFs without dates or
  producer fields, and DOCX archives with stored (not deflated) entries, a fixed
  timestamp and a fixed attribute set, so the bytes do not depend on the clock,
  the platform or the zlib version. Cyrillic PDF text uses a non-embedded font
  with a ToUnicode map (no font files); extraction returns exactly the source
  text, which a test checks for all 24 documents.

## Metrics

A relevant **item** is one evidence span. A chunk credits the item it contains.

- **Recall@k** (k = 1, 5, 10): credited items in the top k / all items of the
  query.
- **Hit Rate@k:** 1 if at least one item is credited in the top k.
- **MRR@10:** 1 / rank of the first credited item, 0 if none in the top 10.
- **nDCG@10:** gain 2^grade - 1, discount 1 / log2(rank + 1), normalised by the
  best possible order.
- **Overlap duplicates.** Consecutive chunks share text, so one span can be in
  two chunks. An item is credited once, at its best rank; the second chunk
  adds no gain but keeps its rank. Metrics cannot exceed 1 and recall never
  counts one span twice.
- **Negative queries** are excluded from every relevance metric above and
  reported separately: the median, 95th percentile and maximum of the top-1
  score, to see how high an unanswerable query scores.
- **Latency:** wall time of `POST /search` through an in-process client (query
  embedding, exact pgvector search, thread hop; no network), p50 and p95 by the
  nearest-rank method, after warm-up searches, over all passes.
- **Uncertainty:** 95% percentile-bootstrap intervals of the mean over queries
  (seeded, 1000 resamples). With about 50 queries per split, differences of a few
  points are within noise.
- **Slices:** query type, query language, document language, document format.

## Development and held-out queries

Use `dev` for all analysis, error inspection and tuning. Run `heldout` only for
a final comparison, after the method and its settings are fixed:
`--split heldout` needs `--confirm-heldout`, and each such run is appended to
`eval/runs/heldout_log.jsonl`. A development run reads and verifies only the
development query file. This separation is procedural: both files are in the
repository and were written by the same author in the same session, so keeping
the held-out set honest depends on discipline.

## Running (needs PostgreSQL with pgvector and the model)

For the real baseline (the optional torch stack and the model must already be installed):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-embeddings.txt -c constraints-embeddings.txt
.\.venv\Scripts\python.exe -m eval.run --split dev --server-url "postgresql+psycopg://user:password@127.0.0.1:5433/postgres"
```

`--server-url` (or `ALNAIR_EVAL_SERVER_URL`) must allow `CREATE DATABASE`. The run
creates a throw-away database `alnair_eval_<random>`, migrates it, uploads,
processes and embeds the corpus through the application's endpoints, checks that
the stored chunks equal the frozen chunking, sends every query to `/search` and
drops the database. The first call loads the model (about 470 MB, downloaded
once). Output goes to `eval/runs/<run id>/` (ignored by Git): `config.json`
(dataset hashes, model revision, embedding signature, git commit, package
versions, PostgreSQL and pgvector versions, device), `raw_results.jsonl`
(written once, never edited) and `metrics.json`. `python -m eval.report <run>`
recomputes the summary from the raw results.

## Offline tests

`tests/test_eval_*.py` need no database and no model: they check the metrics on
hand-computed examples, balance, annotation resolution, byte-for-byte generation,
the manifest, the held-out guard, and the runner and report with the fake
embedder and an in-memory retriever. The in-memory retriever is a reference for
tests; it is not the Phase 7 implementation and must not produce a baseline.

## Adding a method (Phase 8.2)

The Phase 8.2 protocol is registered in
[`plans/phase-8.2-comparison-plan.md`](plans/phase-8.2-comparison-plan.md) before any
experiment: primary metric, variants, frozen parameters, paired bootstrap, decision
tables, and the rules that separate exploratory `dev` selection from the single
confirmatory held-out run. Its hash goes into each run's configuration.

Implement `Retriever` (`eval/retrievers.py`: `name` and `search(query, k)` returning
`Hit(key=(document key, chunk index), score)`), run it on `dev`, and compare with
the baseline run of the **same dataset version and pipeline**. Keep a component
only if its measured gain justifies its cost and latency.

## Limitations

- **The corpus is small:** 75 chunks, so the top 10 is 13% of it. Recall@10 and
  Hit Rate@10 will be near their ceiling for a good retriever and cannot
  separate methods; Recall@1, MRR and nDCG are more informative. Expect a larger
  corpus (v2) before drawing conclusions about hybrid retrieval or reranking.
- **Synthetic, template-like text.** Facts are short and clean. Real documents
  are longer, noisier and less regular. Results do not transfer to them.
- **One annotator.** The author wrote and annotated everything; no second
  reviewer, no agreement measure. Relevance is binary-ish (grades 1 and 2),
  and only 4 of 102 positive queries use both grades, so nDCG differs little
  from a hit-based score.
- **Only evidence spans are judged relevant.** A chunk that answers the query
  without containing the annotated span (for example a near-duplicate fact in
  another document) counts as a miss.
- **Cross-language queries are partly easy:** many contain Latin company or
  product names that also appear in the target document.
- **Held-out is not independent** (see above).
- **No OCR, no scanned PDFs, no tables in PDFs** (PDF "tables" are text lines).
- **Latency** is measured in-process on one machine, with one embedding
  call at a time; it excludes network and HTTP server overhead and is not a
  production figure.
- **Document deletion** does not exist yet. If it changes retrieval behaviour
  (for example an extra filter in the search query), repeat the baseline before
  any comparison.
- The baseline run used an uncommitted working tree (`git_dirty` = true, base
  commit `bc6671c`); the report documents this. Raw run files are not stored in
  Git (`eval/runs/` is ignored); the report records their SHA-256.
