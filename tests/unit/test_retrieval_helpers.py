from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from controllers.RetrievalController import (Candidate, RetrievalController, RetrievalFilters,
                                             RetrievalOptions, dedupe_key, format_citation,
                                             format_time, has_gap, merge_chunks, mmr_select, top_by_score)
from routes.schemas.retrieval import MultiRetrieveRequest, RetrieveRequest


def chunk(index, text, start=None, end=None, document_id=1, chunk_id=None):
    metadata = {}
    if start is not None:
        metadata = {"char_start": start, "char_end": end if end is not None else start + len(text)}
    return SimpleNamespace(chunk_index=index, chunk_text=text, chunk_metadata=metadata,
                           document_id=document_id, chunk_id=chunk_id or index + 1)


# ------------------------- citations -------------------------

@pytest.mark.parametrize("metadata, expected", [
    ({}, "a.txt"),
    (None, "a.txt"),
    ({"page_start": 3, "page_end": 3}, "a.txt, page 3"),
    ({"page_start": 2, "page_end": 4}, "a.txt, pages 2-4"),
    ({"page_start": 5, "page_end": 5, "page_unit": "slide"}, "a.txt, slide 5"),
    ({"page_start": 1, "page_end": 2, "page_unit": "sheet"}, "a.txt, sheets 1-2"),
    ({"start_time": 65.4, "end_time": 3725}, "a.txt, 1:05-1:02:05"),
    ({"start_time": 5}, "a.txt, 0:05"),
    ({"row_start": 2, "row_end": 9}, "a.txt, rows 2-9"),
    ({"row_start": 4, "row_end": 4}, "a.txt, row 4"),
    ({"headings": ["Guide", "Install"], "titles": ["ignored"]}, "a.txt, Guide > Install"),
    ({"titles": ["Sheet1", "Sheet2"]}, "a.txt, Sheet1; Sheet2"),
    ({"page_start": 1, "page_end": 1, "headings": ["Intro"]}, "a.txt, page 1, Intro"),
])
def test_format_citation(metadata, expected):
    assert format_citation("a.txt", metadata) == expected


def test_format_time():
    assert format_time(0) == "0:00"
    assert format_time(59.6) == "1:00"
    assert format_time(3600) == "1:00:00"


def test_dedupe_key_ignores_case_and_whitespace():
    assert dedupe_key("  Hello\n\n  World ") == dedupe_key("hello world")


# ------------------------- context merging -------------------------

TEXT = "abcdefghijklmnopqrstuvwxyz"


def test_merge_overlapping_chunks_keeps_the_overlap_once():
    chunks = [chunk(0, TEXT[0:10], 0), chunk(1, TEXT[6:16], 6), chunk(2, TEXT[12:26], 12)]
    assert merge_chunks(chunks) == TEXT


def test_merge_adjacent_chunks_and_gaps():
    assert merge_chunks([chunk(0, TEXT[0:5], 0), chunk(1, TEXT[5:9], 5)]) == TEXT[0:9]
    assert merge_chunks([chunk(0, TEXT[0:5], 0), chunk(1, TEXT[8:12], 8)]) == \
        TEXT[0:5] + "\n\n" + TEXT[8:12]


def test_merge_skips_a_chunk_inside_the_previous_one():
    assert merge_chunks([chunk(0, TEXT[0:10], 0), chunk(1, TEXT[2:6], 2)]) == TEXT[0:10]


def test_merge_sorts_by_chunk_index():
    chunks = [chunk(1, TEXT[6:16], 6), chunk(0, TEXT[0:10], 0)]
    assert merge_chunks(chunks) == TEXT[0:16]


def test_merge_fills_gaps_from_the_document_text():
    document = "one two. three four. five six."
    chunks = [chunk(0, "one two.", 0), chunk(1, "three four.", 9), chunk(2, "five six.", 21)]
    assert has_gap(chunks)
    assert merge_chunks(chunks) == "one two.\n\nthree four.\n\nfive six."
    assert merge_chunks(chunks, document) == document
    # Offsets that do not match the text (document changed): no slicing.
    assert merge_chunks(chunks, "x" * len(document)) == merge_chunks(chunks)
    assert not has_gap([chunk(0, TEXT[0:10], 0), chunk(1, TEXT[6:16], 6)])
    assert not has_gap([chunk(0, "a"), chunk(1, "b")])


def test_merge_re_rendered_chunks_are_joined():
    # Table chunks: text longer than their span, so offsets can not be used.
    chunks = [chunk(0, "row: 1, name: a", 0, 5), chunk(1, "row: 2, name: b", 4, 9)]
    assert merge_chunks(chunks) == "row: 1, name: a\n\nrow: 2, name: b"
    assert merge_chunks([chunk(0, "x"), chunk(1, "y")]) == "x\n\ny"


# ------------------------- selection -------------------------

def test_mmr_pure_relevance_is_score_order():
    query = [1.0, 0.0]
    vectors = [[0.5, 0.5], [1.0, 0.1], [0.0, 1.0]]
    assert mmr_select(query, vectors, 3, lambda_mult=1.0) == [1, 0, 2]


def test_mmr_diversity_skips_near_duplicates():
    query = [1.0, 0.0, 0.0]
    vectors = [[1.0, 0.0, 0.0], [0.99, 0.01, 0.0], [0.7, 0.7, 0.0]]
    assert mmr_select(query, vectors, 2, lambda_mult=1.0) == [0, 1]
    assert mmr_select(query, vectors, 2, lambda_mult=0.3) == [0, 2]


def test_mmr_respects_group_cap_and_edge_cases():
    query = [1.0, 0.0]
    vectors = [[1.0, 0.0], [0.9, 0.1], [0.1, 0.9]]
    assert mmr_select(query, vectors, 3, 1.0, groups=["a", "a", "b"], max_per_group=1) == [0, 2]
    assert mmr_select(query, [], 3, 0.5) == []
    assert mmr_select(query, vectors, 0, 0.5) == []
    assert mmr_select(query, [[0.0, 0.0], [1.0, 0.0]], 2, 0.5)[0] == 1  # zero vector is safe


def test_mmr_scales_to_the_candidate_cap():
    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(500, 256))
    chosen = mmr_select(vectors[0], vectors, 50, 0.5)
    assert len(chosen) == len(set(chosen)) == 50
    assert chosen[0] == 0


def test_top_by_score_caps_per_document():
    candidates = [Candidate(chunk=chunk(i, "t", document_id=d), score=1 - i / 10)
                  for i, d in enumerate([1, 1, 1, 2, 3])]
    picked = top_by_score(candidates, 3, max_per_document=1)
    assert [c.chunk.document_id for c in picked] == [1, 2, 3]
    assert len(top_by_score(candidates, 2)) == 2


# ------------------------- filters / options -------------------------

@pytest.mark.parametrize("page_from, page_to, metadata, expected", [
    (2, 3, {"page_start": 1, "page_end": 2}, True),
    (2, 3, {"page_start": 4, "page_end": 5}, False),
    (2, None, {"page_start": 1, "page_end": 1}, False),
    (None, 2, {"page_start": 2}, True),
    (1, 9, {}, False),
    (1, 9, None, False),
])
def test_page_matches(page_from, page_to, metadata, expected):
    assert RetrievalFilters(page_from=page_from, page_to=page_to).page_matches(metadata) is expected


def test_candidate_count():
    count = RetrievalController._candidate_count
    assert count(RetrievalOptions(top_k=5), post_filtered=False) == 15
    assert count(RetrievalOptions(top_k=50), post_filtered=False) == 100
    assert count(RetrievalOptions(top_k=5), post_filtered=True) == 40
    assert count(RetrievalOptions(top_k=100), post_filtered=True) == 400
    assert count(RetrievalOptions(top_k=10, candidates=3), post_filtered=True) == 10


def test_filters_documents_flag():
    assert not RetrievalFilters().filters_documents
    assert not RetrievalFilters(exclude_document_ids=[]).filters_documents
    assert RetrievalFilters(file_extensions=["pdf"]).filters_documents
    assert RetrievalFilters(page_from=1).filters_pages


# ------------------------- request schema -------------------------

def test_request_needs_exactly_one_of_query_or_vector():
    with pytest.raises(ValidationError):
        RetrieveRequest()
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", vector=[1.0])
    assert RetrieveRequest(vector=[0.1, 0.2]).query is None


def test_request_validation():
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", top_k=10, candidates=5)
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", filters={"page_from": 3, "page_to": 2})
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", filters={"unknown": 1})
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", filters={"file_extensions": [" . "]})
    with pytest.raises(ValidationError):
        MultiRetrieveRequest(query="x", project_ids=[])
    request = RetrieveRequest(query="x", filters={"file_extensions": [".PDF", "pdf", "Docx"]},
                              diversity=0.5)
    options = request.to_options()
    assert options.filters.file_extensions == ["docx", "pdf"]
    assert options.diversity == 0.5 and options.dedupe is True
