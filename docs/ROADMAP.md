# ALNAIR Roadmap

This is a proposal, not a commitment. Scope is approved one phase at a time.

**Candidates, not decisions:** PostgreSQL, pgvector, local embedding models, and
external or local LLM providers. Each is chosen in the phase that first needs it,
after comparing alternatives.

Every phase also requires: automated tests for new behaviour, passing lint and
format checks, and updated documentation.

## Phase 1: Project foundation, testing and basic CI

- **Purpose:** establish a tested, documented baseline.
- **Deliverables:** pytest and Ruff configuration, API tests, pinned direct
  dependencies, a basic GitHub Actions workflow, README, project instructions,
  this roadmap.
- **Dependencies:** none.
- **Acceptance criteria:** tests, lint, format check and `pip check` pass;
  existing endpoints keep their paths and successful responses; CI runs the
  same checks on `main` and `develop`.

## Phase 2: Secure document validation and storage (complete)

- **Purpose:** accept only plausible documents and keep them safely.
- **Deliverables:** size limits, content-based type detection, safe
  server-generated storage names, a storage interface with a local
  implementation, error contract for rejected files.
- **Dependencies:** Phase 1.
- **Acceptance criteria:** mislabelled, oversized and empty files are rejected;
  client filenames never influence storage paths; tests include malicious inputs
  such as path traversal and malformed DOCX archives.
- **Proposed requirements:**
  - Configurable maximum upload size, default 20 MiB.
  - Reject empty filenames. This changes the current behaviour, which returns
    `200`.
  - Validate actual document content.
  - Generate server-controlled storage identifiers.
  - Prevent path traversal.
  - Protect against oversized requests and malicious archives.
  - Add comprehensive security and regression tests.
- **Subphases:**
  - 2.1 Configuration and request protection (implemented).
  - 2.2.1 Common document validation and error schema (implemented).
  - 2.2.2 PDF structural validation (implemented).
  - 2.2.3 DOCX structural validation (implemented).
  - 2.2.4 Validation integration and security review (implemented).
  - 2.3 Document identity and metadata (implemented).
  - 2.4 Storage service (implemented).
  - 2.5 Integration check of the ingestion pipeline (implemented). The
    pipeline (upload, validation, identity, hash, metadata, storage, errors)
    is covered by `tests/test_upload_storage.py`, `test_upload_integration.py`
    and the workflow tests in `tests/test_document_text.py`. No further
    security audit was done in this phase.
- **Approved decisions:**
  - API contract changes are introduced by the subphase that needs them.
  - Use Starlette's `RequestBodyLimitMiddleware`; accept its two `413` formats.
  - PDF validation may use worker threads during local development. Process
    isolation and resource limits are required before public exposure.
  - Duplicates are allowed; each successful upload gets a new UUID.
  - Metadata is kept in `metadata.json` until Phase 4.
  - Phase 2.4 storage: `DocumentStorage` protocol with a local implementation;
    staging directory plus `os.rename` publication; one process per storage
    root; recovery of abandoned staging at startup; storage failure is `503`
    `storage_unavailable`. Retrieval, deletion endpoints, deduplication and
    cloud storage are not part of it.
  - Reject PDF files with bytes before the PDF signature.
  - Reject DOCX macros. External hyperlinks are allowed as metadata, and
    external resources are never retrieved automatically.
  - Authentication and storage quotas arrive in Phase 4; until then the
    application stays local-only.
- **Phase 2.1 acceptance criteria:**
  - Limits are configurable and invalid configuration stops startup.
  - Over-limit requests get `413` with a declared, missing or understated
    `Content-Length`, and do not reach the upload endpoint.
  - A file exactly at the document limit is accepted; one byte more is rejected.
  - Temporary files do not outlive rejected, interrupted or malformed uploads.
  - The behaviour is verified against a real Uvicorn server.

## Phase 3: PDF and DOCX parsing (MVP implemented)

- **Status:** `GET /documents/{id}/text` extracts text on demand from stored
  PDF and DOCX files (page numbers, headings, tables, Unicode). OCR, cached
  results, headers/footnotes/text boxes and per-page scan detection in mixed
  PDFs are not implemented; results are not persisted until Phase 4.

- **Purpose:** turn stored documents into structured text.
- **Deliverables:** parser per format behind a common output model, preserved
  page or section positions, handling of encrypted, corrupted and image-only
  files, resource limits.
- **Dependencies:** Phase 2.
- **Acceptance criteria:** fixture documents yield the expected text and
  positions; failures produce explicit errors; image-only documents are reported
  rather than silently returned as empty. OCR is a separate scope decision.

## Phase 4: Document metadata and database integration (MVP implemented)

- **Status:** PostgreSQL (SQLAlchemy 2, Alembic, Docker Compose) stores
  documents, extractions and chunks; listing and processing endpoints exist.
  Not implemented: deletion (file plus derived data), authentication and
  ownership, quotas, backup. The decision to use PostgreSQL is made.

- **Purpose:** track documents and their processing state.
- **Deliverables:** data model, migrations, repository layer, endpoints to list,
  read and delete documents.
- **Dependencies:** Phases 2 and 3. Requires a database decision.
- **Acceptance criteria:** metadata survives restarts; migrations apply to an
  empty database; deleting a document removes its file and derived data.
  Authentication and document ownership must be decided here at the latest.

## Phase 5: Text preprocessing and chunking (chunking MVP implemented)

- **Status:** deterministic structure-aware character chunking with page,
  heading and block provenance (`app/chunking/`). Not implemented: text
  normalization beyond control-character removal, token-based sizes, offsets
  within blocks, alternative strategies for research.

- **Purpose:** prepare text for retrieval.
- **Deliverables:** normalization, configurable chunking strategies, chunk
  provenance (document, page or section, offsets).
- **Dependencies:** Phases 3 and 4.
- **Acceptance criteria:** chunking is deterministic; every chunk maps back to
  its source; size limits and overlap are tested.

## Phase 6: Embedding generation

**Status: MVP implemented** (`intfloat/multilingual-e5-small`, local, optional
torch stack, configuration signature stored with the vectors). Not done: a
baseline retrieval dataset and recall measurements.

- **Purpose:** represent chunks as vectors.
- **Deliverables:** embedding interface, one implementation, batching, recorded
  model name and version, a small baseline retrieval dataset.
- **Dependencies:** Phase 5. Requires a model decision.
- **Acceptance criteria:** vectors have the expected dimensions and are tied to
  their model version; tests run without network access; data privacy of the
  chosen model is documented.

## Phase 7: Vector search

**Status: MVP implemented** (pgvector, exact cosine search, `POST /search`,
document filter, provenance and scores). Not done: approximate index, recall@k
on a dataset, and removal of vectors when documents are deleted (there is no
deletion yet).

- **Purpose:** find semantically relevant chunks.
- **Deliverables:** vector storage and index, similarity search endpoint,
  metadata filtering, baseline retrieval metrics.
- **Dependencies:** Phases 4 and 6. Requires a vector store decision.
- **Acceptance criteria:** results carry provenance and scores; deleted documents
  never appear; recall@k and latency are recorded on the baseline dataset.

## Phase 8: Hybrid retrieval and reranking

**Status: 8.1 implemented** (`eval/`: frozen synthetic dataset v1 with 24
documents and 120 queries, metrics, resolver, runner and offline tests). Not
done: a held-out measurement, keyword search, fusion and reranking (8.2). The
Phase 7 development baseline is measured (`eval/reports/`). The 8.2 experimental protocol
(primary metric MRR@10, nine variants, frozen parameters, decision tables) is registered in
`eval/plans/phase-8.2-comparison-plan.md`; no 8.2 code or experiment exists yet. The 75-chunk corpus is small; see
`eval/README.md`.

- **Purpose:** improve relevance beyond vector similarity.
- **Deliverables:** keyword search, result fusion, optional reranker.
- **Dependencies:** Phase 7.
- **Acceptance criteria:** compared with the Phase 7 baseline on the same data;
  a component is kept only if its measured gain justifies its cost and latency.

## Phase 9: RAG pipeline and source citations

- **Purpose:** answer questions from document evidence.
- **Deliverables:** LLM provider interface, context assembly, question answering
  endpoint, citations, refusal when evidence is insufficient.
- **Dependencies:** Phase 8. Requires an LLM provider decision.
- **Acceptance criteria:** every citation resolves to a retrieved chunk;
  unanswerable questions are declined; prompt injection from document text is
  tested; tests use a fake provider.

## Phase 10: Advanced document intelligence

- **Purpose:** work across whole documents and document sets.
- **Deliverables:** summarization, comparison, detection of potential
  contradictions and risks.
- **Dependencies:** Phase 9.
- **Acceptance criteria:** findings cite their sources and are presented as
  potential issues, not conclusions; each feature has a labelled evaluation set.

## Phase 11: Evaluation, benchmarking and research

- **Purpose:** measure quality systematically and compare approaches.
- **Deliverables:** versioned datasets, reproducible evaluation runner, retrieval
  and generation metrics, experiment records.
- **Dependencies:** consolidates the measurements begun in Phase 6; full scope
  needs Phases 9 and 10.
- **Acceptance criteria:** results are reproducible from recorded configuration
  and data versions; raw results are preserved unmodified.

## Phase 12: Deployment and production hardening

- **Purpose:** run the platform reliably and securely.
- **Deliverables:** containerization, deployment pipeline (extending the basic
  CI from Phase 1), configuration and secret management, authentication and rate
  limiting, logging and monitoring, backup and restore, hash-verified
  dependency lock.
- **Dependencies:** the phases included in the release.
- **Acceptance criteria:** a clean environment can be deployed from documented
  steps; a security review has no unresolved critical findings; restore is
  tested.

## Known technical debt

Recorded for future work. None of these items is approved for implementation.

### Reproducibility

| Item                                                  | Planned            |
| ----------------------------------------------------- | ------------------ |
| Dependency versions are not hash-verified             | Phase 12           |
| A package missing from `constraints.txt` is not detected | Unscheduled     |
| pip, build tools and Python patch version not pinned  | Phase 12           |
| No automated advisory monitoring or update proposals  | Unscheduled        |
| `opentelemetry-api` held at 1.45.x                    | Next FastAPI update |

### Security

"Public" marks items that must be resolved before the application accepts
requests from untrusted users. None of them blocks Phase 2.3.

| Item                                                  | Planned            | Public |
| ----------------------------------------------------- | ------------------ | ------ |
| No authentication or authorization                    | Phase 4 at latest  | Yes    |
| No per-user storage quota                             | Phase 4            | Yes    |
| No request rate limiting                              | Phase 12           | Yes    |
| Unlimited queue of requests waiting for the parser    | Phase 12           | Yes    |
| No concurrency limit or slow-client timeout           | Phase 12           | Yes    |
| Parsers run inside the application process            | Before public use  | Yes    |
| No CPU or memory limit for parsing                    | Before public use  | Yes    |
| No parser execution deadline                          | Before public use  | Yes    |
| No malware scanning                                   | Before public use  | Yes    |
| PDF JavaScript, actions and attachments are kept      | Before public use  | Yes    |
| Embedded Office objects and ActiveX are kept          | Before public use  | Yes    |
| External relationships are kept; never fetch them     | Phase 3            | Yes    |
| Other XML parts are unparsed; parse with defusedxml   | Phase 3            | No     |
| Parsers for text extraction must not log content      | Phase 3            | No     |
| Compatibility untested with Word, LibreOffice, Docs   | Phase 3            | No     |
| Two different `413` response formats                  | Unscheduled        | No     |
| Truncated file parts are not closed explicitly        | Upstream Starlette | No     |
