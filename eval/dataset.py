"""Loading, validating and freezing an evaluation dataset.

A dataset version is a directory under ``eval/datasets``:

    corpus/*.json         document specifications (text and structure)
    queries/dev.jsonl     development queries, with their annotations
    queries/heldout.jsonl held-out queries, with their annotations
    manifest.json         SHA-256 of every file and generated document, and the
                          frozen pipeline configuration

A published version is never edited: any change is a new version. The manifest
is what freezes it, and ``verify_manifest`` refuses a dataset that differs.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.builders import build_document

DATASETS_ROOT = Path(__file__).parent / "datasets"
MANIFEST_NAME = "manifest.json"
SPLITS = ("dev", "heldout")
QUERY_TYPES = ("exact", "paraphrase", "cross_lang", "negative")
LANGUAGES = ("uk", "en")
FORMATS = ("pdf", "docx")
GRADES = (1, 2)
CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
}
MIN_EVIDENCE_CHARACTERS = 12


class DatasetError(Exception):
    """The dataset is malformed, inconsistent or differs from its manifest."""


@dataclass(frozen=True)
class CorpusDocument:
    key: str
    language: str
    format: str
    title: str
    spec: dict[str, Any]

    @property
    def filename(self) -> str:
        return f"{self.key}.{self.format}"

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.format]

    def render(self) -> bytes:
        return build_document(self.spec)


@dataclass(frozen=True)
class Evidence:
    """A span of a document that answers a query, with its relevance grade."""

    doc: str
    text: str
    grade: int


@dataclass(frozen=True)
class Query:
    id: str
    split: str
    language: str
    type: str
    text: str
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class Corpus:
    documents: tuple[CorpusDocument, ...]

    def by_key(self) -> dict[str, CorpusDocument]:
        return {document.key: document for document in self.documents}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def dataset_dir(version: str, root: Path = DATASETS_ROOT) -> Path:
    return root / version


def load_corpus(directory: Path) -> Corpus:
    """Read ``corpus/*.json`` in file-name order and validate every document."""
    documents: list[CorpusDocument] = []
    for path in sorted((directory / "corpus").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for spec in data["documents"]:
            documents.append(
                CorpusDocument(
                    key=spec["key"],
                    language=spec["language"],
                    format=spec["format"],
                    title=spec["title"],
                    spec=spec,
                )
            )
    keys = [document.key for document in documents]
    if len(set(keys)) != len(keys):
        raise DatasetError("Duplicate document keys in the corpus.")
    for document in documents:
        if document.language not in LANGUAGES or document.format not in FORMATS:
            raise DatasetError(f"Bad language or format: {document.key}")
        if not document.key.startswith(f"{document.language}-{document.format}-"):
            raise DatasetError(
                f"Key does not match language and format: {document.key}"
            )
    return Corpus(tuple(documents))


def load_queries(directory: Path, split: str, corpus: Corpus) -> list[Query]:
    """Read and validate one split. The other split's file is not opened."""
    if split not in SPLITS:
        raise DatasetError(f"Unknown split: {split}")
    documents = corpus.by_key()
    path = directory / "queries" / f"{split}.jsonl"
    queries: list[Query] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        where = f"{path.name}:{number}"
        evidence = tuple(
            Evidence(item["doc"], item["evidence"], item["grade"])
            for item in record["relevant"]
        )
        query = Query(
            id=record["id"],
            split=split,
            language=record["lang"],
            type=record["type"],
            text=record["query"],
            evidence=evidence,
        )
        _validate_query(query, documents, where)
        queries.append(query)
    ids = [query.id for query in queries]
    if len(set(ids)) != len(ids):
        raise DatasetError(f"Duplicate query ids in {split}.")
    return queries


def _validate_query(
    query: Query, documents: dict[str, CorpusDocument], where: str
) -> None:
    if not query.id.startswith(f"{query.split}-"):
        raise DatasetError(f"{where}: id must start with the split name")
    if query.language not in LANGUAGES or query.type not in QUERY_TYPES:
        raise DatasetError(f"{where}: bad language or type")
    if not query.text.strip():
        raise DatasetError(f"{where}: empty query")
    if (query.type == "negative") != (not query.evidence):
        raise DatasetError(f"{where}: exactly the negative queries have no evidence")
    for item in query.evidence:
        document = documents.get(item.doc)
        if document is None:
            raise DatasetError(f"{where}: unknown document {item.doc}")
        if item.grade not in GRADES:
            raise DatasetError(f"{where}: grade must be one of {GRADES}")
        if len(item.text) < MIN_EVIDENCE_CHARACTERS:
            raise DatasetError(f"{where}: evidence is too short to be specific")
        same_language = document.language == query.language
        if query.type == "cross_lang" and same_language:
            raise DatasetError(
                f"{where}: a cross-language query needs another language"
            )
        if query.type in {"exact", "paraphrase"} and not same_language:
            raise DatasetError(f"{where}: this query type needs the same language")
    if query.evidence and max(item.grade for item in query.evidence) != 2:
        raise DatasetError(f"{where}: at least one evidence item must have grade 2")


# -- manifest -----------------------------------------------------------------


def canonical_json(data: Any) -> str:  # noqa: ANN401
    return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def compute_manifest(directory: Path, pipeline: dict[str, Any]) -> dict[str, Any]:
    """Describe the dataset as it is now. ``pipeline`` is the frozen configuration."""
    corpus = load_corpus(directory)
    files: dict[str, str] = {}
    for path in sorted((directory / "corpus").glob("*.json")):
        files[f"corpus/{path.name}"] = sha256_file(path)
    for split in SPLITS:
        files[f"queries/{split}.jsonl"] = sha256_file(
            directory / "queries" / f"{split}.jsonl"
        )
    documents = {}
    for document in corpus.documents:
        content = document.render()
        documents[document.key] = {
            "filename": document.filename,
            "sha256": sha256_bytes(content),
            "size_bytes": len(content),
        }
    counts = {"documents": len(documents)}
    for split in SPLITS:
        queries = load_queries(directory, split, corpus)
        counts[f"queries_{split}"] = len(queries)
    identity = {
        "files": files,
        "documents": {k: v["sha256"] for k, v in documents.items()},
    }
    return {
        "dataset_version": directory.name,
        "dataset_sha256": sha256_bytes(canonical_json(identity).encode()),
        "files": files,
        "documents": documents,
        "counts": counts,
        "pipeline": pipeline,
    }


def read_manifest(directory: Path) -> dict[str, Any]:
    path = directory / MANIFEST_NAME
    if not path.exists():
        raise DatasetError("The dataset has no manifest; it is not frozen.")
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return manifest


def verify_manifest(
    directory: Path, splits: tuple[str, ...], manifest: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Check the corpus, the generated documents and the files of ``splits``.

    Only the query files of the requested splits are read, so a development run
    never touches the held-out queries. Returns the manifest.
    """
    manifest = manifest or read_manifest(directory)
    wanted = {name for name in manifest["files"] if name.startswith("corpus/")}
    wanted |= {f"queries/{split}.jsonl" for split in splits}
    for name in sorted(wanted):
        if sha256_file(directory / name) != manifest["files"][name]:
            raise DatasetError(f"{name} differs from the frozen manifest.")
    corpus = load_corpus(directory)
    if {d.key for d in corpus.documents} != set(manifest["documents"]):
        raise DatasetError("The corpus documents differ from the manifest.")
    for document in corpus.documents:
        recorded = manifest["documents"][document.key]
        if sha256_bytes(document.render()) != recorded["sha256"]:
            raise DatasetError(f"{document.key} is not reproduced byte for byte.")
    return manifest
