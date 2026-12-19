# Phase 8.2 comparison plan (experimental protocol, version 1)

Status: **registered before any Phase 8.2 code or experiment exists.** Nothing in
this file has been run. The SHA-256 of this file is recorded in the `config.json`
of every Phase 8.2 run. Changes after registration are amendments (section 12).

Question: does adding PostgreSQL full-text search (keyword) and Reciprocal Rank
Fusion to the Phase 7 semantic search improve retrieval enough to justify its
cost, measured against the same data, pipeline and metrics?

## 1. Stages and what each may conclude

| Stage | Data | Nature | May be used to |
| ----- | ---- | ------ | -------------- |
| E1 | dataset v1, split `dev` | **Exploratory** (engineering check) | debug, compare the nine variants, choose a provisional candidate. Not evidence of generalisation: 51 positive queries, queries already seen and used in the Phase 7 analysis. |
| E2 | dataset v2, split `dev` | **Exploratory selection** | choose and freeze the final candidate (section 8). |
| C1 | dataset v2, split `heldout` | **Confirmatory**, one run | apply the decision table of section 7.2 to the frozen candidate. |

The v1 `heldout` split is never used in Phase 8.2 (it stays in reserve). The v2
held-out split is run once, with `--confirm-heldout`, after the candidate is
frozen, and is never used for tuning. After that run it is consumed: a later
method needs a new dataset version. Selection on `dev` is optimistic (the best of
several variants is chosen on the same queries); only the confirmatory run is
free of that bias, and only its result sets the documented status of hybrid mode.

## 2. Methods compared

All three modes are served by the same `POST /search` through `mode`
(`semantic` default, `keyword`, `hybrid`) except K3 and H3, which are
evaluation-only. Production uses FTS configuration `simple`; `russian` is an
experimental candidate that exists only in the evaluation database (its own
generated column and GIN index, created by the eval setup) and never in
`migrations/`. A win of `russian` changes nothing in production without a
separate decision, migration and new baseline.

## 3. The nine variants (fixed)

| Id | Method | FTS config | Rank function |
| -- | ------ | ---------- | ------------- |
| S0 | semantic (Phase 7, reference) | n/a | n/a |
| K1 | keyword | `simple` | `ts_rank` |
| K2 | keyword | `simple` | `ts_rank_cd` |
| K3 | keyword, evaluation-only | `russian` | `ts_rank_cd` |
| H1 | hybrid S0 + K1, RRF k=60 | `simple` | `ts_rank` |
| H2 | hybrid S0 + K2, RRF k=60 | `simple` | `ts_rank_cd` |
| H3 | hybrid S0 + K3, RRF k=60, evaluation-only | `russian` | `ts_rank_cd` |
| Hk20 | the selected hybrid of H1/H2 with k=20 | `simple` | as selected |
| Hk100 | the selected hybrid of H1/H2 with k=100 | `simple` | as selected |

No other variant is run in E1 or E2. Any other idea is an amendment.
Clarification of the approved wording: the k sweep applies to the better of the
two `simple` hybrids (H1, H2), because the `russian` hybrid cannot become the
production candidate. H3 and K3 are reported for information.

## 4. Frozen parameters

These are the method. Section 4.1 is machine-readable; Phase 8.2.2 must implement
exactly these values, and a test must compare the constants in code with this
block (a mismatch is gate G5). Changing any value is an amendment and a new
`keyword_signature`.

```json frozen-parameters
{
  "keyword_signature": "fts:simple|query:v1|rank:norm1",
  "fusion_signature": "rrf:v1",
  "fts_config_production": "simple",
  "fts_config_experimental": "russian",
  "rank_normalization": 1,
  "candidate_depth": 50,
  "rrf_k": 60,
  "rrf_k_sweep": [20, 100],
  "top_k_evaluated": 10,
  "max_top_k_non_semantic_modes": 50,
  "bootstrap_seed": 20240602,
  "bootstrap_resamples": 10000,
  "bootstrap_confidence": 0.95,
  "latency_passes": 3,
  "latency_warmup": 1
}
```

### 4.1 Query normalization (`query:v1`), applied in this order

1. Unicode NFC.
2. Lower-case with `str.casefold()`.
3. Replace the apostrophe variants U+2019, U+02BC and U+0060 with ASCII `'`.
4. Remove stop words: each occurrence of a stop word as a whole word is replaced
   by a space. A whole word is delimited by characters that are neither letters,
   digits, `_` nor `-`, so codes such as `вн-40` or `t-200` are never altered.
5. Collapse whitespace. If nothing is left, the keyword result is empty (no error).
6. Build the tsquery from the distinct lexemes of `to_tsvector(config, text)` of
   the normalized text, joined with OR (`|`). Lexemes are passed as quoted data,
   never concatenated into SQL, so `& | ! ( ) : *` in a question are harmless.

No stemming, transliteration, synonym expansion, number normalization or
query-time translation. The document side is the generated column
`to_tsvector('simple', text)` (production) with no stop-word removal.

### 4.2 Stop words (`query:v1`, frozen; 59 Ukrainian, 47 English)

Ukrainian: `а`, `але`, `б`, `би`, `був`, `була`, `були`, `було`, `бути`, `в`, `вже`, `він`, `вона`, `вони`, `воно`, `все`, `всі`, `де`, `для`, `ж`, `з`, `і`, `й`, `із`, `її`, `їх`, `його`, `коли`, `хто`, `що`, `чи`, `чому`, `як`, `який`, `яка`, `яке`, `які`, `яких`, `яким`, `якою`, `яку`, `так`, `та`, `те`, `ти`, `то`, `у`, `це`, `цей`, `ця`, `ці`, `цього`, `цьому`, `на`, `про`, `при`, `скільки`, `також`, `мені`

English: `a`, `an`, `and`, `are`, `as`, `at`, `be`, `been`, `but`, `by`, `did`, `do`, `does`, `for`, `had`, `has`, `have`, `how`, `i`, `if`, `in`, `into`, `is`, `it`, `its`, `many`, `much`, `of`, `on`, `or`, `our`, `that`, `the`, `their`, `there`, `these`, `this`, `to`, `was`, `were`, `what`, `when`, `where`, `which`, `who`, `why`, `with`

The lists are the exact sets above. They were
written before any keyword result was seen and are not tuned on any split.
Question words are removed because they never occur in the evidence text.

**Protected words.** Words that carry a negation, a restriction, an obligation, a
permission or a bound are never stop words. The lists exclude, among others:
`не`, `ні`, `без`, `лише`, `тільки`, `крім`, `якщо`, `повинен`, `може`, `можна`,
`до`, `від`, `між`, `за`, `по`, `no`, `not`, `never`, `without`, `only`, `except`,
`unless`, `must`, `may`, `can`, `cannot`, `could`, `shall`, `should`, `will`,
`would`, `from`, `before`, `after`, `until`, `within`, `over`, `under`. All of
them pass through query normalization unchanged. A test in 8.2.2 asserts that no protected
word is in the stop lists and that `не`, `no` and `not` survive normalization.

### 4.3 Ranking, tie-breaking and fusion

- **Keyword order:** `ORDER BY <rank function>(search_vector, query, 1) DESC,
  document_id ASC, chunk_index ASC`. Only chunks that match the tsquery are
  ranked. Depth: the first 50.
- **Semantic order:** unchanged Phase 7 order (cosine distance, `document_id`,
  `chunk_index`). Depth: the first 50 in hybrid mode.
- **RRF:** `score(c) = sum over rankings containing c of 1 / (k + rank)`, rank
  starting at 1. A chunk absent from a ranking adds nothing. Scores are compared
  with exact rational arithmetic (`fractions.Fraction`), not floats. Order:
  score descending, then `document_id` ascending, then `chunk_index` ascending.
- **Eligible chunks** (product behaviour, not an experimental restriction):
  semantic needs current embeddings; keyword needs a successful extraction with
  the current chunking; hybrid takes the union. The evaluation setup embeds
  and chunks the whole corpus, and gate G2 proves the corpora are identical.
- **Snapshot:** hybrid reads both rankings in one SQL statement.

## 5. Evaluation protocol (all variants)

Same dataset version, split, pipeline, `top_k` 10, retrieval through the API
(`ApiSemanticRetriever` style, in-process), 1 warm-up and 3 measured passes per
query, same machine and process session for every variant compared in one table.
Metrics are the Phase 8.1 ones, computed by the unchanged `eval/metrics.py`.
Percentiles use the existing nearest-rank definition. Queries: all positive
queries (51 in v1-dev) for quality metrics; negative queries only for the
separate negative report (top-1 score, empty keyword result rate), which does not
enter any decision.

**Primary metric: MRR@10.** The primary comparison is the paired difference
`delta = MRR@10(candidate) - MRR@10(S0)` over positive queries. Secondary
(reported, no decision except guard B): nDCG@10, Recall@1, Hit Rate@1, per-category
MRR@10 (`exact`, `paraphrase`, `cross_lang`). Recall@10 and Hit Rate@10 are
reported only (ceiling).

**Paired bootstrap:** resample query indices with replacement (the same indices
for both methods), `random.Random(20240602)`, 10 000 resamples, 95% percentile
interval with the index rule of `eval.metrics.bootstrap_ci`. Report `delta`, the
interval, and the numbers of queries where the candidate is better, worse and
equal (per-query reciprocal rank). Intervals of single methods are not used to
compare methods. The existing `bootstrap_ci` is not changed.

## 6. Gates (all must pass before any result is interpreted)

- **G1** (E1 only): S0 on the new code returns the same top-10 order and scores
  (tolerance 1e-6) as `eval/artifacts/v1/semantic-dev/raw_results.jsonl`.
- **G2:** the chunks eligible for keyword and for semantic are the same set
  (by chunk id) in the evaluation database, and the responses report equal
  `semantic_documents` and `keyword_documents`.
- **G3:** rankings are identical in all measured passes.
- **G4:** the full test suite, `ruff check`, `ruff format --check`, `pip check`
  and `alembic check` pass; CI is green on Ubuntu and Windows.
- **G5:** the constants in code equal the frozen block of section 4, and the
  plan hash is recorded in the run configuration.
- **G6:** no held-out query was read, run or logged (`eval/runs/heldout_log.jsonl`
  unchanged) before stage C1.

A failed gate gives the outcome **INVALID**: no decision. The cause is fixed
without looking at quality results and the run is repeated under a new run id;
the invalid run stays in `eval/runs/` unedited.

## 7. Decision rules

Definitions, for a candidate against S0 on positive queries:

- `delta`, `L` = lower bound of the paired 95% interval of `delta`.
- **Guard A (categories):** for each of `exact`, `paraphrase`, `cross_lang`,
  `MRR_cat(S0) - MRR_cat(candidate) <= 0.05` (point estimates).
- **Guard B (Recall@1):** `Recall@1(candidate) >= Recall@1(S0)` (point estimates).
- **Latency T:** `p95(candidate) <= 2 * p95(S0)` **and** `p95(candidate) <= 100 ms`,
  both measured in the same run session. Only hybrid is judged on latency;
  keyword-only is reported.
- `delta` is compared after rounding to 3 decimals. Near-zero means `delta = 0.000`.

### 7.1 Exploratory stages (E1, E2): rules apply in this order, first match wins

| # | Condition | Outcome | Consequence |
| - | --------- | ------- | ----------- |
| 1 | any gate failed | INVALID | fix and rerun (section 6) |
| 2 | latency T failed (any quality) | LATENCY_FAIL | not advanced; any optimisation that changes retrieval is an amendment |
| 3 | guard A or guard B failed (any `delta`) | GUARD_FAIL | not advanced; the degradation is documented |
| 4 | `delta >= 0.030` | ADVANCE | eligible to become the frozen candidate; `L` is informational |
| 5 | `0.000 < delta < 0.030` | SMALL_GAIN | eligible for confirmation only if the owner decides; best possible final label is OPTIONAL |
| 6 | `delta <= 0.000` | NO_GAIN | not advanced; hybrid stays experimental |

### 7.2 Confirmatory stage (C1, frozen candidate): first match wins

| # | Condition | Documented status of the candidate |
| - | --------- | ---------------------------------- |
| 1 | any gate failed | INVALID (no status; repeat allowed only for an infrastructure fault, logged) |
| 2 | latency T failed | NOT_RECOMMENDED (latency); opt-in mode only, with the measured cost stated |
| 3 | guard A or B failed | NOT_RECOMMENDED (degrades a category or Recall@1) |
| 4 | `delta >= 0.030` and `L > 0` | **RECOMMENDED** |
| 5 | `delta >= 0.030` and `L <= 0` | OPTIONAL (large but not statistically established) |
| 6 | `0.000 < delta < 0.030` | OPTIONAL (below the minimum worthwhile gain; note whether `L > 0`) |
| 7 | `delta <= 0.000` | NOT_RECOMMENDED (no gain; note whether the upper bound is below 0) |

These rows are exhaustive and mutually exclusive. The default search mode stays
`semantic` in every outcome; making `hybrid` the default is a separate decision
that requires RECOMMENDED. The `hybrid` and `keyword` modes remain available in
the API in all outcomes, with the status written in `README.md`. Removing a
component needs a separate decision.

The same tables apply to keyword-only as information only: it is not a candidate.

## 8. Selecting and freezing the final candidate

1. **E1 (v1-dev):** run S0, K1-K3, H1-H3. Provisional pick among **H1 and H2
   only** (production configuration): the larger `delta`; if the two differ by
   less than 0.010, H1 (the plain `ts_rank`). Then run Hk20 and Hk100 on that
   pick. Choose `k` by the larger `delta`; if the best differs from k=60 by less
   than 0.010, keep 60. If H3 exceeds the best `simple` hybrid by 0.030 or more,
   record it as a finding for a separate decision; it is never selected.
2. **Level 1 freeze (method):** this plan, the frozen parameters and the code of
   8.2.1-8.2.3 are committed and tagged `phase-8.2-method-frozen` before dataset
   v2 is authored. v2 (corpus, development and held-out queries and annotations)
   is then written and frozen, with its manifest, without running any retrieval
   method on it.
3. **E2 (v2-dev):** repeat the identical nine-variant procedure and rules. The
   result on v2-dev replaces the v1-dev pick. If E2 yields no ADVANCE and no
   SMALL_GAIN, no candidate is frozen and C1 is not run.
4. **Level 2 freeze (candidate):** the selected variant is written to
   `eval/plans/phase-8.2-frozen-candidate.json` (variant id, mode parameters,
   `keyword_signature`, `fusion_signature`, `k`, commit hash, dataset v2
   `dataset_sha256`, hashes of the E2 artifacts), committed, pushed, CI green.
   Only then may the held-out run start.
5. **C1:** exactly one held-out run of S0 and the frozen candidate with
   `--confirm-heldout`. Both variants are run in the same session. Results are
   archived under `eval/artifacts/v2/` unedited, and the status of section 7.2
   is documented.

## 9. Dataset v2 requirements (stage 8.2.4, outside this plan's execution)

At least 60 documents and 300 chunks (longer texts and near-duplicate facts),
at least 100 development and 150 held-out queries, more graded queries, the same
categories, v2 annotated by evidence text as in v1, authored without seeing any
retrieval output on v2. Semantic baseline S0 is re-measured on v2-dev. v1 and its
archive are not modified. Document deletion (Phase 7.1) is implemented before
E2, so that the frozen code is the final code.

## 10. Limitations that apply to every conclusion

`ts_rank` and `ts_rank_cd` do not use inverse document frequency (it is not BM25).
`simple` has no morphology, so Ukrainian and English inflections do not match.
The stop-word lists are short and hand-made. Corpora are synthetic with one
annotator, who also designed the method. Category slices of 15 queries cannot
prove non-inferiority, so guard A relies on point estimates and is weak
evidence. Latency is measured in-process on one machine with a small corpus;
index use is confirmed separately with `EXPLAIN`, not by timing. Selection among
nine variants on `dev` inflates the dev `delta`.

## 11. Out of scope

Document deletion, `pg_trgm`, Hunspell, Python stemmers, neural reranking, LLM
use, approximate indexes, changes to the chunker or extractor, and any change to
dataset v1 or its archived artifacts.

## 12. Amendments

An amendment is a new commit that adds a dated section below with the reason, the
changed values, the new file hash and the stage it applies from. It may not be
motivated by a quality result of a held-out run. Runs made under the previous
plan hash stay valid as exploratory evidence only. No amendments yet.
