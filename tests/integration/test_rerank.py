"""Reranking retrieved candidates with the configured reranker (a fake one
here: scores are word overlap, or a scorer the test gives)."""
import pytest

DOCS = {
    "apple.txt": "Apple pie with cinnamon is a classic dessert.",
    "banana.txt": "Banana bread is sweet and soft.",
    "cherry.txt": "Cherry tart needs a crisp crust.",
    "fruit.txt": "Fruit salad mixes apple, banana and cherry pieces.",
    "engine.txt": "The engine needs fresh oil every season.",
}


@pytest.fixture
def fruit(api):
    project = api.create_project("fruit")
    pid = project["project_id"]
    for name, text in DOCS.items():
        api.upload_one(pid, raw=(name, text.encode()))
    return pid


def favour(file_word):
    """A scorer that ranks the text containing ``file_word`` first."""
    return lambda query, text: 0.9 if file_word in text.lower() else 0.1


def files(response):
    return [r["file_name"] for r in response["results"]]


@pytest.mark.parametrize("mode", ["vector", "keyword", "hybrid"])
def test_rerank_reorders_by_the_reranker(api, fruit, make_reranker, mode):
    reranker = make_reranker(favour("engine"))
    api.env.app.state.reranker_client = reranker
    plain = api.retrieve(fruit, query="apple engine", mode=mode, top_k=5)
    assert "reranker" not in plain and "reranked" not in plain["stats"]

    response = api.retrieve(fruit, query="apple engine", mode=mode, top_k=5, rerank=True)
    assert response["reranker"] == {"provider": "OPENAI_COMPATIBLE", "model": "fake-reranker"}
    top = response["results"][0]
    assert top["file_name"] == "engine.txt" and top["score"] == pytest.approx(0.9)
    assert top["retrieval_rank"] == files(plain).index("engine.txt") + 1
    assert top["retrieval_score"] == pytest.approx(plain["results"][top["retrieval_rank"] - 1]
                                                   ["score"])
    assert [r["rank"] for r in response["results"]] == list(range(1, len(files(response)) + 1))
    scores = [r["score"] for r in response["results"]]
    assert scores == sorted(scores, reverse=True)
    stats = response["stats"]
    assert stats["reranked"] == len(reranker.calls[0][1]) and stats["rerank_ms"] >= 0
    assert reranker.calls[0][0] == "apple engine"


def test_rerank_candidates_limits_the_pool(api, fruit, make_reranker):
    reranker = make_reranker()
    api.env.app.state.reranker_client = reranker
    response = api.retrieve(fruit, query="apple banana cherry", top_k=2, rerank=True,
                            rerank_candidates=3)
    assert response["stats"]["reranked"] == 3 and len(reranker.calls[0][1]) == 3
    assert len(response["results"]) == 2
    assert all(r["retrieval_rank"] <= 3 for r in response["results"])


def test_the_reranker_reads_the_title(api, fruit, make_reranker):
    reranker = make_reranker()
    api.env.app.state.reranker_client = reranker
    api.retrieve(fruit, query="engine", mode="keyword", rerank=True)
    assert reranker.calls[0][1] == ["engine\n\n" + DOCS["engine.txt"]]


def test_rerank_neighbors(api, make_reranker):
    pid = api.create_project("long", chunking={"strategy": "recursive", "chunk_size": 60,
                                               "chunk_overlap": 0})["project_id"]
    text = "\n\n".join(f"Part {word} of the long report has its own text." for word in
                       ("one", "two", "three", "four", "five"))
    api.upload_one(pid, raw=("report.txt", text.encode()))
    reranker = make_reranker()
    api.env.app.state.reranker_client = reranker
    options = dict(query="three", mode="keyword", rerank=True)
    plain = api.retrieve(pid, **options)
    wide = api.retrieve(pid, **options, rerank_neighbors=1)
    parts = text.split("\n\n")
    assert reranker.calls[0][1] == ["report\n\n" + parts[2]]
    assert reranker.calls[1][1] == ["report\n\n" + "\n\n".join(parts[1:4])]
    # Only the reranker reads the neighbours.
    assert [r["text"] for r in wide["results"]] == [r["text"] for r in plain["results"]]
    assert "context" not in wide["results"][0]
    api.retrieve(pid, query="three", rerank=False, rerank_neighbors=1, expect=422)


def test_rerank_threshold(api, fruit, make_reranker):
    api.env.app.state.reranker_client = make_reranker(favour("banana"))
    response = api.retrieve(fruit, query="banana", top_k=5, rerank=True, rerank_threshold=0.5)
    assert set(files(response)) == {"banana.txt", "fruit.txt"}
    assert response["stats"]["below_rerank_threshold"] == response["stats"]["reranked"] - 2


def test_not_configured(api, fruit):
    response = api.retrieve(fruit, expect=409, query="apple", rerank=True)
    assert "RERANKER_PROVIDER" in response["detail"]
    # Off by default: no reranker needed.
    assert "reranker" not in api.retrieve(fruit, query="apple")


def test_rerank_by_default(api, fruit, make_reranker):
    state = api.env.app.state
    state.reranker_client = make_reranker(favour("engine"))
    state.rerank_by_default = True
    response = api.retrieve(fruit, query="apple")
    assert "reranker" in response and files(response)[0] == "engine.txt"
    assert "reranker" not in api.retrieve(fruit, query="apple", rerank=False)

    # A query vector has no text to rerank against: skipped with a warning.
    vector = api.env.embedder.embed_query("apple")
    response = api.retrieve(fruit, vector=vector)
    assert "reranker" not in response
    assert response["warnings"] == ["Not reranked: the request has a query vector but no "
                                     "text query."]


def test_rerank_with_diversity(api, fruit, make_reranker):
    api.env.app.state.reranker_client = make_reranker()
    for mode in ("vector", "hybrid"):
        response = api.retrieve(fruit, query="apple banana cherry", mode=mode, top_k=3,
                                rerank=True, diversity=0.7)
        assert response["reranker"] is not None
        assert len(files(response)) == 3 and len(set(files(response))) == 3
        assert files(response)[0] == "fruit.txt"  # the only text with all three words


def test_reranker_failure_is_502(api, fruit, make_reranker):
    api.env.app.state.reranker_client = make_reranker(lambda query, text: 1 / 0)
    response = api.retrieve(fruit, expect=502, query="apple", rerank=True)
    assert response["detail"] == "The reranker failed; see the server logs."


def test_rerank_endpoint(api, make_reranker):
    api.env.app.state.reranker_client = make_reranker()
    response = api.client.post("/api/v1/rerank", json={
        "query": "banana bread", "documents": list(DOCS.values()), "top_n": 2})
    assert response.status_code == 200, response.text
    assert [r["index"] for r in response.json()["results"]] == [1, 3]
