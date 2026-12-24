from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from controllers.RetrievalController import (Candidate, RetrievalController, RetrievalFilters,
                                             RetrievalOptions, dedupe_key, format_citation,
                                             format_time, fuse_relative, fuse_rrf, has_gap,
                                             merge_chunks, min_max_scale, mmr_select,
                                             mmr_select_lexical, rerank_text, top_by_score)
from controllers.RerankController import RerankerNotConfiguredError
from models.ChunkModel import tsquery_any
from routes.schemas.retrieval import MultiRetrieveRequest, RetrieveRequest

from fakes import make_fake_reranker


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


def test_lexical_mmr():
    texts = ["red apple pie", "red apple pie recipe", "green banana bread"]
    assert mmr_select_lexical([3.0, 2.9, 1.0], texts, 3, lambda_mult=1.0) == [0, 1, 2]
    assert mmr_select_lexical([3.0, 2.9, 1.0], texts, 2, lambda_mult=0.3) == [0, 2]
    assert mmr_select_lexical([0.0, 0.0], ["", ""], 2, 0.5) == [0, 1]  # no words, no scores
    assert mmr_select_lexical([1.0, 2.0], ["a", "b"], 2, 1.0, groups=[1, 1],
                              max_per_group=1) == [1]
    assert mmr_select_lexical([], [], 3, 0.5) == []


# ------------------------- fusion -------------------------

def test_fuse_rrf():
    fused = fuse_rrf([["a", "b", "c"], ["c", "d"]], (0.5, 0.5), k=60)
    assert fused["a"] == pytest.approx(0.5 / 61)
    assert fused["c"] == pytest.approx(0.5 / 63 + 0.5 / 61)
    assert max(fused, key=fused.get) == "c"
    only_first = fuse_rrf([["a", "b"], ["b", "x"]], (1.0, 0.0))
    assert only_first["x"] == 0.0 and only_first["a"] > only_first["b"]
    assert fuse_rrf([[], []], (0.5, 0.5)) == {}


def test_fuse_relative():
    fused = fuse_relative([[("a", 0.9), ("b", 0.5), ("c", 0.1)], [("c", 12.0), ("d", 4.0)]],
                          (0.5, 0.5))
    assert fused == pytest.approx({"a": 0.5, "b": 0.25, "c": 0.5, "d": 0.0})
    assert fuse_relative([[("a", 2.0), ("b", 2.0)], []], (0.3, 0.7)) == \
        pytest.approx({"a": 0.3, "b": 0.3})


def test_tsquery_any_quotes_lexemes():
    assert tsquery_any(["run", "databas"]) == "'run' | 'databas'"
    assert tsquery_any(["o'brien", "a\\b"]) == "'o''brien' | 'a\\\\b'"
    assert tsquery_any([]) == ""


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
    # Reranking fetches the reranker's share plus room for duplicates.
    assert count(RetrievalOptions(top_k=5), post_filtered=False, reranked=True) == 30
    assert count(RetrievalOptions(top_k=5, rerank_candidates=200), post_filtered=False,
                 reranked=True) == 210


def test_rerank_text():
    assert rerank_text("Refund policy.v2.pdf", "30 days.") == "Refund policy.v2\n\n30 days."
    assert rerank_text("", "30 days.") == rerank_text(None, "30 days.") == "30 days."


# ------------------------- reranking -------------------------

def test_min_max_scale():
    assert min_max_scale([2.0, 4.0, 3.0]).tolist() == [0.0, 1.0, 0.5]
    assert min_max_scale([-7.0, -7.0]).tolist() == [1.0, 1.0]
    assert min_max_scale([]).tolist() == []


@pytest.mark.parametrize("top_k, expected", [(1, 20), (5, 20), (10, 40), (25, 100), (100, 100)])
def test_rerank_count_default(top_k, expected):
    assert RetrievalOptions(top_k=top_k).rerank_count == expected


def test_rerank_candidates_bounds():
    assert RetrievalOptions(top_k=5, rerank_candidates=7).rerank_count == 7
    with pytest.raises(ValueError, match="rerank_candidates"):
        RetrievalOptions(top_k=10, rerank_candidates=5)
    with pytest.raises(ValueError, match="rerank_candidates"):
        RetrievalOptions(top_k=10, rerank_candidates=201)


def test_choosing_the_reranker():
    reranker = make_fake_reranker()

    def choose(client, by_default, rerank, query="q"):
        process = SimpleNamespace(project_model=None, document_model=None, chunk_model=None,
                                  vectordb_controller=None)
        controller = RetrievalController(process, reranker_client=client,
                                         rerank_by_default=by_default)
        warnings = []
        return controller._reranker(RetrievalOptions(rerank=rerank), query, warnings), warnings

    assert choose(reranker, False, None) == (None, [])
    assert choose(reranker, False, True) == (reranker, [])
    assert choose(reranker, True, None) == (reranker, [])
    assert choose(reranker, True, False) == (None, [])
    assert choose(None, True, None) == (None, [])  # default on, nothing configured: skip
    with pytest.raises(RerankerNotConfiguredError):
        choose(None, False, True)
    with pytest.raises(ValueError, match="text query"):
        choose(reranker, False, True, query=None)
    chosen, warnings = choose(reranker, True, None, query=None)
    assert chosen is None and warnings == [
        "Not reranked: the request has a query vector but no text query."]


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
    with pytest.raises(ValidationError, match="at least top_k"):
        RetrieveRequest(query="x", top_k=10, rerank_candidates=5)
    with pytest.raises(ValidationError, match="text query"):
        RetrieveRequest(vector=[0.1], rerank=True)
    with pytest.raises(ValidationError, match="need reranking"):
        RetrieveRequest(query="x", rerank=False, rerank_threshold=0.5)
    with pytest.raises(ValidationError):
        RetrieveRequest(query="x", rerank_candidates=201)
    assert RetrieveRequest(vector=[0.1]).to_options().rerank is None
    reranked = RetrieveRequest(query="x", rerank=True, rerank_candidates=30,
                               rerank_threshold=0.2).to_options()
    assert (reranked.rerank, reranked.rerank_count, reranked.rerank_threshold) == (True, 30, 0.2)
    request = RetrieveRequest(query="x", filters={"file_extensions": [".PDF", "pdf", "Docx"]},
                              diversity=0.5)
    options = request.to_options()
    assert options.filters.file_extensions == ["docx", "pdf"]
    assert options.diversity == 0.5 and options.dedupe is True
    assert options.mode == "vector" and options.uses_vectors and not options.uses_keywords


def test_request_modes():
    with pytest.raises(ValidationError):
        RetrieveRequest(mode="keyword")
    with pytest.raises(ValidationError):
        RetrieveRequest(mode="keyword", query="x", vector=[1.0])
    with pytest.raises(ValidationError):
        RetrieveRequest(mode="hybrid", vector=[1.0])
    with pytest.raises(ValidationError):
        RetrieveRequest(mode="hybrid", query="x", alpha=-0.1)
    with pytest.raises(ValidationError):
        RetrieveRequest(mode="hybrid", query="x", rrf_k=0)
    options = RetrieveRequest(mode="hybrid", query="x", vector=[1.0], alpha=0.2,
                              fusion="relative_score", keyword_match="all").to_options()
    assert (options.mode, options.alpha, options.fusion, options.keyword_match) == \
        ("hybrid", 0.2, "relative_score", "all")
    assert options.uses_vectors and options.uses_keywords
    assert not RetrieveRequest(mode="keyword", query="x").to_options().uses_vectors


@pytest.mark.parametrize("kwargs", [{"mode": "semantic"}, {"fusion": "max"},
                                    {"keyword_match": "some"}, {"alpha": 2.0}])
def test_options_validate(kwargs):
    with pytest.raises(ValueError):
        RetrievalOptions(**kwargs)
