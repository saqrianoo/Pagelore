"""Query transformations: LLM-written queries searched with the original
one and fused (with a fake LLM replying JSON)."""
import json

import pytest

from fakes import make_fake_llm, make_fake_reranker
from stores.llm.LLMInterface import LLMError

V1 = "/api/v1"

DOCS = {
    "price.txt": "The X200 router costs 89 dollars in every store.",
    "reset.txt": "Hold the pin button for ten seconds to restore factory defaults.",
    "wifi.txt": "Wireless coverage reaches thirty meters indoors with both antennas.",
    "warranty.txt": "Hardware warranty lasts two years from the purchase date.",
}


@pytest.fixture
def docs(api):
    project = api.create_project("routers")
    pid = project["project_id"]
    for name, text in DOCS.items():
        api.upload_one(pid, raw=(name, text.encode()))
    return pid


@pytest.fixture
def llm(api):
    """Installs a fake LLM replying ``replies`` in turn (dicts are sent as
    JSON). Set on app.state directly: app_env restores it, and monkeypatch
    can not see attributes a Starlette State already holds."""

    def install(*replies):
        fake = make_fake_llm([json.dumps(r) if isinstance(r, dict) else r for r in replies])
        api.env.app.state.llm_client = fake
        return fake

    return install


def files(response):
    return [r["file_name"] for r in response["results"]]


def test_multi_query_finds_what_the_query_misses(api, docs, llm):
    fake = llm({"variants": ["restore factory defaults", "pin button"]})
    plain = api.retrieve(docs, query="how do I wipe my device", top_k=1)
    assert "query_transform" not in plain and "query_ranks" not in plain["results"][0]

    response = api.retrieve(docs, query="how do I wipe my device", top_k=2,
                            query_transform={"kinds": ["multi_query"], "variants": 2})
    assert files(response)[0] == "reset.txt"
    info = response["query_transform"]
    assert info["kinds"] == ["multi_query"]
    assert [(q["index"], q["kind"], q["text"], q["indexes"]) for q in info["queries"]] == [
        (0, "original", "how do I wipe my device", ["vector"]),
        (1, "multi_query", "restore factory defaults", ["vector"]),
        (2, "multi_query", "pin button", ["vector"]),
    ]
    assert info["primary_query"] == "how do I wipe my device"
    assert (info["model"], info["input_tokens"], info["output_tokens"], info["attempts"]) == \
        ("fake-llm", 10, 5, 1)
    top = response["results"][0]
    assert {rank["query"] for rank in top["query_ranks"]} >= {1, 2}
    assert top["score"] == pytest.approx(sum(1 / (60 + r["rank"]) for r in top["query_ranks"]))
    assert response["stats"]["searches"] == 3
    assert len(fake.requests) == 1
    assert fake.requests[0].json_schema["required"] == ["variants"]


def test_rewrite_with_history_searches_the_standalone_query(api, docs, llm):
    fake = llm({"rewritten": "X200 router price"})
    response = api.retrieve(docs, query="and how much is it?", top_k=1, mode="hybrid",
                            query_transform={"kinds": ["rewrite"], "history": [
                                {"role": "user", "content": "Tell me about the X200 router"},
                                {"role": "assistant", "content": "It is a dual-band router."}]})
    assert files(response) == ["price.txt"]
    info = response["query_transform"]
    assert [q["kind"] for q in info["queries"]] == ["rewrite"]  # replaces the original
    assert info["queries"][0]["indexes"] == ["vector", "keyword"]
    assert info["primary_query"] == "X200 router price"
    assert response["query"] == "and how much is it?"
    # One search: the hybrid details are kept, no query_ranks.
    result = response["results"][0]
    assert "vector_rank" in result and "query_ranks" not in result
    assert "searches" not in response["stats"]
    assert "Tell me about the X200 router" in fake.requests[0].messages[0].content


def test_hyde_searches_vectors_and_expand_keywords(api, docs, llm):
    llm({"hypothetical_documents": ["Wireless coverage of the router reaches far indoors."],
         "keywords": ["antennas", "wireless"]})
    response = api.retrieve(docs, query="signal range", mode="hybrid", top_k=2,
                            keyword_match="all",
                            query_transform={"kinds": ["hyde", "expand"]})
    queries = {q["kind"]: q for q in response["query_transform"]["queries"]}
    assert queries["original"]["indexes"] == ["vector", "keyword"]
    assert queries["hyde"]["indexes"] == ["vector"]
    assert queries["expand"]["indexes"] == ["keyword"]
    assert queries["expand"]["text"] == "signal range antennas wireless"
    # The expansion matches any of its terms although keyword_match is "all".
    assert files(response)[0] == "wifi.txt"
    assert set(response["stats"]["keyword_terms"]) >= {"antenna", "wireless"}


def test_decompose_and_step_back(api, docs, llm):
    llm({"sub_questions": ["X200 router costs dollars", "hardware warranty lasts years"],
         "step_back": "X200 router specifications"})
    response = api.retrieve(docs, query="what does the X200 cost and how long is it covered?",
                            top_k=2, query_transform={"kinds": ["decompose", "step_back"]})
    kinds = [q["kind"] for q in response["query_transform"]["queries"]]
    assert kinds == ["original", "step_back", "decompose", "decompose"]
    assert set(files(response)) == {"price.txt", "warranty.txt"}


def test_rerank_uses_the_rewritten_query(api, docs, llm):
    llm({"rewritten": "X200 router price", "variants": ["router cost"]})
    reranker = make_fake_reranker()
    api.env.app.state.reranker_client = reranker
    response = api.retrieve(docs, query="and its price?", top_k=1, rerank=True,
                            diversity=0.3,
                            query_transform={"kinds": ["rewrite", "multi_query"],
                                             "variants": 1})
    assert reranker.calls[0][0] == "X200 router price"
    assert files(response) == ["price.txt"]
    assert response["results"][0]["retrieval_rank"] is not None


def test_errors_and_fallback(api, docs, llm):
    body = {"query": "pin button", "query_transform": {"kinds": ["multi_query"]}}
    api.retrieve(docs, expect=409, **body)  # no LLM configured

    llm(LLMError("the model is down"))
    api.retrieve(docs, expect=502, **body)

    response = api.retrieve(docs, query="pin button", top_k=1,
                            query_transform={"kinds": ["multi_query"], "fallback": True})
    assert files(response) == ["reset.txt"]
    assert "the model is down" in response["query_transform"]["error"]
    assert [q["kind"] for q in response["query_transform"]["queries"]] == ["original"]
    assert any("Query transformation failed" in w for w in response["warnings"])

    api.retrieve(docs, expect=422, query="pin button", mode="keyword",
                 query_transform={"kinds": ["hyde"]})


def test_multi_project_retrieve(api, docs, llm):
    llm({"variants": ["restore factory defaults"]})
    other = api.create_project("other")["project_id"]
    response = api.client.post(f"{V1}/retrieve", json={
        "project_ids": [docs, other], "query": "wipe device", "top_k": 1,
        "query_transform": {"kinds": ["multi_query"], "variants": 1}})
    assert response.status_code == 200, response.text
    assert files(response.json()) == ["reset.txt"]


def test_evaluate_with_a_transform(api, docs, llm):
    llm({"variants": ["restore factory defaults"]})
    document_id = next(d["document_id"] for d in api.documents(docs)["documents"]
                       if d["file_name"] == "reset.txt")
    response = api.client.post(f"{V1}/projects/{docs}/evaluate", json={
        "questions": [{"query": "wipe my device", "relevant": [{"document_id": document_id}]}],
        "top_k": 1,
        "configs": [{"name": "plain", "options": {}},
                    {"name": "mq", "options": {"query_transform": {"kinds": ["multi_query"],
                                                                   "variants": 1}}}]})
    assert response.status_code == 200, response.text
    reports = {r["name"]: r for r in response.json()["configs"]}
    assert reports["mq"]["metrics"]["hit_rate"] == 1.0
    assert reports["mq"]["llm_tokens"] == {"input": 10, "output": 5}
    assert reports["plain"].get("llm_tokens") is None
