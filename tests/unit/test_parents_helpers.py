"""Small-to-big retrieval: building parent chunks, their config, and
collapsing search candidates into parents."""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from controllers.ProcessController import ProcessController
from controllers.RetrievalController import (Candidate, RetrievalController, RetrievalOptions,
                                             collapse_to_parents)
from routes.schemas.data import ChunkingOptions
from routes.schemas.retrieval import RetrieveRequest
from stores.chunking.ChunkerFactory import ChunkerFactory
from stores.chunking.ChunkerInterface import Chunk, ChunkingConfig, DocumentText
from stores.chunking.parents import assign_parents, build_parents, parent_metadata
from stores.chunking.splitting import ChunkingError
from stores.loaders.LoaderInterface import LoadedDocument, Section


def text_document(*sections, page_unit=None, content_type="text"):
    return LoadedDocument(sections=list(sections), loader="test", content_type=content_type,
                          page_unit=page_unit)


def spans(text, size):
    """Verbatim chunks of ``size`` characters."""
    return [Chunk(text=text[i:i + size], char_start=i, char_end=min(i + size, len(text)),
                  chunk_index=n) for n, i in enumerate(range(0, len(text), size))]


# ------------------------- building parents -------------------------

def test_parents_cover_every_chunk_once_in_order():
    text = "".join(f"word{i:03d} " for i in range(200))
    chunks = spans(text, 50)
    parents = build_parents(text, chunks, 200)
    assert [p.parent_index for p in parents] == list(range(len(parents)))
    owner = assign_parents(parents)
    assert sorted(owner) == [c.chunk_index for c in chunks]
    assert all(len(p.text) <= 200 for p in parents)
    # Consecutive and verbatim: each parent is its span of the text.
    for parent in parents:
        assert parent.text == text[parent.char_start:parent.char_end]
        assert parent.metadata["chunk_start"] == parent.chunk_start
        assert parent.metadata["chunk_end"] == parent.chunk_end
    assert parents[0].chunk_start == 0 and parents[-1].chunk_end == len(chunks) - 1


def test_overlapping_chunks_keep_the_overlap_once():
    text = "abcdefghij" * 6
    chunks = [Chunk(text=text[a:b], char_start=a, char_end=b, chunk_index=i)
              for i, (a, b) in enumerate([(0, 20), (15, 35), (30, 50), (45, 60)])]
    (parent,) = build_parents(text, chunks, 100)
    assert parent.text == text
    assert (parent.chunk_start, parent.chunk_end) == (0, 3)


def test_the_text_between_chunks_is_kept():
    text = "first part.\n\n\nsecond part."
    chunks = [Chunk("first part.", 0, 11, chunk_index=0),
              Chunk("second part.", 14, 26, chunk_index=1)]
    (parent,) = build_parents(text, chunks, 100)
    assert parent.text == text


def test_a_chunk_larger_than_the_parent_size_is_its_own_parent():
    text = "x" * 300 + "y" * 30
    chunks = [Chunk(text[:300], 0, 300, chunk_index=0), Chunk(text[300:], 300, 330, chunk_index=1)]
    parents = build_parents(text, chunks, 100)
    assert [(p.chunk_start, p.chunk_end) for p in parents] == [(0, 0), (1, 1)]


def test_rerendered_chunks_are_joined():
    chunks = [Chunk("h\nr1", 0, 5, {"row_start": 2, "row_end": 2}, chunk_index=0),
              Chunk("h\nr2", 6, 11, {"row_start": 3, "row_end": 3}, chunk_index=1)]
    (parent,) = build_parents("h,x\nr1,y\nr2,z", chunks, 100)
    assert parent.text == "h\nr1\n\nh\nr2"
    assert parent.metadata["row_start"] == 2 and parent.metadata["row_end"] == 3


def test_parents_end_at_a_new_section_once_half_full():
    text = "a" * 60 + "b" * 60 + "c" * 20 + "d" * 20
    chunks = [Chunk(text[0:60], 0, 60, {"headings": ["A"]}, chunk_index=0),
              Chunk(text[60:120], 60, 120, {"headings": ["B"]}, chunk_index=1),
              Chunk(text[120:140], 120, 140, {"headings": ["B"]}, chunk_index=2),
              Chunk(text[140:160], 140, 160, {"headings": ["C"]}, chunk_index=3)]
    parents = build_parents(text, chunks, 100)
    # A (60/100, half full) ends at B; B + B (80) is half full and ends at C.
    assert [(p.chunk_start, p.chunk_end) for p in parents] == [(0, 0), (1, 2), (3, 3)]
    assert parents[1].metadata["headings"] == ["B"]


def test_small_sections_share_a_parent():
    text = "a" * 20 + "b" * 20
    chunks = [Chunk(text[:20], 0, 20, {"headings": ["Guide", "A"]}, chunk_index=0),
              Chunk(text[20:], 20, 40, {"headings": ["Guide", "B"]}, chunk_index=1)]
    (parent,) = build_parents(text, chunks, 100)
    assert parent.metadata["headings"] == ["Guide"]  # what both share


def test_parents_never_span_two_sheets():
    chunks = [Chunk("r1", 0, 2, {"sheet": "S1"}, chunk_index=0),
              Chunk("r2", 3, 5, {"sheet": "S2"}, chunk_index=1)]
    parents = build_parents("xxxxxxxx", chunks, 1000)
    assert [p.metadata["sheet"] for p in parents] == ["S1", "S2"]


def test_parent_metadata_combines_locations():
    chunks = [Chunk("a", 0, 1, {"page_start": 2, "page_end": 3, "page_unit": "slide",
                               "titles": ["Intro"], "start_time": 5.0, "end_time": 9.0}),
              Chunk("b", 1, 2, {"page_start": 4, "page_end": 4, "titles": ["Intro", "Next"],
                               "start_time": 9.0, "end_time": 12.5})]
    assert parent_metadata(chunks) == {"page_start": 2, "page_end": 4, "page_unit": "slide",
                                       "titles": ["Intro", "Next"], "start_time": 5.0,
                                       "end_time": 12.5}


def test_parents_from_a_chunked_document():
    pages = [Section(text=f"Page {n}. " + "lorem ipsum dolor sit amet. " * 8, page=n)
             for n in range(1, 6)]
    loaded = text_document(*pages, page_unit="page")
    config = ChunkingConfig.from_settings(chunk_size=100, chunk_overlap=20,
                                          parent_chunk_size=400)
    chunks = ChunkerFactory().chunk(loaded, config)
    parents = ProcessController._parents(loaded, chunks, config)
    text = DocumentText(loaded).text
    assert 1 < len(parents) < len(chunks)
    assert sorted(assign_parents(parents)) == [c.chunk_index for c in chunks]
    for parent in parents:
        assert parent.text == text[parent.char_start:parent.char_end]
        assert len(parent.text) <= 400
        assert parent.metadata["page_start"] <= parent.metadata["page_end"]


def test_no_parents_without_a_parent_size():
    loaded = text_document(Section(text="some text " * 50))
    config = ChunkingConfig.from_settings(chunk_size=100, chunk_overlap=0)
    chunks = ChunkerFactory().chunk(loaded, config)
    assert ProcessController._parents(loaded, chunks, config) == []


# ------------------------- config -------------------------

def test_parent_size_must_exceed_the_chunk_size():
    with pytest.raises(ChunkingError):
        ChunkingConfig.from_settings(chunk_size=500, parent_chunk_size=500)
    with pytest.raises(ChunkingError):
        ChunkingConfig.from_settings(chunk_size=500, parent_chunk_size=200_000)
    assert ChunkingConfig.from_settings(chunk_size=500, parent_chunk_size=2000) \
        .parent_chunk_size == 2000


def test_zero_turns_parents_off():
    settings = SimpleNamespace(PARENT_CHUNK_SIZE=4000)
    assert ChunkingConfig.from_settings(settings).parent_chunk_size == 4000
    assert ChunkingConfig.from_settings(settings, parent_chunk_size=0).parent_chunk_size is None


def test_a_default_parent_size_the_chunk_size_outgrew_is_dropped():
    settings = SimpleNamespace(PARENT_CHUNK_SIZE=2000)
    assert ChunkingConfig.from_settings(settings, chunk_size=3000).parent_chunk_size is None
    with pytest.raises(ChunkingError):  # asked for explicitly: an error
        ChunkingConfig.from_settings(settings, chunk_size=3000, parent_chunk_size=2000)


def test_stored_config_round_trips():
    config = ChunkingConfig.from_settings(chunk_size=200, parent_chunk_size=1000)
    assert ChunkingConfig.from_dict(config.to_dict()).parent_chunk_size == 1000
    assert ChunkingConfig.from_dict({"chunk_size": 200, "chunk_overlap": 0}) \
        .parent_chunk_size is None


def test_chunking_options_schema():
    assert ChunkingOptions(parent_chunk_size=3000).to_options() == {"parent_chunk_size": 3000}
    with pytest.raises(ValidationError):
        ChunkingOptions(parent_chunk_size=-1)


# ------------------------- retrieval -------------------------

def db_chunk(chunk_id, index, parent_id=None, document_id=1, text=None):
    return SimpleNamespace(chunk_id=chunk_id, chunk_index=index, parent_id=parent_id,
                           document_id=document_id, chunk_text=text or f"chunk {chunk_id}",
                           chunk_metadata={"page_start": index + 1, "page_end": index + 1})


def db_parent(parent_id, index, chunk_start, chunk_end):
    return SimpleNamespace(parent_id=parent_id, parent_index=index,
                           parent_text=f"parent {parent_id}",
                           parent_metadata={"page_start": chunk_start + 1,
                                            "page_end": chunk_end + 1,
                                            "chunk_start": chunk_start, "chunk_end": chunk_end})


def test_collapse_keeps_the_best_chunk_of_each_parent():
    parents = {10: db_parent(10, 0, 0, 2), 11: db_parent(11, 1, 3, 5)}
    candidates = [Candidate(db_chunk(2, 1, 10), 0.9), Candidate(db_chunk(5, 4, 11), 0.8),
                  Candidate(db_chunk(1, 0, 10), 0.7), Candidate(db_chunk(9, 0, None, 2), 0.6),
                  Candidate(db_chunk(3, 2, 10), 0.5)]
    collapsed, merged = collapse_to_parents(candidates, parents)
    assert merged == 2
    assert [c.chunk.chunk_id for c in collapsed] == [2, 5, 9]
    first = collapsed[0]
    assert first.text == "parent 10" and first.score == 0.9
    assert first.metadata["chunk_start"] == 0
    assert [(chunk.chunk_id, score) for chunk, score in first.matches] == \
        [(2, 0.9), (1, 0.7), (3, 0.5)]
    # A chunk without a parent (indexed before parents were configured) stays.
    assert collapsed[2].parent is None and collapsed[2].text == "chunk 9"


def test_a_missing_parent_leaves_the_chunk_as_is():
    collapsed, merged = collapse_to_parents([Candidate(db_chunk(1, 0, 99), 0.5)], {})
    assert merged == 0 and collapsed[0].parent is None


def test_context_window_spans_the_parent():
    candidate = Candidate(db_chunk(5, 4, 11), 0.8, parent=db_parent(11, 1, 3, 5))
    assert RetrievalController._window(candidate, 0) == (3, 5)
    assert RetrievalController._window(candidate, 2) == (1, 7)
    assert RetrievalController._window(Candidate(db_chunk(1, 0), 0.5), 2) == (0, 2)


def test_return_parents_option():
    assert RetrievalOptions().return_parents is True
    request = RetrieveRequest(query="q", return_parents=False)
    assert request.to_options().return_parents is False
