"""The frozen v1 dataset: balance, annotations, resolution, reproducibility."""

import json
import zipfile
from collections import Counter
from functools import cache
from io import BytesIO
from pathlib import Path

import pytest

from app.chunking.structure import StructureChunker
from app.services.processing import EXTRACTOR_VERSION
from eval import dataset as dataset_module
from eval.builders import build_document, deterministic_zip
from eval.dataset import (
    Corpus,
    DatasetError,
    Evidence,
    Query,
    canonical_json,
    compute_manifest,
    dataset_dir,
    load_corpus,
    load_queries,
    read_manifest,
    verify_manifest,
)
from eval.pipeline import (
    IndexedDocument,
    index_corpus,
    normalize,
    resolve_queries,
    resolve_query,
)
from eval.setup import current_pipeline, frozen_pipeline

DIRECTORY = dataset_dir("v1")


@cache
def corpus() -> Corpus:
    return load_corpus(DIRECTORY)


@cache
def indexed() -> dict[str, IndexedDocument]:
    chunker, limits = frozen_pipeline(read_manifest(DIRECTORY)["pipeline"])
    return index_corpus(corpus(), chunker, limits)


def queries(split: str) -> list[Query]:
    return load_queries(DIRECTORY, split, corpus())


# -- balance ------------------------------------------------------------------


def test_corpus_is_24_documents_balanced_by_language_and_format() -> None:
    documents = corpus().documents
    assert len(documents) == 24
    counts = Counter((d.language, d.format) for d in documents)
    assert counts == {
        ("uk", "pdf"): 6,
        ("uk", "docx"): 6,
        ("en", "pdf"): 6,
        ("en", "docx"): 6,
    }


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_each_split_has_60_balanced_queries(split: str) -> None:
    items = queries(split)
    assert len(items) == 60
    assert Counter(q.type for q in items) == {
        "exact": 15,
        "paraphrase": 21,
        "cross_lang": 15,
        "negative": 9,
    }
    by_language = Counter(q.language for q in items)
    assert abs(by_language["uk"] - by_language["en"]) <= 4
    for kind in ("exact", "paraphrase", "cross_lang"):
        languages = Counter(q.language for q in items if q.type == kind)
        assert abs(languages["uk"] - languages["en"]) <= 2


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_every_split_targets_most_documents_and_all_four_kinds(split: str) -> None:
    documents = corpus().by_key()
    targeted = {e.doc for q in queries(split) for e in q.evidence}
    assert len(targeted) >= 22
    kinds = {(documents[d].language, documents[d].format) for d in targeted}
    assert len(kinds) == 4


def test_dev_and_heldout_are_disjoint() -> None:
    dev, heldout = queries("dev"), queries("heldout")
    assert not {q.id for q in dev} & {q.id for q in heldout}
    assert not {q.text for q in dev} & {q.text for q in heldout}
    used = {(e.doc, e.text) for q in dev for e in q.evidence}
    assert not used & {(e.doc, e.text) for q in heldout for e in q.evidence}


def test_every_document_is_hit_by_at_least_one_query() -> None:
    targeted = {
        e.doc for s in ("dev", "heldout") for q in queries(s) for e in q.evidence
    }
    assert targeted == set(corpus().by_key())


# -- annotations and resolution ---------------------------------------------------


@pytest.mark.parametrize("split", ["dev", "heldout"])
def test_all_annotations_resolve_to_chunks(split: str) -> None:
    resolved = resolve_queries(queries(split), indexed())
    positive = [r for r in resolved if r.items]
    assert len(positive) == 51
    for entry in positive:
        assert all(item.chunks for item in entry.items)
        assert any(item.grade == 2 for item in entry.items)


def test_graded_relevance_is_used() -> None:
    graded = [q for q in queries("dev") if {e.grade for e in q.evidence} == {1, 2}]
    assert len(graded) >= 3


def test_cross_language_queries_target_the_other_language() -> None:
    documents = corpus().by_key()
    for split in ("dev", "heldout"):
        for query in queries(split):
            languages = {documents[e.doc].language for e in query.evidence}
            if query.type == "cross_lang":
                assert query.language not in languages
            elif query.type in {"exact", "paraphrase"}:
                assert languages == {query.language}


def resolve(*evidence: Evidence):  # noqa: ANN201
    query = Query("dev-x", "dev", "en", "exact", "q", tuple(evidence))
    return resolve_query(query, indexed())


def test_resolver_finds_the_chunks_that_contain_the_evidence() -> None:
    text = "The monthly support fee is 6,800 pounds"
    resolved = resolve(Evidence("en-docx-it-support-agreement", text, 2))
    [item] = resolved.items
    document = indexed()["en-docx-it-support-agreement"]
    expected = {c.key for c in document.chunks if normalize(text) in c.normalized}
    assert item.chunks == expected and expected


def test_resolver_ignores_whitespace_differences() -> None:
    text = "Критичний   30 хвилин\t4 години"
    [item] = resolve(Evidence("uk-docx-it-support-agreement", text, 2)).items
    assert item.chunks


def test_resolver_rejects_missing_evidence() -> None:
    with pytest.raises(DatasetError, match="occurs 0 times"):
        resolve(Evidence("en-pdf-router-spec", "A sentence that is not there.", 2))


def test_resolver_rejects_ambiguous_evidence() -> None:
    with pytest.raises(DatasetError, match="occurs 2 times"):
        resolve(Evidence("en-pdf-router-spec", "The T-200", 2))


def test_resolver_rejects_unknown_documents() -> None:
    with pytest.raises(DatasetError, match="unknown document"):
        resolve(Evidence("no-such-document", "whatever text here", 2))


def test_resolver_rejects_evidence_longer_than_any_chunk() -> None:
    document = indexed()["uk-pdf-logistics-agreement"]
    spanning = document.text[:1500]  # a chunk holds at most 1000 characters
    with pytest.raises(DatasetError, match="no chunk contains"):
        resolve(Evidence("uk-pdf-logistics-agreement", spanning, 2))


def test_resolver_rejects_two_items_in_one_chunk() -> None:
    with pytest.raises(DatasetError, match="share the chunk"):
        resolve(
            Evidence("en-docx-it-support-agreement", "The monthly support fee is", 2),
            Evidence("en-docx-it-support-agreement", "excluding VAT", 1),
        )


def test_invalid_annotations_are_rejected(tmp_path: Path) -> None:
    documents = corpus().by_key()
    good = Evidence("en-pdf-router-spec", "Typical power consumption is 6 watts", 2)
    cases = [
        Query("dev-1", "dev", "en", "negative", "q", (good,)),  # negative with evidence
        Query("dev-1", "dev", "en", "exact", "q", ()),  # no evidence, not negative
        Query("dev-1", "dev", "uk", "exact", "q", (good,)),  # language mismatch
        Query("dev-1", "dev", "en", "cross_lang", "q", (good,)),  # same language
        Query("x-1", "dev", "en", "exact", "q", (good,)),  # id without split
        Query("dev-1", "dev", "en", "exact", "q", (Evidence(good.doc, good.text, 3),)),
        Query("dev-1", "dev", "en", "exact", "q", (Evidence(good.doc, good.text, 1),)),
        Query("dev-1", "dev", "en", "exact", "q", (Evidence(good.doc, "short", 2),)),
    ]
    for query in cases:
        with pytest.raises(DatasetError):
            dataset_module._validate_query(query, documents, "test")


# -- extraction of Ukrainian and English PDF and DOCX ---------------------------------


def test_cyrillic_and_latin_text_survives_generation_and_extraction() -> None:
    """Every document is extracted back to exactly the text it was built from."""
    for key, entry in indexed().items():
        spec = entry.document.spec
        parts = [spec["title"]]
        for section in spec["sections"]:
            parts.append(section["heading"])
            parts.extend(section["paragraphs"])
            parts.extend(cell for row in section.get("table") or [] for cell in row)
            parts.extend(section.get("after") or [])
        assert entry.text == normalize(" ".join(parts)), key


def test_cyrillic_pdf_and_docx_are_real_files() -> None:
    uk_pdf = corpus().by_key()["uk-pdf-logistics-agreement"].render()
    uk_docx = corpus().by_key()["uk-docx-it-support-agreement"].render()
    assert uk_pdf.startswith(b"%PDF-")
    with zipfile.ZipFile(BytesIO(uk_docx)) as archive:
        assert "Критичний" in archive.read("word/document.xml").decode("utf-8")


# -- reproducibility -------------------------------------------------------------------


def test_generation_is_byte_for_byte_reproducible() -> None:
    for document in corpus().documents:
        assert document.render() == build_document(document.spec) == document.render()


def test_documents_carry_no_dates_or_producers() -> None:
    for document in corpus().documents:
        content = document.render()
        if document.format == "pdf":
            for marker in (b"/CreationDate", b"/ModDate", b"/Producer", b"/Info"):
                assert marker not in content
        else:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                assert {i.date_time for i in archive.infolist()} == {
                    (1980, 1, 1, 0, 0, 0)
                }
                assert {i.compress_type for i in archive.infolist()} == {
                    zipfile.ZIP_STORED
                }


def test_zip_does_not_depend_on_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    parts = {"a.xml": b"<a/>", "b.xml": b"<b/>"}
    first = deterministic_zip(parts)
    monkeypatch.setattr("time.time", lambda: 4_000_000_000.0)
    monkeypatch.setattr("time.localtime", lambda *a: (2099, 1, 1, 1, 1, 1, 0, 0, 0))
    assert deterministic_zip(parts) == first


def test_manifest_matches_the_files_and_the_generated_documents() -> None:
    manifest = verify_manifest(DIRECTORY, ("dev", "heldout"))
    assert manifest["counts"] == {
        "documents": 24,
        "queries_dev": 60,
        "queries_heldout": 60,
    }
    assert compute_manifest(DIRECTORY, manifest["pipeline"]) == manifest
    assert (DIRECTORY / "manifest.json").read_text(encoding="utf-8") == canonical_json(
        manifest
    )


def test_frozen_pipeline_equals_the_current_defaults() -> None:
    """If this fails, extraction or chunking changed: freeze a new version."""
    assert read_manifest(DIRECTORY)["pipeline"] == current_pipeline()
    chunker, _ = frozen_pipeline(current_pipeline())
    assert chunker.signature == StructureChunker(1000, 150).signature
    assert (
        read_manifest(DIRECTORY)["pipeline"]["extractor_version"] == EXTRACTOR_VERSION
    )


def test_a_changed_pipeline_is_refused() -> None:
    frozen = dict(read_manifest(DIRECTORY)["pipeline"])
    with pytest.raises(DatasetError, match="chunker"):
        frozen_pipeline(frozen | {"chunk_overlap": 100})
    with pytest.raises(DatasetError, match="extractor"):
        frozen_pipeline(frozen | {"extractor_version": EXTRACTOR_VERSION + 1})


def test_a_modified_dataset_file_is_refused(tmp_path: Path) -> None:
    copy = tmp_path / "v1"
    for path in DIRECTORY.rglob("*"):
        if path.is_file():
            target = copy / path.relative_to(DIRECTORY)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
    verify_manifest(copy, ("dev", "heldout"))
    queries_file = copy / "queries" / "dev.jsonl"
    queries_file.write_text(queries_file.read_text(encoding="utf-8") + "\n ", "utf-8")
    with pytest.raises(DatasetError, match="differs"):
        verify_manifest(copy, ("dev",))
    verify_manifest(copy, ("heldout",))  # the other split is untouched
    corpus_file = next((copy / "corpus").glob("*.json"))
    data = json.loads(corpus_file.read_text(encoding="utf-8"))
    data["documents"][0]["title"] += "!"
    corpus_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DatasetError, match="differs"):
        verify_manifest(copy, ("heldout",))


def test_a_development_check_never_reads_the_heldout_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []
    original = dataset_module.sha256_file

    def recording(path: Path) -> str:
        opened.append(path.name)
        return original(path)

    monkeypatch.setattr(dataset_module, "sha256_file", recording)
    verify_manifest(DIRECTORY, ("dev",))
    assert "dev.jsonl" in opened and "heldout.jsonl" not in opened
    with pytest.raises(DatasetError):
        load_queries(DIRECTORY, "other", corpus())
