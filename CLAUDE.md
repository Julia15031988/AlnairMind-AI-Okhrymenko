# CLAUDE.md

## Project purpose

AlnairMind AI (ALNAIR) is an AI-powered document intelligence platform for PDF
and DOCX documents, developed incrementally with both production-oriented and
educational/research goals. It is not intended to be a thin wrapper around an
LLM API. Phases are defined in `docs/ROADMAP.md`.

## Current architecture

```
app/
  main.py              create_app(settings) factory, root and health endpoints,
                       request-body limit middleware
  config.py            Settings (ALNAIR_ environment variables)
  routers/documents.py POST /documents/upload (HTTP only)
  validation/          upload rules and error codes (no HTTP imports);
                       common.py, pdf.py, docx.py
  concurrency.py       bounded worker threads that finish before cancellation
  storage/             DocumentStorage protocol (base.py) and LocalDocumentStorage
                       (local.py): staged, atomically published documents
  db/                  SQLAlchemy models, sessions, repository (PostgreSQL),
                       vector.py (pgvector column type)
  embedding/           Embedder protocol, EmbeddingConfig, SentenceTransformerEmbedder
  routers/search.py    POST /search (embed endpoint is in routers/documents.py)
  services/search.py   embed_document and search (sync)
  chunking/            Chunker protocol and StructureChunker
  services/processing.py register, extract, persist, chunk (sync)
  extraction/          text extraction: pdf.py, docx.py, service.py, base.py
  schemas/documents.py DocumentMetadata response model
  schemas/extraction.py ExtractedText result model (shared by all formats)
  services/documents.py document identity, SHA-256 and metadata (synchronous)
  errors.py            error schema and error code to HTTP status mapping
eval/                  retrieval evaluation (Phase 8.1): frozen dataset v1, metrics,
                       resolver, runner, plans/ (registered protocols); not imported by app/ (see eval/README.md)
tests/                 pytest API tests using FastAPI TestClient
.github/workflows/     CI: pip check, Ruff, pytest (no deployment)
docs/ROADMAP.md        Proposed phases and acceptance criteria
```

Documents are stored on the local filesystem (Phase 2.4) and their text can be
extracted (Phase 3, no OCR). PostgreSQL (optional, `ALNAIR_DATABASE_URL`) stores documents, extractions and
chunks; Alembic migrations are in `migrations/`. Chunks can be embedded locally (Phase 6, optional torch stack) and searched by
exact cosine similarity with pgvector (Phase 7). There is no LLM, RAG, OCR,
reranking, hybrid search or approximate index yet. Do not describe planned
capabilities as implemented.

## Commands

Windows, PowerShell, Python 3.12, virtual environment in `.venv`.

```powershell
# Install
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -c constraints.txt

# Run (Swagger UI: http://127.0.0.1:8000/docs)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload

# Database (Docker Desktop; see README "Database")
docker compose up -d --build
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check   # models match migrations

# Test (PostgreSQL tests need ALNAIR_TEST_DATABASE_URL, else they are skipped)
.\.venv\Scripts\python.exe -m pytest

# Lint and format check
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .

# Dependency consistency
.\.venv\Scripts\python.exe -m pip check
```

CI runs these checks on Python 3.12 (Ubuntu and Windows) for pushes and pull
requests targeting `main` and `develop`. A local pass does not mean that CI
passed.

## Language

- Source code, comments, docstrings and technical documentation: English.
- Explanations and development reports to the project owner: Ukrainian.

## Configuration

- Add a setting only when the code that uses it is implemented, and add it to
  `.env.example` and `README.md` at the same time.
- Read settings from `app.state.settings`; do not create global settings objects.
- Tests use `create_app(Settings(...))` with small limits.

## Document identity

- `document_id` is a server-generated UUID4; never derive it from the filename or
  content. Create identity only after validation succeeds.
- `sha256` covers the original uploaded bytes; `created_at` is UTC.

## Document storage

- Storage code lives in `app/storage/` and must not import FastAPI. Paths come
  only from the server-generated UUID and fixed names, never from a filename.
- Call storage only through `run_to_completion_in_thread` with
  `app.state.storage_limiter`; never on the event loop.
- Publish with `os.rename` of a complete staging directory; never write into the
  final directory, never use `os.replace` or check-then-rename.
- Rollback and recovery must never follow links and never touch committed
  documents. Storage failures are `StorageError`: HTTP 503 `storage_unavailable`,
  no paths or OS error text in responses.
- Tests get an isolated `ALNAIR_STORAGE_ROOT` from `tests/conftest.py`; never
  use the module-level `app` in tests (it reads settings at import).
- Supported model: one process per storage root; no deduplication, retrieval or
  public deletion yet.

## Database and chunking

- The filesystem stays the source of truth for originals. Write the file first,
  then the row; never claim cross-system atomicity. Registration is idempotent.
- Database code is synchronous; call it through `run_to_completion_in_thread`
  (`storage_limiter` for queries, `parser_limiter` for processing).
- Every schema change is an Alembic migration (`alembic revision --autogenerate`,
  then review); `alembic check` must report no drift. Never edit an applied one.
- Never log or return database exceptions or the URL (`SecretStr`); wrap errors
  as `DatabaseUnavailableError` through `app.db.session.transaction`.
- PostgreSQL tests use a per-session database from `tests/conftest.py`; do not
  replace them with SQLite. CI fails if `ALNAIR_TEST_DATABASE_URL` is missing.
- A chunker implements `Chunker`; its `signature` identifies strategy and
  parameters. Change the signature (or `EXTRACTOR_VERSION`) when output changes.
- Compose builds PostgreSQL 17 with pgvector from `docker/postgres`.
- Compose binds PostgreSQL to loopback port 5433; keep it local-only.

## Embeddings and search

- The model sits behind the `Embedder` protocol (`app/embedding/base.py`). Routine
  tests use `tests/fake_embedder.py`; real-model tests are gated by
  `ALNAIR_RUN_MODEL_TESTS=1`. CI never downloads a model.
- `EmbeddingConfig.signature` covers model, revision, dimension, normalization
  and E5 prefixes. Change it whenever vectors change. Search must keep joining
  on the signature and on the chunker signature (`chunked_with`); never search
  vectors of another configuration.
- Never truncate input to the token limit: raise `InputTooLongError`.
- Torch and Sentence Transformers are optional (`requirements-embeddings.txt`,
  `constraints-embeddings.txt`) and imported only inside the loader. Core
  requirements and CI stay free of them.
- Run inference through `run_to_completion_in_thread` with `embedding_limiter`
  (1 slot), never inside a database transaction. Never log or return model
  errors, texts or paths.
- Search is exact cosine (`<=>`); adding an approximate index is a decision to
  ask about. Never delete or recreate the `alnair_pgdata` volume without approval.
- The PostgreSQL image must contain pgvector (`docker/postgres/Dockerfile`).

## Retrieval evaluation

- `eval/` is outside the application: `app/` never imports it. Its dataset
  versions are immutable (`eval/datasets/<version>/manifest.json` holds the
  hashes); change a dataset, a chunker or the extractor only as a new version.
- Annotations name evidence by text, resolved to chunks by `eval/pipeline.py`;
  never annotate by chunk index. Keep one item per chunk within a query.
- Development queries are for analysis and tuning. Held-out queries are run
  rarely, with `--confirm-heldout`, and never used for tuning.
- Run results (`eval/runs/`) are ignored by Git and never edited. Real-model runs
  need approval (model download, PostgreSQL). Compare methods only on the same
  dataset version and pipeline, through the `Retriever` protocol.
- If a change affects retrieval behaviour (for example deletion filters), repeat
  the baseline before comparing methods.
- Experiments follow a plan registered in `eval/plans/` before they run; its hash is
  recorded in each run. Frozen parameters change only by a dated amendment. Selection
  on `dev` is exploratory; the held-out split is run once, after the candidate is
  frozen. Phase 8.2 plan: `eval/plans/phase-8.2-comparison-plan.md`.

## Text extraction

- One extractor per format in `app/extraction/`, all returning `ParsedDocument`;
  `service.py` turns it into the `ExtractedText` API model. Add a format by
  adding an extractor and an entry in `_EXTRACTORS`.
- Runs through `run_to_completion_in_thread` with `parser_limiter`. Reads the
  stored original through `storage.open_content`; never modify stored files.
- DOCX XML is parsed with defusedxml (`forbid_dtd=True`) as an event stream,
  never into a tree. Never log or return parser messages or document text.
- Extraction failures are a `failed` result, not an exception; a missing
  document is `DocumentNotFoundError` (404).
- Test documents come from `tests/factories.py` (`make_text_pdf`,
  `make_text_docx`, `make_scanned_pdf`); no fixtures are committed.

## Error handling

- Raise `DocumentValidationError` with an `ErrorCode`; the HTTP status is mapped
  in `app/errors.py`. Error codes are part of the API contract.
- Never put submitted values, paths or exception text into `detail`.
- Reject invalid filenames; never sanitize them.

## Document parsing

- Run parsers through `run_to_completion_in_thread`, never on the event loop.
- Parse strictly; do not repair documents without an approved, documented policy.
- Never log or return parser exception messages; they can quote document content.
  Check that a parsing library's own log messages cannot quote it either.
- Parse XML from documents only with defusedxml, with DTDs forbidden.
- Never extract archive entries to the filesystem.
- All parsers share `app.state.parser_limiter`; do not add separate pools.
- Generate test documents in code (`tests/factories.py`); commit no fixtures.

## Coding conventions

- Prefer explicit, readable, maintainable Python.
- Annotate all function parameters and return values.
- Separate concerns: routers handle HTTP; move business logic into its own
  modules once it appears.
- Avoid premature abstraction and overengineering.
- Ruff configuration in `pyproject.toml` is authoritative.
- LF line endings (enforced for tracked text formats by `.gitattributes`).
- UTF-8 without BOM. In Windows PowerShell 5.1, `>` writes UTF-16.
- Dependencies: runtime in `requirements.txt`, development in
  `requirements-dev.txt`. Do not add a second dependency management system.
  `pyproject.toml` holds tool configuration only.
- Pin direct dependencies to exact versions (`==`). Change a version only
  deliberately, and run all checks afterwards.
- `constraints.txt` pins all packages for Windows and Linux; install with `-c`.
  Update it together with the requirements files, keep its platform markers,
  and never replace it with `pip freeze` output. Follow "Updating dependencies"
  in `README.md`.
- Keep `opentelemetry-api` at 1.45.x (at least 1.45.2) until FastAPI is
  upgraded; see "OpenTelemetry version" in `README.md`.

## Git workflow

- Work happens on `develop`; `main` is the primary branch.
- Never commit, push, merge or switch branches without explicit user approval.
- Never run destructive Git operations (reset, checkout/restore over changes,
  clean, force push, history rewriting).
- Preserve existing staged and unstaged work.

## Security requirements

- Never commit secrets. Keep them in ignored `.env` files.
- Treat uploaded files, filenames and MIME types as untrusted input.
- A declared MIME type is not proof of file content.
- Structural validation is never a guarantee that a document is free of malware.
- The application is local-only until authentication and storage quotas exist
  (Phase 4). Do not suggest or configure public exposure.
- Document processing must have process isolation and resource limits before it
  is exposed publicly.
- Keep request-body protection (`RequestBodyLimitMiddleware`) in place; do not
  replace it with custom code without approval.
- Never build filesystem paths from client-supplied filenames.
- Do not log document contents or secrets.

## Documentation requirements

- Update `README.md` when behaviour, setup or limitations change.
- Keep implemented and planned functionality clearly separated.
- Update this file when architecture or commands change.

## Incremental development rules

- Work only within the approved task and phase.
- Do not introduce architectural changes without approval.
- Preserve backward compatibility (endpoint paths and response contracts) unless
  a change is explicitly approved.
- Technologies listed as candidates in the roadmap are not decisions; ask before
  adopting one.
- Do not modify unrelated projects.
- Never fabricate test results.
- Never silently modify experimental results.

## Definition of done

1. The behaviour is implemented and stays within the approved scope.
2. New features have appropriate automated tests.
3. `pytest`, `ruff check`, `ruff format --check` and `pip check` all pass.
4. Documentation and limitations are up to date.
5. `git status` and `git diff` show no unrelated changes.
6. The report to the owner is in Ukrainian and states what was not verified.
