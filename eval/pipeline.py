"""Offline extraction, chunking and annotation resolution.

The corpus is run through the same extractors and chunker as the application
(no database, no model), which gives every chunk a stable key ``(document key,
chunk index)``. Annotations name evidence by text, not by chunk index, so they
survive a change of chunker; they are resolved to chunks here.

Evidence and chunks are compared with all whitespace collapsed, because PDF text
extraction and table cells differ from the source only in whitespace.
"""

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.chunking.base import Chunker
from app.extraction.base import ExtractionLimits, ParsedDocument
from app.extraction.docx import extract_docx
from app.extraction.pdf import extract_pdf
from app.schemas.extraction import ExtractionStatus
from eval.dataset import Corpus, CorpusDocument, DatasetError, Query

ChunkKey = tuple[str, int]


def normalize(text: str) -> str:
    """Collapse every run of whitespace (tabs and line breaks too) to one space."""
    return " ".join(text.split())


@dataclass(frozen=True)
class CorpusChunk:
    key: ChunkKey
    text: str
    normalized: str


@dataclass(frozen=True)
class IndexedDocument:
    document: CorpusDocument
    text: str  # whole extracted text, normalized
    chunks: tuple[CorpusChunk, ...]


@dataclass(frozen=True)
class ResolvedItem:
    """One piece of evidence and every chunk that contains it entirely."""

    doc: str
    evidence: str
    grade: int
    chunks: frozenset[ChunkKey]


@dataclass(frozen=True)
class ResolvedQuery:
    query: Query
    items: tuple[ResolvedItem, ...]


def extract_document(
    document: CorpusDocument, content: bytes, limits: ExtractionLimits
) -> ParsedDocument:
    extract = extract_pdf if document.format == "pdf" else extract_docx
    parsed = extract(io.BytesIO(content), limits)
    if parsed.status is not ExtractionStatus.SUCCESS:
        raise DatasetError(f"{document.key} was not extracted ({parsed.status.value}).")
    return parsed


def index_corpus(
    corpus: Corpus, chunker: Chunker, limits: ExtractionLimits
) -> dict[str, IndexedDocument]:
    """Extract and chunk every document, exactly as the application does."""
    indexed: dict[str, IndexedDocument] = {}
    for document in corpus.documents:
        parsed = extract_document(document, document.render(), limits)
        drafts = chunker.chunk(parsed.blocks)
        chunks = tuple(
            CorpusChunk((document.key, index), draft.text, normalize(draft.text))
            for index, draft in enumerate(drafts)
        )
        text = normalize(" ".join(block.text for block in parsed.blocks))
        indexed[document.key] = IndexedDocument(document, text, chunks)
    return indexed


def resolve_query(query: Query, corpus: Mapping[str, IndexedDocument]) -> ResolvedQuery:
    """Map each evidence span of ``query`` to the chunks that contain it.

    Fails if a span is missing, ambiguous within its document, cut by a chunk
    boundary (no chunk contains it) or shared with another span of the same
    query (one chunk would then be credited twice).
    """
    items: list[ResolvedItem] = []
    claimed: dict[ChunkKey, int] = {}
    for position, evidence in enumerate(query.evidence):
        indexed = corpus.get(evidence.doc)
        if indexed is None:
            raise DatasetError(f"{query.id}: unknown document {evidence.doc}")
        needle = normalize(evidence.text)
        found = indexed.text.count(needle)
        if found != 1:
            raise DatasetError(
                f"{query.id}: evidence occurs {found} times in {evidence.doc}: "
                f"{evidence.text!r}"
            )
        covering = frozenset(c.key for c in indexed.chunks if needle in c.normalized)
        if not covering:
            raise DatasetError(
                f"{query.id}: no chunk contains the whole evidence: {evidence.text!r}"
            )
        for key in covering:
            if key in claimed:
                raise DatasetError(
                    f"{query.id}: evidence items {claimed[key]} and {position} "
                    f"share the chunk {key}; merge them or pick other spans"
                )
            claimed[key] = position
        items.append(
            ResolvedItem(evidence.doc, evidence.text, evidence.grade, covering)
        )
    return ResolvedQuery(query, tuple(items))


def resolve_queries(
    queries: Sequence[Query], corpus: Mapping[str, IndexedDocument]
) -> list[ResolvedQuery]:
    return [resolve_query(query, corpus) for query in queries]


def chunk_lookup(corpus: Mapping[str, IndexedDocument]) -> dict[ChunkKey, CorpusChunk]:
    return {chunk.key: chunk for doc in corpus.values() for chunk in doc.chunks}
