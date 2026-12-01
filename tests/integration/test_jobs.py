"""Background jobs end to end: queued by background=true requests, run by
the worker (``run_once`` / ``run_pending``, no threads), resumed after a
crash, cancelled, never run twice, cleaned up."""
import os
import time

import pytest
from sqlalchemy import text

from controllers import ProcessController
from models import DocumentModel, JobModel, current_job_id
from models.enums import JobKindEnum

V1 = "/api/v1"
ADMIN_API_KEY = "pl_test-admin-key-0123456789abcdefghijklmnop"


def notes(count, tag=""):
    return [(f"note{tag}{i}.md",
             f"# Note {tag}{i}\n\nThe number {tag}{i} is written here. ".encode() * 10)
            for i in range(1, count + 1)]


def queue_upload(api, pid, count=3, tag="", **form):
    upload = api.upload(pid, raw=notes(count, tag), background=True, **form)
    assert upload["processing"] == "background" and upload["job_id"], upload
    return upload["job_id"], [r["document"]["document_id"] for r in upload["results"]]


def execute(api, statement, **params):
    with api.env.engine.begin() as connection:
        connection.execute(text(statement), params)


def statuses(api, pid):
    return sorted(d["status"] for d in api.documents(pid)["documents"])


def jobs_model(api):
    return JobModel.create_instance(db_client=api.env.app.state.db_client)


def crash(api, job_id, document_id, seconds_ago=3600):
    """Make the job look like its worker died while processing a document."""
    claimed = jobs_model(api).claim_next("dead-host:1:abcd")
    assert claimed.job_id == job_id
    execute(api, "update jobs set heartbeat_at = now() - make_interval(secs => :s) "
                 "where job_id = :j", s=seconds_ago, j=job_id)
    token = current_job_id.set(job_id)
    try:
        documents = DocumentModel.create_instance(db_client=api.env.app.state.db_client)
        assert documents.claim_for_processing(document_id) is not None
    finally:
        current_job_id.reset(token)


class Died(BaseException):
    """The process dying mid-job (not an error anything catches)."""


def die_in(monkeypatch, cls, name, when=lambda: True):
    """Make ``cls.name`` kill the process (``Died``) while ``when()`` holds."""
    original = getattr(cls, name)

    def dying(*args, **kwargs):
        if when():
            raise Died()
        return original(*args, **kwargs)

    monkeypatch.setattr(cls, name, dying)


def run_and_die(api, job_id):
    """Run the job until it dies, then make its heartbeat old."""
    with pytest.raises(Died):
        api.worker().run_once()
    execute(api, "update jobs set heartbeat_at = now() - interval '1 hour' where job_id = :j",
            j=job_id)


def stop_before_processing(api, monkeypatch, job_id):
    """Run the job's import, then stop it as if the process died before it
    processed anything (the job stays ``running`` with an old heartbeat)."""
    worker = api.worker()
    monkeypatch.setattr(worker, "_should_stop", lambda run: True)
    monkeypatch.setattr(worker.job_model, "release", lambda job_id, worker_id: False)
    assert worker.run_once() == job_id
    assert api.job(api.pid, job_id)["status"] == "running"
    execute(api, "update jobs set heartbeat_at = now() - interval '1 hour' where job_id = :j",
            j=job_id)


def document(api, pid, document_id):
    response = api.client.get(f"{V1}/projects/{pid}/documents/{document_id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def pid(api):
    api.pid = api.create_project("jobs")["project_id"]
    return api.pid


def test_upload_job_runs_and_reports(api, pid):
    job_id, document_ids = queue_upload(api, pid)
    job = api.job(pid, job_id)
    assert (job["kind"], job["status"], job["attempts"]) == ("upload", "queued", 0)
    assert job["result"] is None and statuses(api, pid) == ["pending"] * 3
    staged = list(api.env.jobs_dir.iterdir())
    assert len(staged) == 1 and staged[0].name.startswith("upload-")

    assert api.run_jobs() == [job_id]
    job = api.job(pid, job_id)
    assert (job["status"], job["attempts"], job["error"]) == ("succeeded", 1, None)
    assert job["started_at"] and job["finished_at"]
    assert job["progress"]["total"] == 3 and job["progress"]["done"] == 3
    assert job["progress"]["indexed"] == 3
    assert job["result"]["counts"] == {"indexed": 3}
    assert sorted(r["document_id"] for r in job["result"]["results"]) == document_ids
    assert statuses(api, pid) == ["indexed"] * 3
    assert not any(api.env.jobs_dir.iterdir())
    assert api.run_jobs() == []  # nothing left


def test_text_reindex_and_process_jobs(api, pid):
    response = api.client.post(f"{V1}/projects/{pid}/documents/text", json={
        "items": [{"file_name": "a.txt", "text": "Alpha text about apples. " * 20}],
        "background": True})
    assert response.status_code == 200, response.text
    text_job = response.json()["job_id"]
    assert api.run_job(pid, text_job)["result"]["counts"] == {"indexed": 1}
    document_id = api.documents(pid)["documents"][0]["document_id"]

    response = api.client.post(f"{V1}/projects/{pid}/documents/{document_id}/process",
                               json={"chunking": {"strategy": "fixed", "chunk_size": 100,
                                                  "chunk_overlap": 0},
                                     "background": True})
    assert response.status_code == 200, response.text
    assert response.json()["job_id"]
    job = api.run_job(pid, response.json()["job_id"])
    assert (job["kind"], job["status"]) == ("process", "succeeded"), job
    assert job["result"]["document"]["status"] == "indexed"
    document = api.client.get(f"{V1}/projects/{pid}/documents/{document_id}").json()
    assert document["chunking"]["strategy"] == "fixed"

    result = api.reindex(pid, all=True, background=True)
    assert result["processing"] == "background" and result["targets"] == 1
    job = api.run_job(pid, result["job_id"])
    assert (job["kind"], job["status"]) == ("reindex", "succeeded")
    assert job["result"]["counts"] == {"indexed": 1}


def test_list_and_filter_jobs(api, pid):
    first, _ = queue_upload(api, pid, 1, tag="a")
    second, _ = queue_upload(api, pid, 1, tag="b")
    api.worker().run_once()  # runs the oldest
    listed = api.client.get(f"{V1}/projects/{pid}/jobs").json()
    assert listed["total"] == 2 and [j["job_id"] for j in listed["jobs"]] == [second, first]
    assert "result" not in listed["jobs"][0]
    queued = api.client.get(f"{V1}/projects/{pid}/jobs", params={"status": "queued"}).json()
    assert [j["job_id"] for j in queued["jobs"]] == [second]
    assert api.client.get(f"{V1}/projects/{pid}/jobs",
                          params={"kind": "reindex"}).json()["total"] == 0
    assert api.client.get(f"{V1}/projects/{pid}/jobs",
                          params={"status": "nope"}).status_code == 422
    assert api.client.get(f"{V1}/projects/999/jobs").status_code == 404
    other = api.create_project("other")["project_id"]
    api.job(other, first, expect=404)  # another project's job
    api.job(pid, 12345, expect=404)


def test_crash_recovery_resumes_the_job(api, pid):
    job_id, document_ids = queue_upload(api, pid)
    crash(api, job_id, document_ids[0])
    worker = api.worker()
    # A fresh heartbeat is left alone.
    assert api.worker(JOB_STALE_SECONDS=7200).recover() == []
    assert worker.run_once() == job_id  # requeued, then run again
    job = api.job(pid, job_id)
    assert (job["status"], job["attempts"]) == ("succeeded", 2), job
    assert job["result"]["counts"] == {"indexed": 3}
    assert statuses(api, pid) == ["indexed"] * 3
    assert not any(api.env.jobs_dir.iterdir())


def test_crash_recovery_skips_documents_already_done(api, pid, monkeypatch):
    job_id, document_ids = queue_upload(api, pid)
    calls = []
    original = ProcessController.process_quietly

    def counting(self, project, document, *args, **kwargs):
        calls.append(document.document_id)
        return original(self, project, document, *args, **kwargs)

    monkeypatch.setattr(ProcessController, "process_quietly", counting)
    # The first run indexed the first document, then died on the second.
    worker = api.worker()
    monkeypatch.setattr(worker, "_should_stop", lambda run: len(calls) >= 1)
    monkeypatch.setattr(worker.job_model, "release", lambda job_id, worker_id: False)
    worker.run_once()  # stops after one document, as if the process died
    assert api.job(pid, job_id)["status"] == "running"
    execute(api, "update jobs set heartbeat_at = now() - interval '1 hour'")

    calls.clear()
    assert api.worker().run_once() == job_id
    assert sorted(calls) == document_ids[1:]  # the indexed one is not redone
    job = api.job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 3}
    assert job["progress"]["done"] == 3


def test_jobs_interrupted_too_often_fail(api, pid):
    job_id, document_ids = queue_upload(api, pid)
    crash(api, job_id, document_ids[0])
    assert api.worker(JOB_MAX_ATTEMPTS=1).run_once() is None  # failed, nothing to run
    job = api.job(pid, job_id)
    assert job["status"] == "failed" and "JOB_MAX_ATTEMPTS" in job["error"], job
    first = document(api, pid, document_ids[0])
    assert first["status"] == "failed" and "interrupted" in first["error"]
    # The others were never processed, and their staged files are deleted.
    assert statuses(api, pid) == ["failed"] * 3
    assert not any(api.env.jobs_dir.iterdir())


def test_cancel_a_queued_job(api, pid):
    job_id, _ = queue_upload(api, pid)
    response = api.client.post(f"{V1}/projects/{pid}/jobs/{job_id}/cancel")
    assert response.status_code == 200, response.text
    job = response.json()
    assert (job["status"], job["cancel_requested"]) == ("cancelled", True)
    assert job["finished_at"]
    assert api.run_jobs() == []
    # Stored, never processed, and their files are gone with the job.
    assert statuses(api, pid) == ["failed"] * 3
    assert all("cancelled" in d["error"] for d in api.documents(pid)["documents"])
    assert not any(api.env.jobs_dir.iterdir())
    # Cancelling a finished job changes nothing.
    again = api.client.post(f"{V1}/projects/{pid}/jobs/{job_id}/cancel").json()
    assert again["status"] == "cancelled"
    assert api.client.post(f"{V1}/projects/{pid}/jobs/999/cancel").status_code == 404


def test_cancel_a_running_job(api, pid, monkeypatch):
    job_id, _ = queue_upload(api, pid)
    original = ProcessController.process_quietly

    def cancel_during_first(self, project, document, *args, **kwargs):
        if not getattr(cancel_during_first, "done", False):
            cancel_during_first.done = True
            response = api.client.post(f"{V1}/projects/{pid}/jobs/{job_id}/cancel")
            assert response.json()["status"] == "running"
            assert response.json()["cancel_requested"] is True
        return original(self, project, document, *args, **kwargs)

    monkeypatch.setattr(ProcessController, "process_quietly", cancel_during_first)
    api.run_jobs()
    job = api.job(pid, job_id)
    assert job["status"] == "cancelled", job
    assert job["result"]["counts"] == {"indexed": 1, "created": 2}
    assert statuses(api, pid) == ["failed", "failed", "indexed"]
    assert not any(api.env.jobs_dir.iterdir())


def test_shutdown_puts_the_job_back(api, pid, monkeypatch):
    job_id, document_ids = queue_upload(api, pid)
    worker = api.worker()
    original = ProcessController.process_quietly

    def stop_during_first(self, project, document, *args, **kwargs):
        worker._stopping.set()  # what stop() does
        return original(self, project, document, *args, **kwargs)

    monkeypatch.setattr(ProcessController, "process_quietly", stop_during_first)
    worker.run_once()
    job = api.job(pid, job_id)
    assert (job["status"], job["attempts"]) == ("queued", 0), job  # not counted
    assert statuses(api, pid) == ["indexed", "pending", "pending"]
    assert any(api.env.jobs_dir.iterdir())  # still needs its files

    monkeypatch.setattr(ProcessController, "process_quietly", original)
    job = api.run_job(pid, job_id)
    assert (job["status"], job["attempts"]) == ("succeeded", 1)
    assert job["result"]["counts"] == {"indexed": 3}, job["result"]


def test_a_job_is_never_claimed_twice(api, pid):
    first, _ = queue_upload(api, pid, 1, tag="a")
    second, _ = queue_upload(api, pid, 1, tag="b")
    model = jobs_model(api)
    # Another worker is claiming the first job (its row is locked).
    with api.env.engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("select job_id from jobs where job_id = :j for update"),
                           {"j": first})
        assert model.claim_next("b:1:x").job_id == second  # skips the locked row
        assert model.claim_next("c:1:x") is None
        transaction.rollback()
    assert model.claim_next("d:1:x").job_id == first
    assert model.claim_next("e:1:x") is None  # running jobs are not claimed


def test_a_worker_that_lost_its_job_changes_nothing(api, pid):
    job_id, _ = queue_upload(api, pid, 1)
    model = jobs_model(api)
    model.claim_next("slow:1:a")
    execute(api, "update jobs set heartbeat_at = now() - interval '1 hour'")
    assert model.recover_stale(60, 3)[0][:2] == (job_id, "queued")
    model.claim_next("fresh:1:b")
    # The first worker wakes up: none of its writes land.
    assert model.heartbeat([(job_id, "slow:1:a")]) == {}
    assert model.set_progress(job_id, "slow:1:a", {"done": 1}) is None
    assert not model.finish(job_id, "slow:1:a", "succeeded")
    assert not model.release(job_id, "slow:1:a")
    job = model.get_job(pid, job_id)
    assert (job.status, job.worker_id, job.attempts) == ("running", "fresh:1:b", 2)
    assert model.heartbeat([(job_id, "fresh:1:b")]) == {job_id: False}


def test_maintenance_deletes_old_jobs_and_orphaned_files(api, pid):
    old, _ = queue_upload(api, pid, 1, tag="a")
    api.run_jobs()
    queued, _ = queue_upload(api, pid, 1, tag="b")
    execute(api, "update jobs set finished_at = now() - interval '30 days' where job_id = :j",
            j=old)
    jobs_dir = api.env.jobs_dir
    orphan = jobs_dir / "upload-orphan"
    fresh = jobs_dir / "upload-fresh"  # a request may still be writing it
    for path in (orphan, fresh):
        path.mkdir()
        (path / "x.txt").write_text("x")
    long_ago = time.time() - 7200
    needed = [p for p in jobs_dir.iterdir() if p not in (orphan, fresh)]
    assert len(needed) == 1  # the queued job's files
    running_dir = jobs_dir / f"job-{queued}"
    running_dir.mkdir()
    for path in (orphan, running_dir, *needed):
        os.utime(path, (long_ago, long_ago))

    done = api.worker().maintain()
    assert done["deleted_jobs"] == 1 and done["removed_dirs"] == ["upload-orphan"]
    api.job(pid, old, expect=404)
    assert api.job(pid, queued)["status"] == "queued"
    assert sorted(p.name for p in jobs_dir.iterdir()) == \
        sorted(["upload-fresh", running_dir.name, needed[0].name])


def test_jobs_need_the_right_scope(api, pid, monkeypatch):
    job_id, _ = queue_upload(api, pid, 1)
    other = api.create_project("other")["project_id"]
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_API_KEY)
    admin = {"Authorization": f"Bearer {ADMIN_API_KEY}"}

    def key(**body):
        response = api.client.post(f"{V1}/auth/keys", json={"name": "k", **body},
                                   headers=admin)
        assert response.status_code == 201, response.text
        return {"Authorization": f"Bearer {response.json()['key']}"}

    def status(method, path, headers=None):
        return api.client.request(method, f"{V1}{path}", headers=headers or {}).status_code

    reader, writer = key(scope="read"), key(scope="write")
    elsewhere = key(scope="write", project_ids=[other])
    assert status("GET", f"/projects/{pid}/jobs") == 401
    assert status("GET", f"/projects/{pid}/jobs", reader) == 200
    assert status("GET", f"/projects/{pid}/jobs/{job_id}", reader) == 200
    assert status("POST", f"/projects/{pid}/jobs/{job_id}/cancel", reader) == 403
    assert status("GET", f"/projects/{pid}/jobs/{job_id}", elsewhere) == 403
    assert status("POST", f"/projects/{pid}/jobs/{job_id}/cancel", elsewhere) == 403
    assert status("POST", f"/projects/{pid}/jobs/{job_id}/cancel", writer) == 200


# ------------------------- retries keep what was done -------------------------

def indexed_note(api, pid):
    """One indexed document; (document_id, its chunk count)."""
    stored = api.upload_one(pid, raw=notes(1)[0])
    return stored["document_id"], stored["chunk_count"]


def test_a_requeued_reindex_keeps_the_index_it_had_not_replaced(api, pid, monkeypatch):
    document_id, chunks = indexed_note(api, pid)
    job_id = api.reindex(pid, all=True, background=True)["job_id"]
    with monkeypatch.context() as patch:
        die_in(patch, ProcessController, "_chunk")  # before anything is replaced
        run_and_die(api, job_id)

    assert api.worker().recover() == [(job_id, "queued")]
    stored = document(api, pid, document_id)
    assert (stored["status"], stored["chunk_count"]) == ("indexed", chunks), stored
    assert api.chunk_count(pid) == chunks  # still searchable meanwhile
    assert api.reindex(pid)["targets"] == 0  # current: nothing to re-index

    job = api.run_job(pid, job_id)
    assert (job["status"], job["attempts"]) == ("succeeded", 2), job
    assert job["result"]["counts"] == {"indexed": 1}
    assert document(api, pid, document_id)["status"] == "indexed"


def test_a_reindex_interrupted_too_often_keeps_the_index(api, pid, monkeypatch):
    document_id, chunks = indexed_note(api, pid)
    job_id = api.reindex(pid, all=True, background=True)["job_id"]
    with monkeypatch.context() as patch:
        die_in(patch, ProcessController, "_chunk")
        run_and_die(api, job_id)

    assert api.worker(JOB_MAX_ATTEMPTS=1).recover() == [(job_id, "failed")]
    stored = document(api, pid, document_id)
    assert stored["status"] == "indexed" and stored["chunk_count"] == chunks, stored
    assert stored["error"].startswith("Re-processing failed") and "interrupted" in \
        stored["error"]
    assert api.chunk_count(pid) == chunks


def test_a_reindex_interrupted_while_replacing_the_index_redoes_it(api, pid, monkeypatch):
    document_id, chunks = indexed_note(api, pid)
    job_id = api.reindex(pid, all=True, background=True)["job_id"]
    with monkeypatch.context() as patch:
        # The old chunks are dropped, then the process dies writing the vectors.
        die_in(patch, type(api.env.app.state.vectordb_client), "insert_many")
        run_and_die(api, job_id)

    assert api.worker().recover() == [(job_id, "queued")]
    stored = document(api, pid, document_id)
    assert stored["status"] == "failed" and "interrupted" in stored["error"], stored
    assert api.reindex(pid)["targets"] == 1  # not current: a re-index picks it up

    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 1}, job
    stored = document(api, pid, document_id)
    assert (stored["status"], stored["chunk_count"], stored["error"]) == \
        ("indexed", chunks, None)
    assert api.vector_count(api.index(pid)["collection_name"]) == chunks


def test_shutdown_retries_the_document_it_broke(api, pid, monkeypatch):
    """Clients closed under a job still running at shutdown: the document
    it was on fails, and is processed again when the job resumes."""
    job_id, document_ids = queue_upload(api, pid)
    worker = api.worker()
    original = ProcessController._index

    def closing_clients(self, *args, **kwargs):
        if not worker._stopping.is_set():
            worker._stopping.set()
            raise RuntimeError("the embedding client is closed")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ProcessController, "_index", closing_clients)
    worker.run_once()
    assert api.job(pid, job_id)["status"] == "queued"
    assert statuses(api, pid) == ["failed", "pending", "pending"]

    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 3}, job
    assert statuses(api, pid) == ["indexed"] * 3


def test_a_process_job_with_options_it_cannot_use_fails(api, pid):
    document_id, _ = indexed_note(api, pid)
    jobs = api.env.app.state
    from routes.dependencies import build_job_controller
    job = build_job_controller(jobs).enqueue(pid, JobKindEnum.PROCESS, {
        "document_id": document_id, "chunking": {"llm_context": True}})
    job = api.run_job(pid, job.job_id)
    assert job["status"] == "failed" and "llm_context" in job["error"], job
    assert document(api, pid, document_id)["status"] == "indexed"


# ------------------------- web, S3 and sync jobs run again -------------------------

SITE = "https://docs.example.com"


def test_a_sync_run_again_keeps_the_chunking_options(api, pid, monkeypatch):
    from fakes import FakeWeb
    web = FakeWeb({f"{SITE}/guide": ("text/plain", "Install the gizmo with care. " * 40)})
    api.env.app.state.web_transport = web.transport()
    fixed = {"strategy": "fixed", "chunk_size": 120, "chunk_overlap": 0}
    response = api.client.post(f"{V1}/projects/{pid}/documents/url",
                               json={"urls": [f"{SITE}/guide"], "chunking": fixed})
    assert response.status_code == 200, response.text
    web.pages[f"{SITE}/guide"] = ("text/plain", "Wire the gizmo before use. " * 40)

    response = api.client.post(f"{V1}/projects/{pid}/sync", json={"background": True})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    stop_before_processing(api, monkeypatch, job_id)  # stored the new version only

    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 1}, job
    [latest] = api.documents(pid)["documents"]
    assert latest["version"] == 2 and latest["chunking"]["strategy"] == "fixed", latest
    assert latest["chunking"]["chunk_size"] == 120


def test_an_s3_import_run_again_fetches_what_it_did_not_keep(api, pid, monkeypatch):
    from fakes import FakeS3
    monkeypatch.setenv("FILE_KEEP_ORIGINALS", "false")
    api.env.app.state.s3_client = FakeS3({"docs": {"a.txt": b"Revenue grew a lot. " * 20}})
    response = api.client.post(f"{V1}/projects/{pid}/documents/s3",
                               json={"bucket": "docs", "background": True})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    stop_before_processing(api, monkeypatch, job_id)
    assert statuses(api, pid) == ["pending"]

    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 1}, job
    assert statuses(api, pid) == ["indexed"]


def test_a_url_import_run_again_fetches_what_it_did_not_keep(api, pid, monkeypatch):
    from fakes import FakeWeb
    monkeypatch.setenv("FILE_KEEP_ORIGINALS", "false")
    web = FakeWeb({f"{SITE}/guide": ("text/plain", "Install the gizmo with care. " * 20)})
    api.env.app.state.web_transport = web.transport()
    response = api.client.post(f"{V1}/projects/{pid}/documents/url",
                               json={"urls": [f"{SITE}/guide"], "background": True})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    stop_before_processing(api, monkeypatch, job_id)
    assert statuses(api, pid) == ["pending"]

    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded" and job["result"]["counts"] == {"indexed": 1}, job
    assert statuses(api, pid) == ["indexed"]


# ------------------------- cheap reads -------------------------

def test_reading_jobs_does_not_build_the_controllers(api, pid, monkeypatch):
    job_id, _ = queue_upload(api, pid, 1)
    import routes.dependencies as dependencies

    def heavy(state):
        raise AssertionError("built the ingest controller to read a job")

    monkeypatch.setattr(dependencies, "build_ingest_controller", heavy)
    assert api.job(pid, job_id)["status"] == "queued"
    assert api.client.get(f"{V1}/projects/{pid}/jobs").json()["total"] == 1


def test_an_upload_job_reads_its_documents_at_once(api, pid, monkeypatch):
    job_id, _ = queue_upload(api, pid, 4)
    calls = []
    original = DocumentModel.get_document

    def counting(self, *args, **kwargs):
        calls.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(DocumentModel, "get_document", counting)
    job = api.run_job(pid, job_id)
    assert job["result"]["counts"] == {"indexed": 4}
    assert calls == []
