"""POST /projects/{id}/retrieve and POST /retrieve."""
import pytest

from sqlalchemy import text

from fakes import hash_vector

LONG_TEXT = " ".join(
    f"Sentence {i} talks about topic {word} and retrieval pipelines."
    for i, word in enumerate(["apples", "bananas", "cherries", "dates", "elderberries", "figs",
                              "grapes", "honeydew", "kiwis", "lemons", "mangoes", "nectarines"]))
DUPLICATE = "Vector databases store embeddings for similarity search."


@pytest.fixture
def corpus(api):
    project = api.create_project("corpus")
    pid = project["project_id"]
    ids = {
        "pdf": api.upload_one(pid, "paper.pdf", strategy="page")["document_id"],
        "notes": api.upload_one(pid, "notes.txt")["document_id"],
        "guide": api.upload_one(pid, "guide.md")["document_id"],
        "long": api.upload_one(pid, raw=("long.txt", LONG_TEXT.encode()), strategy="recursive",
                               chunk_size=120, chunk_overlap=40)["document_id"],
        "dup1": api.upload_one(pid, raw=("dup1.txt", DUPLICATE.encode()))["document_id"],
        "dup2": api.upload_one(pid, raw=("dup2.txt", (DUPLICATE + "\n\n").encode()))["document_id"],
    }
    project["ids"] = ids
    return project


def ranked_ok(response):
    results = response["results"]
    assert [r["rank"] for r in results] == list(range(1, len(results) + 1))
    scores = [r["score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    return results


def test_results_have_text_score_and_citation(api, corpus):
    response = api.retrieve(corpus["project_id"], query="page two embeddings vector search",
                            top_k=5)
    results = ranked_ok(response)
    assert len(results) == 5 and response["warnings"] == []
    top = results[0]
    assert top["file_name"] == "paper.pdf" and top["citation"] == "paper.pdf, page 2"
    assert top["text"].startswith("Page two") and top["metadata"]["page_start"] == 2
    assert top["project_id"] == corpus["project_id"] and "context" not in top

    summaries = {d["document_id"]: d for d in response["documents"]}
    assert sum(d["hits"] for d in summaries.values()) == len(results)
    assert summaries[corpus["ids"]["pdf"]]["best_score"] == pytest.approx(top["score"])
    assert summaries[corpus["ids"]["pdf"]]["file_extension"].lstrip(".") == "pdf"
    stats = response["stats"]
    assert stats["candidates"] >= len(results) and stats["took_ms"] >= 0


def test_query_vector(api, corpus):
    pid = corpus["project_id"]
    by_text = api.retrieve(pid, query="retrieval pipelines")
    by_vector = api.retrieve(pid, vector=hash_vector("retrieval pipelines"))
    assert [r["chunk_id"] for r in by_vector["results"]] == \
        [r["chunk_id"] for r in by_text["results"]]
    assert "query" not in by_vector
    api.retrieve(pid, expect=400, vector=[0.1, 0.2])
    api.retrieve(pid, expect=422)
    api.retrieve(pid, expect=422, query="x", vector=[0.1])


def test_document_filters(api, corpus):
    pid, ids = corpus["project_id"], corpus["ids"]
    only = api.retrieve(pid, query="paragraph", filters={"document_ids": [ids["notes"]]})
    assert only["results"] and {r["document_id"] for r in only["results"]} == {ids["notes"]}

    excluded = api.retrieve(pid, query="page", top_k=20,
                            filters={"exclude_document_ids": [ids["pdf"]]})
    assert ids["pdf"] not in {r["document_id"] for r in excluded["results"]}

    pdfs = api.retrieve(pid, query="page", top_k=20, filters={"file_extensions": [".PDF"]})
    assert len(pdfs["results"]) == 3 and {r["file_name"] for r in pdfs["results"]} == {"paper.pdf"}

    calls = len(api.env.embedder.calls)
    old = api.retrieve(pid, query="page", filters={"created_before": "2000-01-01T00:00:00Z"})
    assert old["results"] == [] and old["documents"] == []
    assert len(api.env.embedder.calls) == calls  # nothing embedded for an empty filter
    assert api.retrieve(pid, query="page", filters={
        "created_after": "2000-01-01T00:00:00Z"})["results"]


def test_page_filter(api, corpus):
    response = api.retrieve(corpus["project_id"], query="page", top_k=20,
                            filters={"page_from": 2, "page_to": 3})
    pages = sorted(r["metadata"]["page_start"] for r in response["results"])
    assert pages == [2, 3]
    assert response["stats"]["filtered"] > 0


def test_score_threshold(api, corpus):
    pid = corpus["project_id"]
    everything = api.retrieve(pid, query="page two embeddings vector search", top_k=10)
    threshold = everything["results"][2]["score"] + 1e-6
    some = api.retrieve(pid, query="page two embeddings vector search", top_k=10,
                        score_threshold=threshold)
    assert 0 < len(some["results"]) <= 2
    assert all(r["score"] >= threshold for r in some["results"])
    assert some["stats"]["below_threshold"] > 0


def test_duplicates_are_dropped(api, corpus):
    pid, ids = corpus["project_id"], corpus["ids"]
    query = "vector databases store embeddings for similarity search"
    deduped = api.retrieve(pid, query=query, top_k=3)
    found = [r["document_id"] for r in deduped["results"]]
    assert (ids["dup1"] in found) != (ids["dup2"] in found)
    assert deduped["stats"]["duplicate"] == 1
    kept = api.retrieve(pid, query=query, top_k=3, dedupe=False)
    assert {ids["dup1"], ids["dup2"]} <= {r["document_id"] for r in kept["results"]}


def test_max_per_document_and_diversity(api, corpus):
    pid = corpus["project_id"]
    capped = api.retrieve(pid, query="sentence topic retrieval pipelines", top_k=5,
                          max_per_document=1)
    documents = [r["document_id"] for r in capped["results"]]
    assert len(documents) == len(set(documents)) > 1

    plain = api.retrieve(pid, query="sentence topic retrieval pipelines", top_k=4)
    diverse = api.retrieve(pid, query="sentence topic retrieval pipelines", top_k=4,
                           diversity=0.9)
    assert diverse["warnings"] == [] and len(diverse["results"]) == 4
    assert diverse["results"][0]["chunk_id"] == plain["results"][0]["chunk_id"]
    assert [r["rank"] for r in diverse["results"]] == [1, 2, 3, 4]
    assert len({r["document_id"] for r in diverse["results"]}) >= \
        len({r["document_id"] for r in plain["results"]})


def neighbors_of(api, pid, document_id, index, neighbors=1):
    chunks = {c["chunk_index"]: c for c in api.chunks(pid, document_id)}
    response = api.retrieve(pid, query=chunks[index]["chunk_text"], top_k=1,
                            neighbors=neighbors, filters={"document_ids": [document_id]})
    return chunks, response["results"][0]


def test_neighbors_fill_the_text_between_chunks(api, corpus):
    # Recursive splits at sentence ends: no overlap, a space between chunks.
    pid, long_id = corpus["project_id"], corpus["ids"]["long"]
    chunks, result = neighbors_of(api, pid, long_id, 2)
    assert len(chunks) >= 5
    assert result["chunk_index"] == 2 and result["context_chunks"] == [1, 3]
    start, end = chunks[1]["chunk_metadata"]["char_start"], chunks[3]["chunk_metadata"]["char_end"]
    assert result["context"] == LONG_TEXT[start:end]
    assert "\n" not in result["context"]

    chunks, first = neighbors_of(api, pid, long_id, 0, neighbors=2)
    assert first["chunk_index"] == 0 and first["context_chunks"] == [0, 2]


def test_neighbors_keep_overlaps_once(api, corpus):
    pid = corpus["project_id"]
    text = LONG_TEXT + " The end."
    document = api.upload_one(pid, raw=("fixed.txt", text.encode()), strategy="fixed",
                              chunk_size=120, chunk_overlap=40)
    chunks, result = neighbors_of(api, pid, document["document_id"], 2)
    assert result["context_chunks"] == [1, 3]
    window = [chunks[i]["chunk_text"] for i in (1, 2, 3)]
    assert all(part in result["context"] for part in window)
    assert len(result["context"]) < sum(len(part) for part in window)
    start, end = chunks[1]["chunk_metadata"]["char_start"], chunks[3]["chunk_metadata"]["char_end"]
    assert result["context"] == text[start:end]


def test_multi_project_retrieve(api, corpus):
    other = api.create_project("other")
    api.upload_one(other["project_id"], raw=("cats.txt", b"Cats sleep most of the day."))
    project_ids = [corpus["project_id"], other["project_id"]]
    response = api.client.post("/api/v1/retrieve", json={"project_ids": project_ids,
                                                         "query": "cats sleep page", "top_k": 5})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project_ids"] == project_ids
    assert {r["project_id"] for r in body["results"]} == set(project_ids)
    assert body["results"][0]["file_name"] == "cats.txt"
    ranked_ok(body)

    missing = api.client.post("/api/v1/retrieve", json={"project_ids": [corpus["project_id"],
                                                                        999999], "query": "x"})
    assert missing.status_code == 404


def test_projects_sharing_a_collection_stay_separate(api):
    a = api.create_project("a", collection_name="shared_retrieval")
    b = api.create_project("b", collection_name="shared_retrieval")
    api.upload_one(a["project_id"], raw=("a.txt", b"Shared words about rivers."))
    api.upload_one(b["project_id"], raw=("b.txt", b"Shared words about mountains."))
    response = api.retrieve(a["project_id"], query="shared words", top_k=10)
    assert [r["file_name"] for r in response["results"]] == ["a.txt"]
    both = api.client.post("/api/v1/retrieve", json={
        "project_ids": [a["project_id"], b["project_id"]], "query": "shared words"}).json()
    assert {r["file_name"] for r in both["results"]} == {"a.txt", "b.txt"}


def test_index_not_usable_is_409(api, corpus, make_embedder):
    pid = corpus["project_id"]
    api.env.app.state.embedding_client = make_embedder("hash-v2")
    response = api.client.post(f"/api/v1/projects/{pid}/retrieve", json={"query": "page"})
    assert response.status_code == 409
    assert "hash-v2" in response.json()["detail"] and "reindex" in response.json()["detail"]
    api.reindex(pid)
    assert api.retrieve(pid, query="page")["results"]


def test_stale_documents_warn(api, corpus):
    response = api.client.post("/api/v1/vectordb/collections", json={
        "collection_name": corpus["collection_name"], "do_reset": True})
    assert response.status_code == 201
    result = api.retrieve(corpus["project_id"], query="page")
    assert result["results"] == []
    assert len(result["warnings"]) == 1 and "reindex" in result["warnings"][0]


def test_vectors_without_a_chunk_row_are_skipped(api, corpus):
    pid = corpus["project_id"]
    before = api.retrieve(pid, query="page two embeddings vector search", top_k=3)
    gone = before["results"][0]["chunk_id"]
    with api.env.engine.begin() as connection:
        connection.execute(text("delete from chunks where chunk_id = :c"), {"c": gone})
    after = api.retrieve(pid, query="page two embeddings vector search", top_k=3)
    assert gone not in [r["chunk_id"] for r in after["results"]]
    assert after["stats"]["missing_chunk"] == 1 and len(after["results"]) == 3


def test_unknown_project_is_404(api):
    assert api.client.post("/api/v1/projects/999999/retrieve",
                           json={"query": "x"}).status_code == 404
