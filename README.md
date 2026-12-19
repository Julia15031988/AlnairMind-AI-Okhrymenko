# AlnairMind AI (ALNAIR)

An AI-powered document intelligence platform, built incrementally as an
independent AI engineering project.

> **Status:** Phase 2.3 (document identity and metadata). The application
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
| POST   | `/documents/upload` | Validates and stores a PDF or DOCX; returns metadata |
| GET    | `/documents/{document_id}/text` | Extracts and returns the text of a stored document |
| GET    | `/documents` | Lists registered documents (needs the database) |
| POST   | `/documents/{document_id}/process` | Extracts, stores the result and chunks it (needs the database) |
| GET    | `/documents/{document_id}/chunks` | Returns the stored chunks (needs the database) |
| POST   | `/documents/{document_id}/embed` | Embeds the chunks of a processed document (needs the database and the model) |
| POST   | `/search` | Semantic search over embedded chunks (needs the database and the model) |

## Upload validation

An upload passes these stages in order. The first failure decides the response.

1. Request-body limit, before and during multipart parsing (`413`).
2. Form shape, filename, extension and MIME type, size, empty file.
3. PDF or DOCX structure, chosen by the accepted type, in a worker thread.
4. Identity, SHA-256 and metadata, in the same worker thread.

`POST /documents/upload` accepts exactly one multipart part, a file named
`file`. A successful response is `200` with the document's
[metadata](#document-identity-and-metadata).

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

These common rules do not look inside the file. PDF and DOCX files are then
checked structurally, as described below.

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

- pypdf skips page tree entries that are not dictionaries, even in strict mode.
  Its log messages are disabled because they quote document content.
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

### DOCX structural validation

A DOCX file is a ZIP package of XML parts. It is checked in this order, without
extracting anything to disk. All failures are `422`.

| Rule | `code` |
| ---- | ------ |
| Starts with a ZIP local file header | `invalid_document` |
| OLE file holding `EncryptionInfo` and `EncryptedPackage` streams | `encrypted_document` |
| Any other OLE file, such as a legacy `.doc` | `invalid_document` |
| Ends with a plain end record: no ZIP64, archive comment, leading or trailing data | `invalid_document` |
| Central directory is at most `entries × 512 + 4096` bytes | `archive_limit_exceeded` |
| No more entries than the limit | `archive_limit_exceeded` |
| Names are unique ignoring case, relative, without `..`, `.`, empty parts, `\`, drive letters or control characters | `unsafe_archive` |
| Entries are regular files or directories; no symbolic links or devices | `unsafe_archive` |
| No encrypted entries | `encrypted_document` |
| Only stored or deflated compression | `unsafe_archive` |
| No VBA parts or macro-enabled content types | `unsafe_archive` |
| No overlapping entries or unreferenced data between them; a data descriptor repeats the declared values | `unsafe_archive` |
| No Unicode path extra field with a different name | `unsafe_archive` |
| Local headers and names agree with the central directory | `invalid_document` |
| Compressed data is exactly one complete stream, matching the declared size and CRC | `invalid_document` |
| Uncompressed, ratio, XML size and XML depth limits | `archive_limit_exceeded` |
| `[Content_Types].xml`, `_rels/.rels` and `word/document.xml` are present | `invalid_document` |
| These three parts are well-formed XML without any DTD or entities | `invalid_document` |
| `word/document.xml` has an `Override` with the WordprocessingML main type | `invalid_document` |
| Exactly one internal main-document relationship, pointing to `word/document.xml` | `invalid_document` |
| Root is `document` with exactly one `body`, in the matching namespace | `invalid_document` |

**Supported variants:** Transitional and Strict OOXML. The relationship type and
the document namespace must belong to the same variant.

**This is not OOXML schema validation.** Only the items above are checked. Other
XML parts are not parsed, so their well-formedness is unknown; any later stage
that reads them must use defusedxml too. External relationships, such as
hyperlinks and linked images, are neither inspected nor retrieved.

**It is not a malware scan.** Embedded objects, ActiveX controls, remote template
references and field codes are not detected or removed. Macro rules cover the
standard VBA part names and content types only.

Compatibility trade-offs: documents whose main part has another name, or gets its
content type only from a `Default` element, are rejected, although the packaging
standard allows both. So are archives with comments, ZIP64 structures or prefixed
data. A template created by Word (shipped with python-docx) is accepted; no
wider corpus of real documents has been tested, including files saved by
LibreOffice or Google Docs.

#### DOCX limits and their reasons

| Limit | Default | Reason |
| ----- | ------- | ------ |
| Entries | 1000 | Ordinary documents have tens of parts; many images need more |
| Total uncompressed size | 100 MiB | Five times the upload limit, room for poorly compressed media |
| Compression ratio | 100 | Applied only to entries over 1 MiB after decompression |
| XML part size (`.xml`, `.rels`) | 20 MiB | Very large for text; about 4–5 s to parse on the development machine |
| XML nesting depth (fixed) | 256 | Far beyond nested tables in ordinary documents |

The ratio is not applied to small entries, because short repetitive XML
compresses very well and cannot exhaust anything. Highly repetitive large parts
can exceed it: a generated table of 100 000 identical empty cells (1.8 MiB) had
a ratio of about 400 and was rejected. Raise the setting if real documents are
refused.

The ratio is a heuristic, not a guarantee: a valid deflate stream can be padded
with empty blocks to lower its ratio. The uncompressed size and XML part limits
are the real bounds.

Decompression is incremental and limits apply to the bytes actually produced,
not to declared sizes. This bounds the work per file, but not the total across
queued requests, and it does not protect against defects in zlib, expat or
`zipfile`.

### Resource protection

- PDF and DOCX validation run in worker threads and share one limit of 2 at a
  time per process. Other requests wait; their number is not limited.
- **A running parser cannot be stopped, and there is no time limit.** A cancelled
  request waits for its thread to finish.
- Walking the page tree stops at `2 × page limit + 100` nodes. Reading the
  cross-reference table and arrays happens first: a 10 MiB file declaring
  100 000 pages took about 4 s and 40 MiB before rejection.
- Parser limits against oversized PDF streams are pypdf's defaults. Overall
  memory use and CPU time are not bounded by the application.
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

## Document identity and metadata

```json
{
  "document_id": "c3c742a5-aa03-46a0-9c0f-8dd371fae6aa",
  "filename": "Звіт.pdf",
  "content_type": "application/pdf",
  "size_bytes": 547,
  "sha256": "6ff0c6728aa7723b9b4ec5ba09fd20dd950f915a81f75a7183411408ac6b9323",
  "created_at": "2026-12-15T00:09:00.519168Z"
}
```

| Field | Type | Meaning |
| ----- | ---- | ------- |
| `document_id` | UUID version 4 | Generated by the server for every accepted upload |
| `filename` | string | As submitted. Untrusted; never a filesystem path |
| `content_type` | string | The accepted PDF or DOCX MIME type |
| `size_bytes` | integer | Bytes counted while hashing, not `Content-Length` |
| `sha256` | 64 lowercase hex characters | Digest of the uploaded bytes, unchanged |
| `created_at` | UTC date and time (`Z`) | Server clock when the upload was accepted |

- **A `200` response means the document is stored.** The original bytes and
  `metadata.json` have been committed to local storage (see
  [Document storage](#document-storage)). There is still no endpoint to retrieve
  them, and the identifier is not registered in a database.
- **Duplicates are accepted.** Identical files get the same `sha256` and
  different `document_id` values. There is no deduplication.
- **Identity is independent** of the filename and the content.
- **The hash is not a signature.** It identifies bytes; it says nothing about who
  sent them or whether they are safe. Treat it as sensitive: it lets anyone who
  has a copy of a document recognise it.
- `created_at` depends on the server clock and is not guaranteed to increase
  between requests.
- The file is read in 64 KiB chunks. Identity and hash are produced only after
  validation succeeds; if either step fails, the response is `500`. If storing
fails, the response is `503` with code `storage_unavailable`.

## Document storage

Implemented in Phase 2.4. Local filesystem only; no S3, MinIO or database.

**Structure.** `app/storage/base.py` defines the `DocumentStorage` protocol
(`initialize`, `save`, `delete`, `recover_abandoned_staging`) and its errors.
`app/storage/local.py` implements it as `LocalDocumentStorage`. Neither imports
FastAPI. The router calls `save` after validation, identity and hashing have
succeeded, so invalid documents never reach storage. `delete` is an internal
operation; there is no deletion endpoint.

**Layout** under `ALNAIR_STORAGE_ROOT` (default `data/documents`, ignored by Git):

```text
data/documents/
  .staging/<32 hex>.staging/     unfinished writes
  <document uuid>/
    content.pdf | content.docx   the uploaded bytes, unmodified
    metadata.json                the API metadata, UTF-8 JSON
```

The directory is named by the server-generated `document_id`, the content file
by the validated format. The client filename appears only inside
`metadata.json` (Unicode is preserved) and never in a path. API responses never
contain storage paths.

**Configuration.**

- `ALNAIR_STORAGE_ROOT`: a relative path is resolved once, against the working
  directory of the server process, when storage starts. The default is
  relative and below `data/`, so a developer who starts the server from the
  project directory stores documents inside the project, away from any served
  directory and ignored by Git. An empty value or `.` is rejected. Production
  use should set an absolute path.
- `ALNAIR_STAGING_MAX_AGE_SECONDS` (default 86400, one day): see recovery.

Creating the application touches no files. At server start (the FastAPI
lifespan) the root and `.staging` are created and a write probe runs; if that
fails, the server refuses to start. Abandoned staging directories are then
recovered. Importing the module never deletes anything.

**Atomic publication.** `save` runs these steps in one worker thread:

1. Create a unique directory in `.staging` (same filesystem as the final
   location, which is required for an atomic rename).
2. Copy the upload in 64 KiB chunks (no full copy in memory), counting bytes and
   recomputing SHA-256. A mismatch with the already computed size or digest
   aborts the save (`StorageIntegrityError`).
3. Write `metadata.json`.
4. `fsync` both files, then the staging directory (POSIX), then close them.
5. Publish with `os.rename(staging, <uuid>)`.
6. `fsync` the root (POSIX) so that the new entry is durable.

The committed directory is therefore either absent or complete. The upload
stream is rewound for the copy and its position is restored afterwards.

**Collision protection.** The check and the move are one operation in the
kernel, not an existence check followed by `os.replace`. On Windows,
`os.rename` fails if the destination exists. On Linux, `rename(2)` of a
directory fails if the destination is a non-empty directory; it could replace an
*empty* directory, but a committed document is never empty because it is
published complete. A collision raises `DocumentAlreadyStoredError`, leaves the
existing document untouched and, because identifiers are random UUIDs, is
reported as `503`. Of several concurrent saves of the same identifier exactly
one succeeds (tested). Repeated uploads of the same content get different UUIDs
and are stored separately.

**Atomic visibility is not crash durability.** After a power loss or kernel
crash, a document that was acknowledged is expected to survive on Linux because
files and directories are synchronized, but this depends on the filesystem and
hardware honouring `fsync`. Windows has no directory `fsync` in Python, so the
rename itself may be lost after a crash while file contents were flushed; the
result is an absent document, not a partial one. A crash before the rename
leaves a staging directory, which recovery removes. A failure to synchronize the
root *after* publication is logged and does not turn the success into an error.

**Failure handling.** Any `OSError` (disk full, permissions, I/O) becomes
`StorageError`, answered with HTTP `503`, code `storage_unavailable`, and a
fixed message with no path or exception text. The staging directory is removed;
if that fails too, it is left for recovery. A committed document is never
deleted by a rollback. Unexpected programming errors still produce `500`.

**Staging recovery.** At startup, a directory in `.staging` is removed only if
its name matches `<32 hex>.staging`, it is a plain directory (not a symlink or
junction), it is not an active write of this process, and neither it nor its
direct children were modified within `ALNAIR_STAGING_MAX_AGE_SECONDS`. Removal
never follows links. It is idempotent; failures are counted and logged without
paths or exception text. Committed documents are never examined. There is no
background scheduler.

**Supported process model.** One application process per storage root. Active
writes are known only in memory of the process that owns them. A second process
started on the same root is protected from deleting live writes only by the age
threshold, so run multiple workers or hosts against one root only after a
locking design exists. Requests are bounded by a separate storage limiter
(4 concurrent saves) so that slow disks cannot occupy the parser slots.

**Cancellation.** The storage work runs through `run_to_completion_in_thread`.
Cancelling a request that still waits for a slot never starts a save. Once the
worker thread has started, cancelling the request does not stop it: it commits
or rolls back completely and only then is the cancellation delivered. A client
that disconnects, or a request that times out, can therefore leave a committed
document for which it never received the response. The identifier is only in
that lost response and in the storage directory. Cancellation never leaves a
partial document.

**Symlinks, junctions and reparse points.** The root and `.staging` must be
plain directories; startup and every save check this without following links,
and cleanup deletes links themselves, never their targets. This cannot protect
against someone who can already write inside the storage root or replace its
parent directories: the storage root must be controlled by the application
account only.

## Text extraction

Implemented in Phase 3. `GET /documents/{document_id}/text` reads the stored
original (never modified), extracts its text and returns it. Nothing is cached
or persisted; every request parses again. Code: `app/extraction/` (one module
per format, a shared result model in `app/schemas/extraction.py`). Parsing runs
in a worker thread through `run_to_completion_in_thread` and the shared parser
limiter, like validation.

```json
{
  "document_id": "5b0e8c0e-6f5c-4a53-9a38-0f1d5c4f6a11",
  "content_type": "application/pdf",
  "status": "success",
  "failure_reason": null,
  "page_count": 2,
  "character_count": 62,
  "blocks": [
    {"kind": "paragraph", "text": "Угода про надання послуг", "page": 1,
     "level": null, "rows": null}
  ]
}
```

| `status` | Meaning |
| -------- | ------- |
| `success` | `blocks` hold the text |
| `empty` | The document has no text (no non-blank paragraph, or a PDF without text or images) |
| `ocr_required` | A PDF without extractable text whose pages contain images, probably a scan. OCR is **not** implemented |
| `failed` | `failure_reason` is `unreadable` or `limit_exceeded`; the HTTP status is still 200 because the document exists |

- **PDF:** one `paragraph` block per page that has text, with its `page`
  (from 1). Text comes from pypdf, so the quality depends on the document's
  fonts and encodings; reading order and line breaks are pypdf's. `page_count`
  is the total number of pages.
- **DOCX:** `word/document.xml` is read as a stream of XML events (defusedxml,
  DTDs forbidden), in body order. `heading` blocks come from `Heading N` and
  `Title` styles or an outline level, with `level`; other paragraphs are
  `paragraph`. A `table` block holds `rows` of cell texts (paragraphs in a cell
  are joined with a line break; nested tables are flattened into their cell) and
  `text` with cells separated by tabs. Tabs and line breaks are kept.
  Not extracted: headers, footers, footnotes, comments, text boxes, deleted
  text and field codes. `page` is always `null`: DOCX has no fixed pages.
- Unicode, including Ukrainian, is preserved as is. Control characters are
  removed and line endings normalized to `\n`.
- **Limits:** `ALNAIR_MAX_EXTRACTED_CHARACTERS` (default 1000000) bounds the
  text of one document; exceeding it gives `failed`/`limit_exceeded` instead of
  silently truncated text. The existing PDF page and DOCX size limits also apply.
  There is no CPU time limit (see limitations).
- **Never executed or fetched:** nothing in a document is run, and hyperlinks,
  external relationships and embedded objects are not followed.
- **Errors:** an unknown identifier gives `404` `document_not_found`; an
  identifier that is not a UUID version 4 gives FastAPI's `422`; a stored
  document that cannot be read gives `503` `storage_unavailable`.
- Verified with documents generated by the tests, not with a corpus of files
  produced by Word, LibreOffice or real scanners.

## Database

Implemented in Phase 4 (MVP). PostgreSQL through SQLAlchemy 2 (sync, psycopg 3)
and Alembic. **Optional:** without `ALNAIR_DATABASE_URL` the application behaves
as before (upload, storage, `/text`) and the three database endpoints answer
`503` `database_unavailable`.

```powershell
# Local PostgreSQL (127.0.0.1:5433, named volume alnair_pgdata). Put
# ALNAIR_DB_PASSWORD and ALNAIR_DATABASE_URL into .env first (see .env.example).
docker compose up -d
python -m alembic upgrade head           # reads ALNAIR_DATABASE_URL
python -m uvicorn app.main:app --env-file .env
```

The compose service builds `docker/postgres/Dockerfile`: PostgreSQL 17 (Alpine,
the same base as before, so the existing `alnair_pgdata` volume is reused) with
the pgvector extension v0.8.0. Use `docker compose up -d --build` after pulling
this change; the data volume is kept. CI uses `pgvector/pgvector:pg17` on Ubuntu
and builds the same pgvector tag with MSVC against the preinstalled PostgreSQL on
Windows.

Port 5433 avoids a clash with a PostgreSQL that already uses 5432; change it
with `ALNAIR_DB_PORT`. `docker compose down` keeps the data, `down -v` deletes it.
When a database is configured the server **refuses to start** if it cannot be
reached or the schema is not at the latest revision, and then registers stored
documents that have no row (see below).

**Schema** (`app/db/models.py`, migration `0001`):

| Table | Key | Content |
| ----- | --- | ------- |
| `documents` | `id` = the existing `document_id` | filename, content type, size, SHA-256, `created_at`, `registered_at` |
| `extractions` | `document_id` (FK, one per document) | status, failure reason, page count, character count, `blocks` (JSONB: the structured result), `extractor_version`, `chunked_with` |
| `chunks` | `id`; unique `(document_id, chunk_index)`; FK to `extractions` | text, `char_count`, `page_start/end`, `headings` (JSONB), `block_start/end` |

Deleting a document cascades to its extraction and chunks. Check constraints
enforce known statuses and content types, a SHA-256 shape, `failed` if and only
if a failure reason exists, `success` if and only if there are blocks, matching
`char_count`, non-empty text and consistent page and block ranges. Indexes:
SHA-256 and `(created_at, id)` on documents, and the unique chunk key.

**Files and database.** The original files stay in filesystem storage, which is
the source of truth. There is **no transaction across both systems**:

- Upload writes the file first, then inserts the row. If the insert fails the
  upload still succeeds (the file exists), a warning is logged, and the document
  is registered at the next start or when it is processed.
- Documents uploaded before the database existed are registered the same way
  (an idempotent `INSERT ... ON CONFLICT DO NOTHING` per `document_id`).
- A row whose file was deleted by hand is not detected; stored extraction and
  chunks stay usable, but nothing can re-read the original.
- The extraction and its chunks are written in one transaction under a row lock,
  so a failure leaves the previous chunks intact. Parsing happens outside any
  transaction.

**Reuse.** `POST /documents/{id}/process` parses only if no valid extraction
exists. A stored extraction is valid if its `extractor_version` equals the
current one (`EXTRACTOR_VERSION` in `app/services/processing.py`; bump it when
extraction output changes) and its status is not `failed`: failures may depend on
limits or on a damaged file, so they are stored but retried. `empty` and
`ocr_required` results are reused.

Database errors are never returned or logged with details: clients get `503`
`database_unavailable` and the log has only the exception type. The URL is held
as a secret value and is not shown by `repr` or `str` of the settings.

## Chunking

Implemented in Phase 5 (MVP), `app/chunking/`. `StructureChunker` implements the
`Chunker` protocol; its `signature` (`structure-v1:<size>:<overlap>`) is stored
with the chunks, so another strategy can be added and chunks made with different
settings are recognised and replaced.

Algorithm (deterministic: same blocks and settings give the same chunks):

1. Input is the stored extraction: PDF pages, DOCX paragraphs, headings, tables.
2. Blocks are packed in order into chunks of at most `ALNAIR_CHUNK_SIZE`
   characters (default 1000), without splitting a block that fits. Blocks are
   separated by a blank line.
3. A block that is too long is cut at the best boundary in the second half of
   the allowed length: paragraph break, line break, sentence end, whitespace, and
   only then inside a word. Lines of a PDF page count as breaks.
4. A chunk starts with up to `ALNAIR_CHUNK_OVERLAP` characters (default 150)
   taken from the end of the previous chunk, starting at a word boundary. The
   overlap is shortened when the next block needs the room.
5. A heading is kept with the text after it.
6. A table that fits stays whole (cells separated by tabs). A larger table is
   split by rows and every part repeats the header row; a row longer than a chunk
   is cut like text.
7. No empty chunks are produced, and every step consumes input, so it cannot loop.

Each chunk records `chunk_index`, its text, `page_start`/`page_end` (PDF),
`headings` (the DOCX heading path where its new text starts, outermost first) and
`block_start`/`block_end` (indexes into the extraction's `blocks`, overlap
included). Documents with status `empty`, `ocr_required` or `failed` get no
chunks. Processing the same document again with the same settings changes nothing;
with different settings the chunks are replaced and the extraction is reused.
Chunk length is in characters (code points), not tokens, and offsets inside a
block are not recorded.

Example (`GET /documents/{id}/chunks`):

```json
{"document_id": "…", "extraction_status": "success", "chunker": "structure-v1:300:50",
 "chunk_count": 2,
 "chunks": [{"chunk_index": 0, "text": "Річний звіт\n\nСторони домовилися…",
             "char_count": 245, "page_start": null, "page_end": null,
             "headings": ["Річний звіт"], "block_start": 0, "block_end": 1}]}
```

`POST /documents/{id}/process` returns `{"document_id", "extraction_status",
"failure_reason", "extraction_reused", "chunker", "chunk_count", "chunks_reused"}`.
`GET /documents?limit=&offset=` returns the `DocumentMetadata` list, oldest first.

## Embeddings and semantic search

Implemented in Phases 6 and 7 (MVP). Chunks are turned into vectors with a
local model and searched by meaning. There is **no LLM, RAG, reranking or hybrid
search**.

- **Model:** `intfloat/multilingual-e5-small` (384 dimensions, multilingual,
  including Ukrainian), through Sentence Transformers and PyTorch, pinned to an
  exact Hugging Face revision. The E5 prefixes `passage: ` (chunks) and
  `query: ` (queries) are added by the embedder; vectors are L2-normalized, so
  cosine similarity equals the dot product. Inference runs in eval and
  inference mode, in batches (`ALNAIR_EMBEDDING_BATCH_SIZE`). The model is
  loaded lazily on first use (several seconds; about 470 MB downloaded once
  into the Hugging Face cache) and then reused. Inference is serialized (one
  call at a time). Nothing is sent to a service: the text stays local.
- **Device:** `ALNAIR_EMBEDDING_DEVICE=auto` uses CUDA when PyTorch sees a GPU
  and falls back to the CPU otherwise (also if loading on the GPU fails).
- **Token limit:** the model accepts 512 tokens (a 1000-character chunk is
  about 250). Text is **never truncated silently**: a chunk over the limit makes
  `/embed` fail with `422 input_too_long` (lower `ALNAIR_CHUNK_SIZE` and
  process the document again), a query over the limit is rejected the same way.
- **Storage:** tables `document_embeddings` (model, revision, dimension,
  configuration signature, chunker signature, chunk count) and
  `chunk_embeddings` (`vector(384)` per chunk) from migration `0002`, which also
  runs `CREATE EXTENSION vector`. The PostgreSQL server needs pgvector (see
  Database). Search is **exact** (`<=>` cosine distance, no approximate index);
  that is fine for a local single-user corpus and will not scale to millions of
  chunks.
- **Stale vectors are never used.** A search only considers documents whose
  stored configuration signature (model, revision, dimension, normalization,
  prefixes) equals the running one **and** whose chunker signature equals the
  one of the current chunks. Processing a document again removes its vectors.
  Changing the model, revision or chunking therefore hides old vectors until
  the document is embedded again.
- **Idempotent:** `POST /documents/{id}/embed` does nothing (`"reused": true`)
  if current vectors exist. Inference runs outside any database transaction; the
  vectors are stored in one transaction, and `409 concurrent_change` is returned
  if the chunks were replaced meanwhile. Failures: `409 document_not_processed`,
  `404 document_not_found`, `503 embedding_unavailable` (model or inference;
  no details are returned) and `503 database_unavailable`.
- **Search:** `POST /search` with `{"query", "top_k" (1-50, default 5),
  "document_id" (optional)}`. A blank query or one over 2000 characters is a
  `422`. The answer lists hits ordered by cosine similarity (`score`, -1 to 1)
  with the original chunk text, `filename`, `page_start`/`page_end` (PDF),
  `headings` and `block_start`/`block_end`. Documents without current
  embeddings are skipped (`indexed_documents` shows how many were searched); a
  filter on an unembedded document is `409 document_not_indexed`.

The embedding stack is optional and not installed by `requirements-dev.txt`
(routine tests use a deterministic fake embedder; CI downloads no model):

```powershell
python -m pip install torch==2.6.0 --index-url https://download.pytorch.org/whl/cu124
python -m pip install -r requirements-embeddings.txt -c constraints.txt -c constraints-embeddings.txt
```

`cu124` matches an NVIDIA driver with CUDA 12.4+ support (verified: RTX 4060
Laptop, driver 555.97); use `/whl/cpu` without a GPU. `constraints-embeddings.txt`
was resolved on Windows only; on Linux pip adds further packages (`nvidia-*`,
`triton`) that are not pinned. Without the stack the application still runs;
embedding and search answer `503 embedding_unavailable`.

Real-model smoke tests (Ukrainian and English queries, normalization, token
limit, end to end) are separate and skipped by default:

```powershell
$env:ALNAIR_RUN_MODEL_TESTS = "1"; python -m pytest tests/test_real_model.py -v
```

Retrieval quality was only checked on a few small examples; there is no
evaluation dataset or recall measurement yet.

## Planned capabilities

None of the following is implemented yet:

- Document retrieval (storage itself is implemented)
- OCR for scanned PDFs, and text from headers, footnotes and text boxes
- Persisting and managing document metadata
- Approximate vector indexes, a held-out retrieval measurement (the development baseline exists, see [Retrieval evaluation](#retrieval-evaluation-phase-81)) and deletion of vectors with documents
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
- `zipfile` (standard library) and defusedxml 0.7.1 for DOCX validation
- AnyIO for running the validators in worker threads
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
| `ALNAIR_MAX_DOCX_ENTRIES`          | `1000`     | Most entries in a DOCX archive   |
| `ALNAIR_MAX_DOCX_UNCOMPRESSED_BYTES` | `104857600` | Total size after decompression |
| `ALNAIR_MAX_DOCX_COMPRESSION_RATIO`  | `100`       | Ratio for entries over 1 MiB   |
| `ALNAIR_MAX_DOCX_XML_PART_BYTES`     | `20971520`  | Largest XML part               |
| `ALNAIR_MAX_EXTRACTED_CHARACTERS`    | `1000000`   | Most characters extracted from one document |
| `ALNAIR_CHUNK_SIZE`                  | `1000`      | Largest chunk, in characters |
| `ALNAIR_CHUNK_OVERLAP`               | `150`       | Overlap between chunks; below the size |
| `ALNAIR_DATABASE_URL`                | not set     | `postgresql+psycopg://…`; enables the database features |
| `ALNAIR_EMBEDDING_MODEL`             | `intfloat/multilingual-e5-small` | Sentence Transformers model (384 dimensions, E5 prefixes are built in) |
| `ALNAIR_EMBEDDING_MODEL_REVISION`    | pinned commit | Exact model revision; vectors of another one are not mixed |
| `ALNAIR_EMBEDDING_DEVICE`            | `auto`      | `auto`, `cpu` or `cuda` |
| `ALNAIR_EMBEDDING_BATCH_SIZE`        | `32`        | Chunks per model call (1-1024) |
| `ALNAIR_STORAGE_ROOT`                | `data/documents` | Document storage directory |
| `ALNAIR_STAGING_MAX_AGE_SECONDS`     | `86400`     | Age after which unfinished writes are removed |

The limits must be positive integers, and the storage root a non-empty path
other than `.`; otherwise the application fails to start.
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

Most tests run in-process and need no server, API key or network access. The
PostgreSQL tests need a server where the user may create databases:

```powershell
docker compose up -d --build
$env:ALNAIR_TEST_DATABASE_URL = "postgresql+psycopg://alnair:<password>@127.0.0.1:5433/postgres"
python -m pytest
```

Each test session creates its own database, migrates it with Alembic and drops
it afterwards; it never touches the application database. Without the variable
the PostgreSQL and pgvector tests are **skipped locally** (listed by `-ra`)
and **fail in CI**, so they cannot be skipped there. There is no SQLite fallback:
the schema uses PostgreSQL features (JSONB, check constraints, row locks).

## Retrieval evaluation (Phase 8.1)

[`eval/`](eval/README.md) holds a reproducible protocol for measuring retrieval
quality: a frozen synthetic dataset (24 Ukrainian and English PDF and DOCX
documents, 75 chunks, 60 development and 60 held-out queries with manually
reviewable evidence annotations), Recall@1/5/10, Hit Rate@1/5/10, MRR@10, nDCG@10,
latency p50/p95, and a runner for the Phase 7 search. It is a development tool,
not part of the API. The Phase 7 baseline was measured on the development split (Recall@1 0.667,
Recall@10 0.922, MRR@10 0.770, nDCG@10 0.804; see
[the report](eval/reports/baseline-v1-dev-semantic-phase7.md)); the held-out split has
not been run. The offline tests (`tests/test_eval_*.py`) run with the
normal test suite. Limitations, notably the small corpus, are listed in
[eval/README.md](eval/README.md#limitations). The protocol for the planned keyword and
hybrid comparison (Phase 8.2, not implemented) is registered in
[eval/plans/phase-8.2-comparison-plan.md](eval/plans/phase-8.2-comparison-plan.md).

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
pushes and pull requests targeting `main` and `develop`. With Python 3.12, on
both Ubuntu and Windows, it installs `requirements-dev.txt` with
`constraints.txt`, then runs `pip check`, the Ruff lint and format checks, and
the test suite. Each job first starts a PostgreSQL server with pgvector (a Docker
container on Ubuntu, the preinstalled server plus a pgvector build on Windows) with a throwaway
test password. A failure on one system does not cancel the other. It uses no
secrets and deploys nothing.

## Current limitations

- **Nothing scans for malware.** PDF and DOCX validation is structural only,
  and runs without process isolation or time limits.
- **Rejected requests are still parsed in full.** Extra parts are refused only
  after parsing, within the request-body limit.
- **Size limits apply per request only.** Concurrent uploads can together use a
  large amount of disk and memory, and slow clients can hold connections open.
  There are no request timeouts or concurrency limits in the application.
- **Filenames are untrusted metadata.** They are validated but remain
  client-supplied and must not be used as filesystem paths.
- **Storage is local and not suitable for public multi-user deployment.**
  There is no authentication, quota, encryption at rest, malware scanning,
  retention policy, retrieval or public deletion, and no coordination between
  several processes. A full disk or a missing storage root yields `503`.
  Uploaded files are written to disk in full before the response is sent.
- **The database is a local development setup:** one user, no authentication,
  no deletion endpoint, no backup or retention, sync access with a small pool.
  The file and the database can disagree after a crash or manual deletion (see
  Database). Chunks are character-based; embeddings and semantic search are described under
  Embeddings and semantic search.
- **Text extraction is best effort.** No OCR; no CPU time limit or process
  isolation for parsing (a crafted document can keep a worker busy); results
  are not stored; mixed PDFs whose scanned pages have no text are reported as
  `success` with those pages missing. The endpoint has no access control.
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
6. Embedding generation (MVP implemented)
7. Vector search (MVP: exact cosine search implemented)
8. Hybrid retrieval and reranking (8.1: evaluation protocol, dataset and development baseline implemented)
9. RAG pipeline and source citations
10. Advanced document intelligence
11. Evaluation, benchmarking and research
12. Deployment and production hardening

See [docs/ROADMAP.md](docs/ROADMAP.md) for deliverables and acceptance criteria.
