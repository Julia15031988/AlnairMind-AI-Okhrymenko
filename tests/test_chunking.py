"""Unit tests for the structure-aware chunker (no database)."""

import random

import pytest

from app.chunking.base import Chunker
from app.chunking.structure import StructureChunker, split_text
from app.schemas.extraction import BlockKind, TextBlock

UK = "Це перше речення. Це друге речення! А це третє? Їжак, ґанок, єдність."


def para(text: str, page: int | None = None) -> TextBlock:
    return TextBlock(kind=BlockKind.PARAGRAPH, text=text, page=page)


def heading(text: str, level: int = 1) -> TextBlock:
    return TextBlock(kind=BlockKind.HEADING, text=text, level=level)


def table(rows: list[list[str]]) -> TextBlock:
    text = "\n".join("\t".join(r) for r in rows)
    return TextBlock(kind=BlockKind.TABLE, text=text, rows=rows)


def test_protocol_and_signature() -> None:
    chunker: Chunker = StructureChunker(1000, 150)
    assert chunker.signature == "structure-v1:1000:150"
    assert StructureChunker(500, 0).signature == "structure-v1:500:0"


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (10, 10), (10, 11), (10, -1)])
def test_invalid_parameters(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        StructureChunker(size, overlap)


def test_no_blocks_no_chunks() -> None:
    assert StructureChunker().chunk([]) == []


def test_short_document_is_one_chunk_with_sources() -> None:
    chunks = StructureChunker(1000, 100).chunk([para("Один.", 1), para("Два.", 2)])
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.text == "Один.\n\nДва."
    assert (chunk.page_start, chunk.page_end) == (1, 2)
    assert (chunk.block_start, chunk.block_end) == (0, 1)
    assert chunk.headings == ()


def test_blocks_are_not_split_when_they_fit() -> None:
    blocks = [para("a" * 60), para("b" * 60), para("c" * 60)]
    chunks = StructureChunker(130, 0).chunk(blocks)
    assert [c.text for c in chunks] == ["a" * 60 + "\n\n" + "b" * 60, "c" * 60]
    assert [(c.block_start, c.block_end) for c in chunks] == [(0, 1), (2, 2)]


def test_overlap_comes_from_the_previous_chunk_at_a_word_start() -> None:
    blocks = [para("alpha beta gamma delta " * 3), para("epsilon zeta eta theta")]
    chunks = StructureChunker(80, 25).chunk(blocks)
    assert len(chunks) > 1
    for before, after in zip(chunks, chunks[1:], strict=False):
        tail = before.text[-25:]
        # The beginning of the next chunk repeats a whole-word tail of the previous.
        shared = next(
            (n for n in range(25, 0, -1) if after.text.startswith(before.text[-n:])),
            0,
        )
        assert shared > 0
        assert before.text[-shared - 1].isspace() or shared == len(before.text)
        assert tail  # the previous chunk is long enough to overlap


def test_no_overlap_when_zero() -> None:
    chunks = StructureChunker(50, 0).chunk([para("слово " * 40)])
    joined = " ".join(c.text for c in chunks)
    assert joined == ("слово " * 40).strip()


def test_long_paragraph_is_cut_at_sentence_boundaries() -> None:
    text = " ".join(f"Речення номер {i} закінчується крапкою." for i in range(20))
    chunks = StructureChunker(200, 0).chunk([para(text)])
    assert len(chunks) > 3
    assert all(c.text.endswith(".") for c in chunks)
    assert all(len(c.text) <= 200 for c in chunks)


def test_unbroken_text_is_hard_cut_without_empty_chunks() -> None:
    chunks = StructureChunker(10, 3).chunk([para("x" * 95)])
    assert all(0 < len(c.text) <= 10 for c in chunks)
    assert chunks[0].text == "x" * 10


def test_unicode_is_preserved_exactly() -> None:
    text = (UK + " ") * 30
    chunks = StructureChunker(120, 30).chunk([para(text)])
    combined = " ".join(c.text for c in chunks)
    for word in ("Їжак,", "ґанок,", "єдність."):
        assert word in combined
    assert all("\ufffd" not in c.text for c in chunks)
    assert all(len(c.text) <= 120 for c in chunks)


def test_page_numbers_are_kept_per_chunk() -> None:
    blocks = [para("а" * 90, 1), para("б" * 90, 2), para("в" * 90, 3)]
    chunks = StructureChunker(100, 0).chunk(blocks)
    assert [(c.page_start, c.page_end) for c in chunks] == [(1, 1), (2, 2), (3, 3)]


def test_overlap_sources_are_included_in_pages_and_blocks() -> None:
    blocks = [para("слово " * 14, 1), para("інше " * 14, 2)]
    chunks = StructureChunker(100, 30).chunk(blocks)
    assert len(chunks) == 2
    first, second = chunks
    assert (first.block_start, first.block_end) == (0, 0)
    # The second chunk starts with text copied from block 0 (page 1).
    assert second.text.startswith("слово")
    assert (second.block_start, second.block_end) == (0, 1)
    assert (second.page_start, second.page_end) == (1, 2)
    assert len(second.text) <= 100


def test_docx_blocks_have_no_pages() -> None:
    chunks = StructureChunker().chunk([para("text")])
    assert (chunks[0].page_start, chunks[0].page_end) == (None, None)


def test_heading_path_follows_levels() -> None:
    blocks = [
        heading("Розділ 1", 1),
        para("Текст першого розділу. " * 5),
        heading("Підрозділ 1.1", 2),
        para("Текст підрозділу. " * 5),
        heading("Розділ 2", 1),
        para("Текст другого розділу. " * 5),
    ]
    chunks = StructureChunker(120, 0).chunk(blocks)
    paths = {c.headings for c in chunks}
    assert ("Розділ 1",) in paths
    assert ("Розділ 1", "Підрозділ 1.1") in paths
    assert ("Розділ 2",) in paths
    assert ("Розділ 1", "Розділ 2") not in paths


def test_heading_stays_with_the_following_text() -> None:
    blocks = [para("а" * 80), heading("Заголовок"), para("б" * 60)]
    chunks = StructureChunker(100, 0).chunk(blocks)
    assert chunks[0].text == "а" * 80
    assert chunks[1].text.startswith("Заголовок")
    assert chunks[1].headings == ("Заголовок",)
    assert (chunks[1].block_start, chunks[1].block_end) == (1, 2)


def test_small_table_stays_whole_with_tabs() -> None:
    rows = [["Назва", "Ціна"], ["Хліб", "30"]]
    chunks = StructureChunker(1000, 0).chunk([para("до"), table(rows), para("після")])
    assert len(chunks) == 1
    assert "Назва\tЦіна\nХліб\t30" in chunks[0].text


def test_large_table_is_split_by_rows_and_repeats_the_header() -> None:
    rows = [["Квартал", "Дохід"], *[[f"Q{i}", str(i * 100)] for i in range(40)]]
    chunks = StructureChunker(120, 0).chunk([table(rows)])
    assert len(chunks) > 3
    assert all(c.text.startswith("Квартал\tДохід") for c in chunks)
    assert all(len(c.text) <= 120 for c in chunks)
    body = "\n".join(line for c in chunks for line in c.text.split("\n")[1:])
    assert all(f"Q{i}\t{i * 100}" in body for i in range(40))
    # No row is torn between chunks.
    for chunk in chunks:
        for line in chunk.text.split("\n"):
            assert line.count("\t") == 1


def test_row_longer_than_a_chunk_is_cut_as_text() -> None:
    chunks = StructureChunker(50, 0).chunk([table([["h", "x"], ["long " * 30, "y"]])])
    assert all(len(c.text) <= 50 for c in chunks)
    assert "".join(c.text for c in chunks).count("long") >= 30


def test_deterministic() -> None:
    blocks = [heading("Т"), para(UK * 20, 1), table([["a", "b"], ["c", "d"]])]
    assert StructureChunker(150, 30).chunk(blocks) == StructureChunker(150, 30).chunk(
        blocks
    )


def test_split_text_basics() -> None:
    assert split_text("   ", 10) == []
    assert split_text("short", 10) == [("short", "")]
    pieces = split_text("one two three four five six", 12)
    assert all(len(p) <= 12 for p, _ in pieces)
    assert " ".join(p for p, _ in pieces) == "one two three four five six"


@pytest.mark.parametrize("seed", range(40))
def test_invariants_on_random_documents(seed: int) -> None:
    """Never empty, never too long, always terminates, covers all the text."""
    rng = random.Random(seed)
    words = [
        "слово",
        "word",
        "Їжак.",
        "ґанок!",
        "x" * 40,
        "a",
        "b?",
        "дуже-довге-слово",
    ]
    blocks: list[TextBlock] = []
    for _ in range(rng.randint(1, 12)):
        kind = rng.choice(["p", "p", "h", "t"])
        if kind == "h":
            blocks.append(heading(" ".join(rng.choices(words, k=3)), rng.randint(1, 3)))
        elif kind == "t":
            rows = [
                [" ".join(rng.choices(words, k=rng.randint(1, 4))) for _ in range(2)]
                for _ in range(rng.randint(1, 15))
            ]
            blocks.append(table(rows))
        else:
            text = (rng.choice(["\n", " ", "\n\n"])).join(
                rng.choices(words, k=rng.randint(1, 80))
            )
            blocks.append(para(text, rng.randint(1, 5)))
    size = rng.choice([20, 60, 200])
    overlap = rng.choice([0, size // 4, size // 2])

    chunks = StructureChunker(size, overlap).chunk(blocks)

    assert chunks
    for chunk in chunks:
        assert 0 < len(chunk.text) <= size
        assert chunk.text.strip() == chunk.text
        assert 0 <= chunk.block_start <= chunk.block_end < len(blocks)
    flat = " ".join(c.text for c in chunks).split()
    originals = {w for b in blocks for w in b.text.split()}
    assert set(flat) <= originals | {w for w in flat if len(w) <= size}
    # Every word of the document appears in some chunk (nothing is dropped).
    for block in blocks:
        for word in block.text.split():
            assert any(word in c.text for c in chunks) or len(word) > size
