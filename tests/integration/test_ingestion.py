"""Projects, uploads, chunking and the Postgres <-> vector DB consistency."""
import io
import os
import zipfile

ALL_FILES = ["notes.txt", "guide.md", "people.csv", "records.json", "paper.pdf",
             "bundle.zip", "bundle.tar.gz"]


def test_project_validation(api):
    project = api.create_project("demo", chunking={"chunk_size": 400})
    assert project["chunking"] == {"chunk_size": 400}
    assert api.env.vectordb.is_collection_existed(project["collection_name"])
    api.create_project("demo", expect=409)
    api.create_project("bad", expect=422, chunking={"chunk_size": 5})
    api.create_project("bad2", expect=422, chunking={"chunk_size": 100, "chunk_overlap": 150})
    assert api.client.get("/api/v1/projects/999999").status_code == 404
    assert api.client.get("/api/v1/projects/999999/documents").status_code == 404


def test_upload_indexes_every_file_and_counts_match(api):
    project = api.create_project("demo", chunking={"chunk_size": 400})
    pid = project["project_id"]
    upload = api.upload(pid, ALL_FILES)
    statuses = {r["file_name"]: r["status"] for r in upload["results"]}

    # Archives are expanded: path traversal rejected, macOS junk skipped, and
    # the same file inside an archive is a duplicate of the uploaded one.
    assert statuses["bundle.zip/data/people.csv"] == "duplicate"
    assert statuses["bundle.zip/docs/notes.txt"] == "duplicate"
    assert statuses["bundle.tar.gz/guide.md"] == "duplicate"
    assert [s for n, s in statuses.items() if "evil" in n] == ["rejected"]
    assert not any("__MACOSX" in name for name in statuses)
    assert upload["counts"] == {"indexed": 5, "duplicate": 4, "rejected": 1}, statuses

    again = api.upload(pid, ["notes.txt"])
    assert again["results"][0]["status"] == "duplicate"

    total = api.sql("select coalesce(sum(chunk_count), 0) from documents")
    assert api.chunk_count() == total == api.vector_count(project["collection_name"]) > 0

    hits = api.client.post(f"/api/v1/vectordb/collections/{project['collection_name']}/search",
                           json={"text": "page two embeddings", "limit": 3}).json()["results"]
    for hit in hits:
        assert {"chunk_id", "project_id", "document_id", "file_name", "chunk_index",
                "text"} <= set(hit["payload"])


def test_pdf_pages_and_char_offsets(api):
    pid = api.create_project("demo")["project_id"]
    pdf = api.upload_one(pid, "paper.pdf", strategy="page")
    chunks = api.chunks(pid, pdf["document_id"])
    assert [(c["chunk_metadata"]["page_start"], c["chunk_metadata"]["page_end"])
            for c in chunks] == [(1, 1), (2, 2), (3, 3)]
    assert all("char_start" in c["chunk_metadata"] for c in chunks)
    document = api.client.get(f"/api/v1/projects/{pid}/documents/{pdf['document_id']}",
                              params={"with_sections": True}).json()
    assert len(document["sections"]) == 3
    assert api.client.get(f"/api/v1/projects/{pid}/documents/999999").status_code == 404


def test_reprocess_replaces_vectors_and_keeps_stored_text_clean(api):
    project = api.create_project("demo")
    pid, collection = project["project_id"], project["collection_name"]
    csv_doc = api.upload_one(pid, "people.csv")
    api.upload_one(pid, "notes.txt")
    before = api.vector_count(collection)

    response = api.client.post(
        f"/api/v1/projects/{pid}/documents/{csv_doc['document_id']}/process",
        json={"chunking": {"strategy": "table", "rows_per_chunk": 2, "table_format": "key_value",
                           "contextual_header": True}})
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["chunking"]["resolved_strategy"] == "table"
    assert api.vector_count(collection) == before - csv_doc["chunk_count"] + document["chunk_count"]
    embedded = [t for batch in api.env.embedder.calls[-2:] for t in batch]
    assert any("<document_metadata>" in t for t in embedded)
    first = api.chunks(pid, csv_doc["document_id"])[0]
    assert "<document_metadata>" not in first["chunk_text"]
    assert first["chunk_metadata"]["row_start"] == 1

    # Invalid options leave the index untouched.
    response = api.client.post(
        f"/api/v1/projects/{pid}/documents/{csv_doc['document_id']}/process",
        json={"chunking": {"strategy": "fixed", "chunk_size": 50, "chunk_overlap": 60}})
    assert response.status_code == 422
    kept = api.client.get(f"/api/v1/projects/{pid}/documents/{csv_doc['document_id']}").json()
    assert kept["status"] == "indexed" and kept["chunk_count"] == document["chunk_count"]

    # Reload from the kept file.
    response = api.client.post(
        f"/api/v1/projects/{pid}/documents/{csv_doc['document_id']}/process", json={"reload": True})
    assert response.status_code == 200 and response.json()["status"] == "indexed"


def test_preview_every_strategy(api):
    pid = api.create_project("demo")["project_id"]
    guide = api.upload_one(pid, "guide.md")
    strategies = [s["strategy"] for s in
                  api.client.get("/api/v1/data/file-types").json()["chunking_strategies"]]
    for strategy in strategies:
        if strategy == "token":  # needs the tiktoken encoding file (a download)
            continue
        response = api.client.post(
            f"/api/v1/projects/{pid}/documents/{guide['document_id']}/preview",
            json={"chunking": {"strategy": strategy, "chunk_size": 120, "chunk_overlap": 20},
                  "limit": 2})
        assert response.status_code == 200, f"{strategy}: {response.text}"

    response = api.client.post("/api/v1/data/preview", files={"file": ("x.txt", b"hi")},
                               data={"strategy": "nope"})
    assert response.status_code == 422


def test_background_upload_with_form_options(api):
    pid = api.create_project("demo")["project_id"]
    upload = api.upload(pid, raw=[("extra.md", b"# A\n\nalpha text\n\n## B\n\nbeta text " * 20)],
                        strategy="markdown", chunk_size=200, chunk_overlap=0, background=True)
    assert upload["processing"] == "background" and upload["job_id"]
    document_id = upload["results"][0]["document"]["document_id"]
    document = api.client.get(f"/api/v1/projects/{pid}/documents/{document_id}").json()
    assert document["status"] == "pending"  # queued, not run yet
    job = api.run_job(pid, upload["job_id"])
    assert (job["kind"], job["status"]) == ("upload", "succeeded"), job
    assert job["result"]["counts"] == {"indexed": 1}
    document = api.client.get(f"/api/v1/projects/{pid}/documents/{document_id}").json()
    assert document["status"] == "indexed" and document["job_id"] == upload["job_id"]
    assert document["chunking"]["strategy"] == "markdown"
    assert not any(api.env.jobs_dir.iterdir())  # the staged file is gone


def test_archive_safety_and_size_limits(api):
    pid = api.create_project("demo")["project_id"]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("huge.txt", b"a" * (6 * 1024 * 1024))  # over FILE_MAX_SIZE_MB=5
        z.writestr("ok.txt", b"fine content here")
        z.writestr("../escape.txt", b"nope")
        z.writestr(".hidden/x.txt", b"hidden")
    statuses = {r["file_name"]: r["status"]
                for r in api.upload(pid, raw=[("b.zip", archive.getvalue())])["results"]}
    assert statuses["b.zip/huge.txt"] == "rejected"
    assert statuses["b.zip/ok.txt"] == "indexed"
    assert [s for n, s in statuses.items() if "escape" in n] == ["rejected"]
    assert not any("hidden" in name for name in statuses)

    too_large = api.upload(pid, raw=[("big.txt", b"x" * (6 * 1024 * 1024))])
    assert too_large["results"][0]["status"] == "rejected"
    broken = api.upload(pid, raw=[("broken.zip", b"not a zip")])
    assert broken["results"][0]["status"] == "rejected"


def test_shared_collection_is_dropped_with_its_last_project(api):
    a = api.create_project("shared-a", collection_name="shared_col")
    b = api.create_project("shared-b", collection_name="shared_col")
    for project in (a, b):
        api.upload(project["project_id"], ["notes.txt", "guide.md"])
    before = api.vector_count("shared_col")
    assert api.client.delete(f"/api/v1/projects/{a['project_id']}").status_code == 204
    left = api.vector_count("shared_col")
    assert 0 < left < before
    api.client.delete(f"/api/v1/projects/{b['project_id']}")
    assert not api.env.vectordb.is_collection_existed("shared_col")


def test_delete_document_and_project_cascade(api):
    project = api.create_project("demo")
    pid = project["project_id"]
    pdf = api.upload_one(pid, "paper.pdf")
    api.upload_one(pid, "notes.txt")
    kept_file = os.path.join(api.env.files_dir, str(pid), pdf["file_hash"] + ".pdf")
    assert os.path.exists(kept_file)

    assert api.client.delete(f"/api/v1/projects/{pid}/documents/{pdf['document_id']}"
                             ).status_code == 204
    assert not os.path.exists(kept_file)
    assert api.chunk_count(pid) == api.vector_count(project["collection_name"])

    response = api.client.patch(f"/api/v1/projects/{pid}", json={"chunking": {},
                                                                 "description": "new"})
    assert response.status_code == 200 and response.json()["chunking"] is None
    assert api.client.delete(f"/api/v1/projects/{pid}").status_code == 204
    assert not api.env.vectordb.is_collection_existed(project["collection_name"])
    assert api.sql("select count(*) from documents") == 0
    assert api.chunk_count() == 0
    assert api.sql("select count(*) from collections") == 0
    assert not os.path.exists(os.path.join(api.env.files_dir, str(pid)))
