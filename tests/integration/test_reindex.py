"""Index state and re-indexing after the embedding model or vector DB changes."""
import pytest

from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider


@pytest.fixture
def migrate(api):
    """A project with three indexed documents (one with its own chunking)."""
    project = api.create_project("migrate")
    pid = project["project_id"]
    assert api.upload(pid, ["notes.txt", "semi.csv"])["counts"] == {"indexed": 2}
    guide = api.upload_one(pid, "guide.md", strategy="paragraph", chunk_size=300)
    project["guide_id"] = guide["document_id"]
    return project


def test_up_to_date_index_needs_nothing(api, migrate):
    pid = migrate["project_id"]
    state = api.index(pid)
    assert state["problem"] is None and not state["needs_reindex"]
    assert state["documents"]["indexed"] == 3 and state["documents"]["stale"] == 0
    assert all(d["stale"] is False for d in api.documents(pid)["documents"])
    result = api.reindex(pid)
    assert (result["targets"], result["collection"], result["processing"]) == (0, "kept", "none")


def test_embedding_model_change(api, migrate, make_embedder):
    pid, collection = migrate["project_id"], migrate["collection_name"]
    api.env.app.state.embedding_client = make_embedder("hash-v2")

    state = api.index(pid)
    assert state["problem"] == "model_mismatch" and state["documents"]["stale"] == 3
    assert api.documents(pid, stale="true")["total"] == 3
    assert api.documents(pid, stale="false")["total"] == 0
    failed = api.upload(pid, ["people.tsv"])["results"][0]
    assert failed["status"] == "failed" and "hash-v2" in failed["message"]
    assert api.client.post(f"/api/v1/vectordb/collections/{collection}/search",
                           json={"text": "x"}).status_code == 409
    api.reindex(pid, expect=422, chunking={"chunk_size": 5})

    result = api.reindex(pid)
    assert result["collection"] == "recreated" and result["targets"] == 4
    assert result["counts"] == {"indexed": 4} and not result["index"]["needs_reindex"]
    assert api.chunk_count(pid) == api.vector_count(collection)
    guide = api.client.get(f"/api/v1/projects/{pid}/documents/{migrate['guide_id']}").json()
    assert guide["chunking"]["strategy"] == "paragraph" and guide["chunking"]["chunk_size"] == 300

    # all=true re-chunks every document with the new options.
    result = api.reindex(pid, all=True, chunking={"strategy": "fixed", "chunk_size": 200})
    assert result["collection"] == "kept" and result["counts"] == {"indexed": 4}
    guide = api.client.get(f"/api/v1/projects/{pid}/documents/{migrate['guide_id']}").json()
    assert guide["chunking"]["strategy"] == "fixed"


def test_collection_recreated_through_the_vectordb_api(api, migrate):
    pid, collection = migrate["project_id"], migrate["collection_name"]
    response = api.client.post("/api/v1/vectordb/collections",
                               json={"collection_name": collection, "do_reset": True})
    assert response.status_code == 201
    state = api.index(pid)
    assert state["problem"] is None and state["documents"]["stale"] == 3
    result = api.reindex(pid)
    assert result["collection"] == "kept" and result["targets"] == 3
    assert api.chunk_count(pid) == api.vector_count(collection)


def test_vector_db_backend_change(api, migrate, monkeypatch):
    pid, collection = migrate["project_id"], migrate["collection_name"]
    first = api.env.app.state.vectordb_client
    other = QdrantDBProvider(distance_method="cosine", db_path=str(api.env.tmp_path / "qdrant2"))
    other.connect()
    try:
        # Another backend: its registry rows and an empty store.
        api.env.app.state.vectordb_client = other
        monkeypatch.setenv("VECTOR_DB_BACKEND", "LANCEDB")
        state = api.index(pid)
        assert state["problem"] == "missing" and state["documents"]["stale"] == 3
        result = api.reindex(pid, background=True)
        assert (result["processing"], result["collection"], result["targets"]) == \
            ("background", "created", 3)
        assert api.index(pid)["needs_reindex"]  # queued, not run yet
        job = api.run_job(pid, result["job_id"])
        assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 3}, job
        assert not api.index(pid)["needs_reindex"]
        assert api.chunk_count(pid) == api.vector_count(collection)

        # Back to the first: its vectors are there, but the documents now
        # point at the other backend's collection.
        monkeypatch.setenv("VECTOR_DB_BACKEND", "QDRANT")
        api.env.app.state.vectordb_client = first
        state = api.index(pid)
        assert state["problem"] is None and state["documents"]["stale"] == 3
        assert not api.reindex(pid)["index"]["needs_reindex"]

        # Another server of the same backend: collection gone, registry row kept.
        monkeypatch.setenv("VECTOR_DB_BACKEND", "LANCEDB")
        api.env.app.state.vectordb_client = other
        other.delete_collection(collection)
        assert api.index(pid)["problem"] == "missing"
        result = api.reindex(pid)
        assert result["collection"] == "created" and result["counts"] == {"indexed": 3}
    finally:
        api.env.app.state.vectordb_client = first
        other.disconnect()


def test_shared_collection_needs_recreate_shared(api, make_embedder):
    s1 = api.create_project("s1", collection_name="mig_shared")
    s2 = api.create_project("s2", collection_name="mig_shared")
    for project in (s1, s2):
        api.upload(project["project_id"], ["notes.txt"])
    api.env.app.state.embedding_client = make_embedder("hash-v3")

    response = api.client.post(f"/api/v1/projects/{s1['project_id']}/reindex", json={})
    assert response.status_code == 409 and "recreate_shared" in response.text
    assert api.reindex(s1["project_id"], recreate_shared=True)["collection"] == "recreated"
    state = api.index(s2["project_id"])
    assert state["problem"] is None and state["documents"]["stale"] == 1
    result = api.reindex(s2["project_id"])
    assert result["collection"] == "kept" and result["counts"] == {"indexed": 1}


def test_unknown_project(api):
    assert api.client.get("/api/v1/projects/999999/index").status_code == 404
    assert api.client.post("/api/v1/projects/999999/reindex", json={}).status_code == 404
