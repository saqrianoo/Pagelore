"""Small-to-big retrieval: documents chunked with parent_chunk_size store
parent chunks, and searches return the parent of each matching chunk."""
import pytest

FRUITS = ["apples", "bananas", "cherries", "dates", "elderberries", "figs", "grapes",
          "honeydew", "kiwis", "lemons", "mangoes", "nectarines"]
TEXT = "\n\n".join(f"Paragraph {i} is about {fruit} and nothing else." for i, fruit in
                   enumerate(FRUITS))
CHUNKING = {"strategy": "recursive", "chunk_size": 60, "chunk_overlap": 0,
            "parent_chunk_size": 200}


@pytest.fixture
def fruit(api):
    pid = api.create_project("parents")["project_id"]
    document = api.upload_one(pid, raw=("fruit.txt", TEXT.encode()), **CHUNKING)
    return pid, document["document_id"]


def parents_of(api, pid, document_id):
    response = api.client.get(f"/api/v1/projects/{pid}/documents/{document_id}/parents",
                              params={"page_size": 200})
    assert response.status_code == 200, response.text
    return response.json()


def test_upload_stores_parents(api, fruit):
    pid, document_id = fruit
    chunks = api.chunks(pid, document_id)
    listing = parents_of(api, pid, document_id)
    parents = listing["parents"]
    assert 1 < listing["total"] < len(chunks) and len(parents) == listing["total"]
    assert [p["parent_index"] for p in parents] == list(range(len(parents)))

    by_id = {p["parent_id"]: p for p in parents}
    for chunk in chunks:
        parent = by_id[chunk["parent_id"]]
        meta = parent["parent_metadata"]
        assert meta["chunk_start"] <= chunk["chunk_index"] <= meta["chunk_end"]
        assert chunk["chunk_text"] in parent["parent_text"]
    # Parents are spans of the document text, together covering all of it.
    assert all(p["parent_text"] in TEXT and len(p["parent_text"]) <= 200 for p in parents)
    assert parents[0]["parent_text"].startswith("Paragraph 0")
    assert parents[-1]["parent_text"].endswith("nectarines and nothing else.")

    document = api.client.get(f"/api/v1/projects/{pid}/documents/{document_id}").json()
    assert document["chunking"]["parent_chunk_size"] == 200
    assert document["chunk_count"] == len(chunks)  # the searched chunks


@pytest.mark.parametrize("mode", ["vector", "keyword", "hybrid"])
def test_search_returns_the_parent(api, fruit, mode):
    pid, document_id = fruit
    response = api.retrieve(pid, query="kiwis", mode=mode, top_k=1)
    (top,) = response["results"]
    assert top["parent_id"] is not None and "kiwis" in top["text"]
    assert len(top["text"]) > len(top["matches"][0]["text"])
    assert top["metadata"]["chunk_start"] <= top["chunk_index"] <= top["metadata"]["chunk_end"]
    best = top["matches"][0]
    assert best["chunk_id"] == top["chunk_id"] and "kiwis" in best["text"]
    assert top["citation"] == "fruit.txt"


def test_chunks_of_one_parent_are_one_result(api, fruit):
    pid, document_id = fruit
    first = parents_of(api, pid, document_id)["parents"][0]
    words = [f for f in FRUITS if f in first["parent_text"]]
    assert len(words) >= 2
    response = api.retrieve(pid, query=" ".join(words), mode="keyword", top_k=5)
    results = response["results"]
    assert [r["parent_id"] for r in results].count(first["parent_id"]) == 1
    top = results[0]
    assert top["parent_id"] == first["parent_id"] and top["text"] == first["parent_text"]
    assert len(top["matches"]) == len(words)
    assert [m["score"] for m in top["matches"]] == \
        sorted((m["score"] for m in top["matches"]), reverse=True)
    assert response["stats"]["parent_merged"] == len(words) - 1


def test_return_parents_false_returns_the_chunks(api, fruit):
    pid, _ = fruit
    response = api.retrieve(pid, query="kiwis", mode="keyword", top_k=1, return_parents=False)
    (top,) = response["results"]
    assert "parent_id" not in top or top["parent_id"] is None
    assert top["text"] == "Paragraph 8 is about kiwis and nothing else."
    assert "parent_merged" not in response["stats"] or response["stats"]["parent_merged"] is None


def test_neighbors_extend_the_parent(api, fruit):
    pid, document_id = fruit
    chunk_total = len(api.chunks(pid, document_id))
    response = api.retrieve(pid, query="kiwis", mode="keyword", top_k=1, neighbors=1)
    (top,) = response["results"]
    meta = top["metadata"]
    assert top["context_chunks"] == [max(0, meta["chunk_start"] - 1),
                                     min(chunk_total - 1, meta["chunk_end"] + 1)]
    assert top["text"] in top["context"] and len(top["context"]) > len(top["text"])


def test_the_reranker_scores_parents(api, fruit, make_reranker):
    pid, _ = fruit
    reranker = make_reranker()
    api.env.app.state.reranker_client = reranker
    response = api.retrieve(pid, query="kiwis", mode="keyword", top_k=1, rerank=True)
    (top,) = response["results"]
    # Under the document's title.
    assert reranker.calls[0][1][0].endswith("\n\n" + top["text"]) and top["parent_id"] is not None
    assert top["matches"][0]["score"] == top["retrieval_score"]


def test_reprocessing_without_parents_drops_them(api, fruit):
    pid, document_id = fruit
    response = api.client.post(f"/api/v1/projects/{pid}/documents/{document_id}/process",
                               json={"chunking": {**CHUNKING, "parent_chunk_size": 0}})
    assert response.status_code == 200, response.text
    assert parents_of(api, pid, document_id)["total"] == 0
    assert all(c["parent_id"] is None for c in api.chunks(pid, document_id))
    (top,) = api.retrieve(pid, query="kiwis", mode="keyword", top_k=1)["results"]
    assert top["text"] == "Paragraph 8 is about kiwis and nothing else."


def test_deleting_the_document_deletes_its_parents(api, fruit):
    pid, document_id = fruit
    response = api.client.delete(f"/api/v1/projects/{pid}/documents/{document_id}")
    assert response.status_code == 204, response.text
    assert api.sql("select count(*) from parent_chunks") == 0


def test_preview_shows_parents(api, fruit):
    pid, document_id = fruit
    response = api.client.post(f"/api/v1/projects/{pid}/documents/{document_id}/preview",
                               json={"chunking": CHUNKING, "limit": 50})
    assert response.status_code == 200, response.text
    preview = response.json()
    stored = parents_of(api, pid, document_id)
    assert preview["parent_count"] == stored["total"]
    assert [p["parent_text"] for p in preview["parents"]] == \
        [p["parent_text"] for p in stored["parents"]]
    assert all(c["parent_index"] is not None for c in preview["chunks"])

    plain = api.client.post(f"/api/v1/projects/{pid}/documents/{document_id}/preview",
                            json={"chunking": {**CHUNKING, "parent_chunk_size": 0}}).json()
    assert plain.get("parent_count") is None and plain.get("parents") is None


def test_bad_parent_size_is_rejected(api):
    pid = api.create_project("bad")["project_id"]
    api.upload(pid, raw=[("x.txt", b"some text")], expect=422,
               chunk_size=500, parent_chunk_size=300)
