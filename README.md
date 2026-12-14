# AlnairMind AI (ALNAIR)

An AI-powered document intelligence platform, built incrementally as an
independent AI engineering project.

> **Status:** Phase 2.2.1 (common document validation). The application
> is an API skeleton. No AI capabilities are implemented yet.

## Motivation

Calling a hosted language model with a document attached is easy. Building a
system whose answers can be traced to sources, measured and trusted is not.
ALNAIR exists to work through that whole pipeline (ingestion, parsing,
retrieval, generation and evaluation) with production-oriented engineering while
keeping its educational and research value.

## Long-term goals

- A production-oriented platform for working with PDF and DOCX documents.
- Answers grounded in the documents, with verifiable source citations.
- Retrieval and generation quality that is measured rather than assumed.
- A codebase that stays readable and tested as it grows.

## Current implementation status

| Method | Path                | Behaviour                                          |
| ------ | ------------------- | -------------------------------------------------- |
| GET    | `/`                 | Returns the application name and status            |
| GET    | `/health`           | Returns `{"status": "ok"}`                         |
| POST   | `/documents/upload` | Checks upload metadata and size; returns metadata  |

## Upload validation

`POST /documents/upload` accepts exactly one multipart part, a file named
`file`. A successful response is `200` with `filename` and `content_type`, both
as submitted.

| Rule | Status | `code` |
| ---- | ------ | ------ |
| Exactly one part, named `file` | `422` | `unexpected_parts` |
| Filename is not empty or whitespace and has at most 255 characters | `422` | `invalid_filename` |
| Filename contains no `/` or `\`, no drive prefix such as `C:` and no control characters | `422` | `invalid_filename` |
| Filename has a name before the extension | `422` | `invalid_filename` |
| Extension is `.pdf` or `.docx`, in any letter case | `415` | `unsupported_media_type` |
| Declared MIME type is the PDF or DOCX type, written exactly | `415` | `unsupported_media_type` |
| Extension and declared MIME type agree | `415` | `type_mismatch` |
| File is within the document size limit | `413` | `payload_too_large` |
| File is not empty | `422` | `empty_file` |

The first rule that fails determines the response. Invalid filenames are
rejected, never cleaned up. Unicode names, including Ukrainian ones, are
accepted; the length limit counts characters, not bytes.

**These rules do not verify document structure.** Any non-empty bytes with a
matching name and MIME type are accepted.

Filename details:

- Percent sequences such as `%2F` are kept as literal text and not decoded.
  Browsers send quotes and line breaks in this form.
- A backslash anywhere in the part header, other than in an escaped quote, is
  rejected. The multipart parser would otherwise shorten `C:\dir\a.pdf` to
  `a.pdf` before the application sees it.
- The extended `filename*=` syntax is ignored, as RFC 7578 requires.
- Bytes that are not valid UTF-8 are decoded as Latin-1.
- Characters that only affect display, such as right-to-left overrides, are
  accepted. Escape filenames before showing them.

### Error responses

Errors raised by the application have this shape:

```json
{"detail": "The file is empty.", "code": "empty_file"}
```

Three responses come from the framework and have no `code`:

| Situation | Response |
| --------- | -------- |
| `file` is missing or is not a file | `422`, FastAPI's `detail` list |
| Malformed multipart data | `400` with `detail`, or `422` for a truncated body |
| Request body over the limit | `413`, see below |

## Planned capabilities

None of the following is implemented yet:

- Secure document validation and storage
- PDF and DOCX parsing and text extraction
- Document metadata management
- Text preprocessing and chunking
- Embedding generation, vector storage and semantic search
- Hybrid retrieval and reranking
- Retrieval-augmented generation and question answering with citations
- Document summarization and comparison
- Detection of potential contradictions and risks
- Evaluation of retrieval and generation quality

## Technology stack

- Python 3.12
- FastAPI, served by Uvicorn
- python-multipart for file uploads
- pydantic-settings for configuration
- pytest and FastAPI `TestClient` (with httpx2) for tests
- Ruff for linting and formatting

## Installation (Windows, PowerShell)

Requires Python 3.12 and Git. Run all commands from the repository root.

```powershell
# Create the virtual environment (skip if .venv already exists)
py -3.12 -m venv .venv

# Activate it
.\.venv\Scripts\Activate.ps1

# Install runtime and development dependencies
python -m pip install -r requirements-dev.txt -c constraints.txt
```

For runtime dependencies only:

```powershell
python -m pip install -r requirements.txt -c constraints.txt
```

If PowerShell refuses to run the activation script, allow scripts for the
current session with `Set-ExecutionPolicy -Scope Process RemoteSigned`.

## Dependencies

| File                   | Contents                                          |
| ---------------------- | ------------------------------------------------- |
| `requirements.txt`     | Direct runtime dependencies, exact versions       |
| `requirements-dev.txt` | Direct development dependencies, exact versions   |
| `constraints.txt`      | Exact versions of all packages, direct and not    |

The requirements files say what to install. The constraints file says which
version to use for anything that gets installed. Always pass it with `-c`;
without it, pip picks the newest compatible transitive versions.

### Updating dependencies

1. Create a throwaway Python 3.12 environment outside the repository.
2. Change the version in `constraints.txt`, and in the requirements file too if
   the dependency is direct. To refresh many transitive packages, comment out
   their constraints and let pip resolve them.
3. Install with the command above into the throwaway environment, then read the
   resolved versions with `python -m pip freeze`.
4. Copy the versions into `constraints.txt` by hand. Keep the platform markers:
   Windows never reports `uvloop`, and Linux never reports `colorama`.
5. Make sure every line of `pip freeze` has an entry. pip does not report
   packages that are missing from a constraints file.
6. Check the changed versions for security advisories (the package's PyPI page
   or the GitHub Advisory Database).
7. Run all checks on Windows and on Linux (WSL, a container, or CI).

To bring an existing environment in line, run the install command again. It does
not remove packages that are no longer needed.

### Reproducibility limitations

Constraints are not a lock file:

- No hashes: pip does not verify that a downloaded file is the one tested.
- Completeness is not enforced: a newly required package is installed unpinned.
- pip, build tools and the Python patch version are not pinned.
- Only CPython 3.12 on x86-64 Windows and Linux is covered. macOS, ARM and other
  Python versions are untested.
- Platform wheels differ, so installations are not byte-identical across systems.
- Advisories are not monitored automatically.

A hash-verified lock (for example generated by `pip-compile --generate-hashes`
or `uv pip compile --universal`) would address the first two points.

### OpenTelemetry version

FastAPI depends on `opentelemetry-api`. Releases from 1.46.0 deprecate
`opentelemetry._logs`, which FastAPI 0.142.2 imports, causing a
`DeprecationWarning`. The constraint therefore stays at 1.45.3. Revisit it when
FastAPI is upgraded; FastAPI 0.168.1 is known to prefer the new module name when
it is available.

## Running the application

```powershell
python -m uvicorn app.main:app --reload
```

- API: <http://127.0.0.1:8000>
- Swagger UI: <http://127.0.0.1:8000/docs>

`--reload` is intended for development only. Keep the default `127.0.0.1` host:
the application must not be exposed to other machines yet.

## Configuration

| Variable                           | Default    | Meaning                          |
| ---------------------------------- | ---------- | -------------------------------- |
| `ALNAIR_MAX_DOCUMENT_SIZE_BYTES`   | `20971520` | Largest accepted file (20 MiB)   |
| `ALNAIR_MULTIPART_OVERHEAD_BYTES`  | `65536`    | Extra allowance for the request  |

Both must be positive integers; otherwise the application fails to start.
Changes need a restart. Misspelled variable names are silently ignored.

The application does not read `.env` files itself. To use one, copy
`.env.example` to `.env` and start the server with `--env-file .env`.

In code, `create_app(Settings(...))` from `app.main` and `app.config` builds an
independently configured application.

## Upload size limits

There are two limits:

| Limit         | Value                     | Applies to                | Checked |
| ------------- | ------------------------- | ------------------------- | ------- |
| Request body  | document size + overhead  | Whole body, all framing   | Before and during multipart parsing, by Starlette's `RequestBodyLimitMiddleware` |
| Document size | `MAX_DOCUMENT_SIZE_BYTES` | The uploaded file's bytes | After parsing, by the upload endpoint |

A file exactly at the document limit is accepted; one byte more is rejected. If
the overhead allowance is smaller than the multipart framing of a request (for
example because of a very long filename), a file near the limit is rejected.

### HTTP 413 responses

Clients should rely on the status code. The body has one of two formats:

| Situation                                           | Body |
| --------------------------------------------------- | ---- |
| `Content-Length` declares more than the body limit  | Plain text `Content Too Large` |
| Body exceeds the limit while being received         | `{"detail": "Content Too Large"}` |
| Body fits, but the file exceeds the document limit  | `{"detail": "The document exceeds the maximum allowed size.", "code": "payload_too_large"}` |

The difference between plain text and JSON comes from Starlette and is accepted
for now.

The middleware covers **every route**:

- A declared `Content-Length` over the limit is rejected on any path.
- Received bytes are counted only when a route reads the body. A streamed body
  sent to `/health` is not counted.

The limit counts bytes actually received, so a missing or understated
`Content-Length` does not bypass it. Uvicorn frames a request by its
`Content-Length`, so an understated value truncates the upload, which is then
rejected with `400` or `422`.

A client that is still sending when the server answers `413` may see a connection
error instead of the response.

### Temporary files

Multipart parsing writes files larger than 1 MiB to the system temporary
directory. A rejected request can therefore create a temporary file before the
limit is reached; the file never grows beyond the request-body limit.

Tests confirm that these files are closed and removed after accepted, oversized,
malformed, disconnected and cancelled requests.

Known limitations:

- If a body ends in the middle of a file part, the parser does not close that
  file explicitly. CPython releases it when the parser is discarded.
- A body whose file part is complete but which lacks the final boundary is
  accepted.
- If the process is killed, operating-system cleanup is all there is.

## Testing

```powershell
python -m pytest
```

Tests run in-process and need no server, database, API key or network access.

## Linting and formatting

```powershell
python -m ruff check .
python -m ruff format --check .

# Apply fixes
python -m ruff check --fix .
python -m ruff format .
```

## Continuous integration

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs on
pushes and pull requests targeting `main` and `develop`. With Python 3.12 on
Ubuntu it installs `requirements-dev.txt` with `constraints.txt`, then runs
`pip check`, the Ruff lint and format checks, and the test suite. It uses no
secrets and deploys nothing.

## Current limitations

- **Document structure is not validated.** Signatures, PDF structure and DOCX
  archives are not inspected, and nothing scans for malware.
- **Rejected requests are still parsed in full.** Extra parts are refused only
  after parsing, within the request-body limit.
- **Size limits apply per request only.** Concurrent uploads can together use a
  large amount of disk and memory, and slow clients can hold connections open.
  There are no request timeouts or concurrency limits in the application.
- **Filenames are untrusted metadata.** They are validated but remain
  client-supplied and must not be used as filesystem paths.
- **Files are not stored or parsed.**
- **No authentication, authorization, storage quotas or rate limiting.**
  Authentication and quotas are planned for Phase 4. Until then, run the
  application locally only.
- `/health` only shows that the process responds; there are no dependencies to
  check yet.
- Dependency versions are constrained but not hash-locked
  (see [Reproducibility limitations](#reproducibility-limitations)).

Do not expose this application to untrusted networks in its current state.

## Roadmap

1. Project foundation, testing and basic CI
2. Secure document validation and storage
3. PDF and DOCX parsing
4. Document metadata and database integration
5. Text preprocessing and chunking
6. Embedding generation
7. Vector search
8. Hybrid retrieval and reranking
9. RAG pipeline and source citations
10. Advanced document intelligence
11. Evaluation, benchmarking and research
12. Deployment and production hardening

See [docs/ROADMAP.md](docs/ROADMAP.md) for deliverables and acceptance criteria.
