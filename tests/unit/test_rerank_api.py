"""POST /api/v1/rerank and GET /api/v1/rerank/model with a fake reranker
(no database: the rerank endpoint does not use one)."""
import pytest
from fastapi.testclient import TestClient

from fakes import make_fake_reranker


@pytest.fixture
def app():
    import main

    app = main.app
    saved = getattr(app.state, "reranker_client", None)
    app.state.reranker_client = None
    try:
        yield app
    finally:
        app.state.reranker_client = saved


@pytest.fixture
def client(app):
    return TestClient(app)  # no `with`: the lifespan (databases) does not run


DOCUMENTS = ["Cats sleep a lot.", "Dogs bark at the mail carrier.", "Cats and dogs can be friends."]


def test_not_configured(client):
    response = client.post("/api/v1/rerank", json={"query": "cats", "documents": ["a"]})
    assert response.status_code == 409 and "RERANKER_PROVIDER" in response.json()["detail"]
    assert client.get("/api/v1/rerank/model").status_code == 409


def test_rerank(app, client):
    app.state.reranker_client = make_fake_reranker()
    response = client.post("/api/v1/rerank", json={"query": "cats dogs", "documents": DOCUMENTS})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "OPENAI_COMPATIBLE" and body["model"] == "fake-reranker"
    assert [r["index"] for r in body["results"]] == [2, 0, 1]
    assert [r["score"] for r in body["results"]] == [1.0, 0.5, 0.5]
    assert all("document" not in r for r in body["results"])

    top = client.post("/api/v1/rerank", json={"query": "cats dogs", "documents": DOCUMENTS,
                                              "top_n": 1, "return_documents": True}).json()
    assert top["results"] == [{"index": 2, "score": 1.0, "document": DOCUMENTS[2]}]


def test_model_info(app, client):
    app.state.reranker_client = make_fake_reranker(batch_size=8)
    assert client.get("/api/v1/rerank/model").json() == {
        "provider": "OPENAI_COMPATIBLE", "model": "fake-reranker", "batch_size": 8}


@pytest.mark.parametrize("body", [
    {"query": "cats", "documents": []},
    {"query": "  ", "documents": ["a"]},
    {"query": "cats", "documents": ["a", " "]},
    {"query": "cats", "documents": ["a"], "top_n": 0},
    {"query": "cats"},
])
def test_invalid_requests(app, client, body):
    app.state.reranker_client = make_fake_reranker()
    assert client.post("/api/v1/rerank", json=body).status_code == 422


def test_reranker_failure_is_502(app, client):
    app.state.reranker_client = make_fake_reranker(lambda q, d: 1 / 0)
    response = client.post("/api/v1/rerank", json={"query": "cats", "documents": DOCUMENTS})
    assert response.status_code == 502
    assert response.json()["detail"] == "The reranker failed; see the server logs."
