# AlnairMind AI (ALNAIR)

An AI-powered document intelligence platform, built incrementally as an
independent AI engineering project.

> **Status:** Phase 2.2.2 (PDF structural validation). The application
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

These common rules do not look inside the file. PDF files are then checked as
described below; **DOCX content is not inspected yet**, so any non-empty bytes
with a DOCX name and MIME type are accepted.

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

### PDF structural validation

PDF uploads that pass the rules above are parsed with pypdf. All failures are
`422`.

| Rule | `code` |
| ---- | ------ |
| Starts with `%PDF-1.x` or `%PDF-2.x` at byte 0, with nothing before it | `invalid_document` |
| `%%EOF` appears in the last 1024 bytes | `invalid_document` |
| Cross-reference table, trailer `/Root` and page tree are readable | `invalid_document` |
| Not encrypted, including with an empty password | `encrypted_document` |
| Has at least one page | `invalid_document` |
| Has no more than `ALNAIR_MAX_PDF_PAGES` pages | `pdf_page_limit_exceeded` |

**Parsing policy: strict, no repair.** pypdf runs with `strict=True`. Documents
with wrong cross-reference offsets or missing page objects are rejected, although
many viewers would repair and open them. Some real files produced by faulty
software will be refused; saving them again in a PDF viewer usually fixes this.
The end-marker and `/Root` rules are additional because pypdf tolerates both
defects even in strict mode. Compatibility has not been measured on a corpus of
real-world documents.

Limits of this check:

- Page contents, fonts and images are not decoded, so damage inside them is not
  detected. No text is extracted and nothing embedded is executed.
- A file cut exactly at the end of an earlier incremental revision is a valid
  document and is accepted.
- A few bytes after `%%EOF` are accepted, as are files that are also valid as
  another format (polyglots) if they start with the PDF signature.
- Certificate-based (public-key) encryption is rejected as `invalid_document`,
  not `encrypted_document`.

**A successful check is not a malware scan.** JavaScript, attachments, launch
actions and external links are neither detected nor removed.

The default limit of 1000 pages covers ordinary reports, contracts and most
books, while validating that many took about 0.3 s on the development machine.
Later processing cost grows with page count.

### Resource protection

- Parsing runs in worker threads, at most 2 at a time per process. Other requests
  wait; the number of waiting requests is not limited.
- **A running parser cannot be stopped, and there is no time limit.** A cancelled
  request waits for its thread to finish.
- Walking the page tree stops at `2 × page limit + 100` nodes. Reading the
  cross-reference table and arrays happens first: a 10 MiB file declaring
  100 000 pages took about 4 s and 40 MiB before rejection.
- Parser limits against oversized streams are pypdf's defaults. Memory use and
  CPU time are not bounded by the application.
- Before documents from untrusted users are processed publicly, parsing must
  move to isolated processes with CPU, memory and time limits.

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
- pypdf 7.4.0 for PDF structural validation
- AnyIO for running the PDF parser in worker threads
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
| `ALNAIR_MAX_PDF_PAGES`             | `1000`     | Largest accepted PDF page count  |

All must be positive integers; otherwise the application fails to start.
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

- **DOCX structure is not validated.** DOCX archives are not inspected.
- **Nothing scans for malware.** PDF validation is structural only, and runs
  without process isolation or time limits.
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
