"""Query transformations: the prompt and schema, reply cleaning, the
transformer (with a fake LLM), fusing the queries' lists and the request
validation."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from controllers.LLMController import LLMNotConfiguredError
from controllers.RetrievalController import (Candidate, RetrievalController, RetrievalOptions,
                                             fuse_queries)
from fakes import make_fake_llm
from routes.schemas.evaluation import EvaluateRequest
from routes.schemas.retrieval import RetrieveRequest
from stores.llm.LLMInterface import LLMError
from stores.llm.query_transform import (KINDS, QueryTransformer, QueryTransformOptions,
                                        build_prompt, build_schema, clean_query,
                                        queries_from_reply)


def opts(*kinds, **kwargs):
    return QueryTransformOptions(kinds=list(kinds), **kwargs)


def searched(result):
    return [(q.kind, q.text) for q in result.queries]


# ------------------------- options -------------------------

def test_options_validate():
    assert opts("hyde", "rewrite", "hyde").kinds == ["rewrite", "hyde"]  # ordered, unique
    with pytest.raises(ValueError, match="Unknown query transform"):
        opts("magic")
    with pytest.raises(ValueError, match="at least one"):
        opts()
    with pytest.raises(ValueError, match="variants"):
        opts("multi_query", variants=11)
    with pytest.raises(ValueError, match="history"):
        opts("rewrite", history=[{"role": "system", "content": "x"}])


def test_original_is_searched_unless_rewritten():
    assert opts("multi_query").searches_original
    assert not opts("rewrite").searches_original
    assert opts("rewrite", include_original=True).searches_original
    assert not opts("multi_query", include_original=False).searches_original


# ------------------------- prompt -------------------------

def test_schema_has_one_field_per_kind():
    schema = build_schema(opts(*KINDS))
    assert schema["required"] == ["rewritten", "variants", "hypothetical_documents",
                                  "sub_questions", "step_back", "keywords"]
    assert schema["properties"]["rewritten"] == {"type": "string"}
    assert schema["properties"]["variants"] == {"type": "array", "items": {"type": "string"}}
    assert build_schema(opts("hyde"))["required"] == ["hypothetical_documents"]


def test_prompt_asks_only_the_requested_tasks():
    prompt = build_prompt("  what is RRF?  ", opts("multi_query", "hyde", variants=4,
                                                    hypothetical_documents=2), "hybrid")
    assert "semantic similarity (embeddings) and by keywords" in prompt["system"]
    assert "<question>\nwhat is RRF?\n</question>" in prompt["user"]
    assert '"variants": 4 different' in prompt["user"]
    assert '"hypothetical_documents": 2 short' in prompt["user"]
    assert "rewritten" not in prompt["user"] and "<conversation>" not in prompt["user"]


def test_prompt_includes_the_history():
    history = [{"role": "user", "content": "Tell me about the X200 router"},
               {"role": "assistant", "content": "It is a dual-band router. " + "x" * 3000}]
    prompt = build_prompt("and its price?", opts("rewrite", history=history), "vector")
    assert "user: Tell me about the X200 router" in prompt["user"]
    assert "assistant: [...] " in prompt["user"]  # long messages keep their end
    assert prompt["user"].index("<conversation>") < prompt["user"].index("<question>")


# ------------------------- reply cleaning -------------------------

@pytest.mark.parametrize("text, expected", [
    ("  1. reset   the router ", "reset the router"),
    ("- reset the router", "reset the router"),
    ('"reset the router"', "reset the router"),
    ("(2) reset", "reset"),
    (None, ""),
    (42, ""),
])
def test_clean_query(text, expected):
    assert clean_query(text) == expected


def test_clean_query_cuts_long_text_at_a_word():
    assert clean_query("word " * 300, max_chars=50) == ("word " * 10).strip()


def test_queries_from_reply_dedupes_and_caps():
    reply = {
        "variants": ["How do I reset the router?", "how do i RESET the router",
                     "Factory reset steps", "Restore default settings", "Fourth one"],
        "hypothetical_documents": ["To reset the router, hold the button.",
                                   "To reset the router, hold the button!"],
        "sub_questions": [],
        "step_back": "How is the router configured?",
    }
    result = queries_from_reply("How do I reset the router?", reply,
                                opts("multi_query", "hyde", "decompose", "step_back",
                                     variants=2, hypothetical_documents=2))
    assert searched(result) == [
        ("original", "How do I reset the router?"),
        ("step_back", "How is the router configured?"),
        ("multi_query", "Factory reset steps"),
        ("multi_query", "Restore default settings"),
        ("hyde", "To reset the router, hold the button."),
    ]
    assert result.primary == "How do I reset the router?"
    assert result.warnings == []


def test_rewrite_replaces_the_original_and_becomes_primary():
    result = queries_from_reply("and its price?", {"rewritten": "X200 router price"},
                                opts("rewrite"))
    assert searched(result) == [("rewrite", "X200 router price")]
    assert result.primary == "X200 router price"

    both = queries_from_reply("and its price?", {"rewritten": "X200 router price"},
                              opts("rewrite", include_original=True))
    assert searched(both) == [("original", "and its price?"), ("rewrite", "X200 router price")]


def test_an_empty_rewrite_falls_back_to_the_original():
    result = queries_from_reply("reset router", {"rewritten": "  "}, opts("rewrite"))
    assert searched(result) == [("original", "reset router")]
    assert result.primary == "reset router"
    assert "no rewritten query" in result.warnings[0]


def test_expand_adds_terms_to_the_query():
    result = queries_from_reply("reset router", {"keywords": ["factory reset", "reboot",
                                                              "Reboot", ""]},
                                opts("expand", include_original=False))
    assert searched(result) == [("expand", "reset router factory reset reboot")]
    assert result.queries[0].keyword_only and not result.queries[0].vector_only


def test_nothing_usable_searches_the_original():
    result = queries_from_reply("q", {"variants": []}, opts("multi_query",
                                                             include_original=False))
    assert searched(result) == [("original", "q")]
    assert "no usable queries" in result.warnings[-1]


def test_missing_fields_warn():
    result = queries_from_reply("q", {"variants": "not a list"}, opts("multi_query", "hyde"))
    assert searched(result) == [("original", "q"), ("multi_query", "not a list")]
    assert result.warnings == ["The LLM returned no usable hyde queries."]


# ------------------------- transformer -------------------------

def test_transformer_makes_one_json_call():
    reply = json.dumps({"rewritten": "X200 router price", "variants": ["X200 cost"]})
    llm = make_fake_llm([reply])
    result = QueryTransformer(llm).transform(
        "and its price?", opts("rewrite", "multi_query", variants=1,
                               history=[{"role": "user", "content": "the X200 router"}]),
        mode="vector")
    assert len(llm.requests) == 1
    request = llm.requests[0]
    assert request.json_schema["required"] == ["rewritten", "variants"]
    assert "the X200 router" in request.messages[0].content
    assert searched(result) == [("rewrite", "X200 router price"), ("multi_query", "X200 cost")]
    assert (result.model, result.input_tokens, result.output_tokens, result.attempts) == \
        ("fake-llm", 10, 5, 1)


def test_transformer_retries_invalid_json_then_raises():
    llm = make_fake_llm(["not json", "still not"])
    with pytest.raises(LLMError, match="valid JSON"):
        QueryTransformer(llm).transform("q", opts("multi_query"))
    assert len(llm.requests) == 2


# ------------------------- fusion -------------------------

def chunk(chunk_id, document_id=1):
    return SimpleNamespace(chunk_id=chunk_id, document_id=document_id, chunk_index=chunk_id,
                           parent_id=None, chunk_text=f"text {chunk_id}", chunk_metadata={})


def test_fuse_queries_favours_chunks_found_by_several_queries():
    a, b, c = chunk(1), chunk(2), chunk(3)
    lists = [[Candidate(a, 0.9), Candidate(b, 0.8)],
             [Candidate(c, 0.7, vector=[1.0]), Candidate(b, 0.6, vector=[0.5])],
             []]
    fused = fuse_queries(lists, k=60)
    assert [c.chunk.chunk_id for c in fused] == [2, 1, 3]
    assert fused[0].score == pytest.approx(2 / 62)
    assert fused[0].query_ranks == [(0, 2, 0.8), (1, 2, 0.6)]
    assert fused[0].vector == [0.5]  # the stored vector, from whichever list had it
    # Ties (1 and 3: rank 1 once each): the earlier query first.
    assert fused[1].query_ranks == [(0, 1, 0.9)]


# ------------------------- options and requests -------------------------

def test_retrieval_options_check_the_modes():
    with pytest.raises(ValueError, match="hyde"):
        RetrievalOptions(mode="keyword", query_transform=opts("hyde"))
    with pytest.raises(ValueError, match="expand"):
        RetrievalOptions(mode="vector", query_transform=opts("expand"))
    RetrievalOptions(mode="hybrid", query_transform=opts("hyde", "expand"))


def test_request_schema():
    request = RetrieveRequest(query="q", mode="hybrid", query_transform={
        "kinds": ["multi_query", "rewrite"], "variants": 2,
        "history": [{"role": "user", "content": " hi "}]})
    options = request.to_options().query_transform
    assert options.kinds == ["rewrite", "multi_query"]
    assert options.variants == 2 and options.history == [{"role": "user", "content": "hi"}]

    for body, message in [
        ({"vector": [0.1], "query_transform": {"kinds": ["rewrite"]}}, "text query"),
        ({"query": "q", "mode": "keyword", "query_transform": {"kinds": ["hyde"]}}, "hyde"),
        ({"query": "q", "query_transform": {"kinds": ["expand"]}}, "expand"),
        ({"query": "q", "query_transform": {"kinds": []}}, "at least 1"),
        ({"query": "q", "query_transform": {"kinds": ["rewrite", "rewrite"]}}, "repeat"),
        ({"query": "q", "query_transform": {"kinds": ["paraphrase"]}}, "rewrite"),
        ({"query": "q", "query_transform": {"kinds": ["rewrite"], "history": [
            {"role": "system", "content": "x"}]}}, "user"),
    ]:
        with pytest.raises(ValidationError, match=message):
            RetrieveRequest(**body)


def test_evaluation_configs_take_a_transform_but_no_history():
    request = EvaluateRequest(
        questions=[{"query": "q", "relevant": [{"document_id": 1}]}],
        configs=[{"name": "mq", "options": {"query_transform": {"kinds": ["multi_query"]}}}])
    assert request.resolved_configs()[0][2].query_transform.kinds == ["multi_query"]
    with pytest.raises(ValidationError, match="history"):
        EvaluateRequest(
            questions=[{"query": "q", "relevant": [{"document_id": 1}]}],
            configs=[{"name": "rw", "options": {"query_transform": {
                "kinds": ["rewrite"], "history": [{"role": "user", "content": "x"}]}}}])


def test_retrieve_needs_an_llm():
    process = SimpleNamespace(project_model=None, document_model=None, chunk_model=None,
                              vectordb_controller=None)
    controller = RetrievalController(process)
    options = RetrievalOptions(query_transform=opts("rewrite"))
    with pytest.raises(LLMNotConfiguredError):
        asyncio.run(controller.retrieve([1], query="q", options=options))
    with pytest.raises(ValueError, match="text query"):
        asyncio.run(RetrievalController(process, llm_client=make_fake_llm()).retrieve(
            [1], vector=[0.1], options=options))
    with pytest.raises(LLMNotConfiguredError):
        controller._transform("q", options)


def test_fallback_searches_the_original_query():
    process = SimpleNamespace(project_model=None, document_model=None, chunk_model=None,
                              vectordb_controller=None)
    controller = RetrievalController(process, llm_client=make_fake_llm([LLMError("down")]))
    with pytest.raises(LLMError):
        controller._transform("q", RetrievalOptions(query_transform=opts("multi_query")))
    result = controller._transform("q", RetrievalOptions(
        query_transform=opts("multi_query", fallback=True)))
    assert searched(result) == [("original", "q")]
    assert result.error and "down" in result.error
    assert result.warnings[0].startswith("Query transformation failed")
