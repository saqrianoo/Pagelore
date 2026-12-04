"""The knowledge graph end to end: settings, builds (inline, as a job,
incremental, automatic, retried, with the rules extractor, a fake LLM and a
fake GLiNER model), the browse API, graph retrieval and evaluation, and
document access."""
import importlib
import json
import re

import pytest

from fakes import make_fake_llm
from models import GraphModel, JobModel
from models.enums import JobKindEnum
from stores.graph import gliner_extractor

# The module (controllers exports the class under the same name).
graph_controller_module = importlib.import_module("controllers.GraphController")

ADMIN_API_KEY = "pl_test-admin-key-0123456789abcdefghijklmnop"

V1 = "/api/v1"

DOCS = {
    "curie.txt": b"Marie Curie worked at the University of Paris.",
    "paris.txt": b"The University of Paris opened the Radium Institute in 1914.",
    "pierre.txt": b"Pierre Curie studied magnetism with Paul Langevin.",
    "fruit.txt": b"Bananas grow in warm climates.",
}


def call(api, method, path, expect=200, **kwargs):
    response = api.client.request(method, f"{V1}{path}", **kwargs)
    assert response.status_code == expect, response.text
    return response.json() if response.content else None


def enable(api, pid, **settings):
    return call(api, "PATCH", f"/projects/{pid}",
                json={"graph": {"enabled": True, "extractor": "rules", **settings}})


def build(api, pid, expect=200, **body):
    return call(api, "POST", f"/projects/{pid}/graph/build", expect=expect,
                json={"background": False, **body})


def entities(api, pid, **params):
    return call(api, "GET", f"/projects/{pid}/graph/entities", params=params)


def entity_named(api, pid, name, **params):
    found = [e for e in entities(api, pid, q=name, **params)["entities"]
             if e["name"].lower() == name.lower()]
    assert found, f"no entity {name}"
    return found[0]


def files(response):
    return [r["file_name"] for r in response["results"]]


@pytest.fixture
def corpus(api):
    pid = api.create_project("graph")["project_id"]
    ids = {name: api.upload_one(pid, raw=(name, text))["document_id"]
           for name, text in DOCS.items()}
    return pid, ids


@pytest.fixture
def built(api, corpus):
    pid, ids = corpus
    enable(api, pid)
    result = build(api, pid)["result"]
    assert result["failed"] == 0 and result["done"] == len(DOCS)
    return pid, ids


# ------------------------------- settings -------------------------------

def test_settings_and_disabled_graph(api, corpus):
    pid, _ = corpus
    assert call(api, "GET", f"/projects/{pid}")["graph"] in (None, {})
    call(api, "POST", f"/projects/{pid}/graph/build", expect=409, json={})
    call(api, "PATCH", f"/projects/{pid}", expect=422, json={"graph": {"extractor": "magic"}})
    call(api, "PATCH", f"/projects/{pid}", expect=422, json={"graph": {"other": 1}})
    project = enable(api, pid, entity_types=["Person", "legal case"])
    assert project["graph"]["enabled"] is True
    assert project["graph"]["entity_types"] == ["person", "legal_case"]
    # A partial update keeps the rest.
    project = call(api, "PATCH", f"/projects/{pid}", json={"graph": {"max_entities_per_chunk": 7}})
    assert project["graph"]["extractor"] == "rules"
    assert project["graph"]["max_entities_per_chunk"] == 7
    status = call(api, "GET", f"/projects/{pid}/graph")
    assert status["entities"] == 0 and status["pending_chunks"] == len(DOCS)

    created = api.create_project("with-graph", graph={"enabled": True, "extractor": "rules"})
    assert created["graph"]["enabled"] is True


def test_llm_extractor_needs_an_llm(api, corpus):
    pid, _ = corpus
    api.env.app.state.llm_client = None
    call(api, "PATCH", f"/projects/{pid}", json={"graph": {"enabled": True}})
    response = api.client.post(f"{V1}/projects/{pid}/graph/build", json={"background": False})
    assert response.status_code in (409, 503), response.text


# -------------------------------- builds --------------------------------

def test_inline_build_and_status(api, built):
    pid, _ = built
    status = call(api, "GET", f"/projects/{pid}/graph")
    assert status["extracted_chunks"] == len(DOCS) and status["pending_chunks"] == 0
    assert status["entities"] > 0 and status["relations"] > 0
    names = {e["name"].lower() for e in entities(api, pid, page_size=200)["entities"]}
    assert {"marie curie", "university of paris", "radium institute", "pierre curie",
            "paul langevin"} <= names
    # Nothing new: a second build does nothing.
    result = build(api, pid)["result"]
    assert result["total"] == 0 and result["done"] == 0


def test_background_build_job(api, corpus):
    pid, _ = corpus
    enable(api, pid)
    started = call(api, "POST", f"/projects/{pid}/graph/build", expect=202, json={})
    assert started["processing"] == "background" and started["job_id"]
    # A second build while one is queued.
    call(api, "POST", f"/projects/{pid}/graph/build", expect=409, json={})
    job = api.run_job(pid, started["job_id"])
    assert job["status"] == "succeeded", job
    assert job["kind"] == "graph"
    assert call(api, "GET", f"/projects/{pid}/graph")["extracted_chunks"] == len(DOCS)


def test_incremental_build_rebuild_delete_and_cascades(api, built):
    pid, ids = built
    before = call(api, "GET", f"/projects/{pid}/graph")
    api.upload_one(pid, raw=("nobel.txt", b"Marie Curie won the Nobel Prize twice."))
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == 1
    result = build(api, pid)["result"]
    assert result["total"] == 1 and result["done"] == 1
    curie = entity_named(api, pid, "Marie Curie")
    assert curie["mentions"] == 2 and curie["documents"] == 2   # deduplicated by name

    # Deleting a document drops its mentions; the next build drops orphans.
    call(api, "DELETE", f"/projects/{pid}/documents/{ids['pierre.txt']}", expect=204)
    assert not [e for e in entities(api, pid, q="langevin")["entities"]]
    result = build(api, pid)["result"]
    assert result["orphans_deleted"] >= 1
    assert api.sql("select count(*) from graph_entities where project_id = :p "
                   "and normalized_name = 'paul langevin'", p=pid) == 0

    # Rebuild from scratch.
    result = build(api, pid, rebuild=True)["result"]
    assert result["rebuild"] is True and result["done"] == len(DOCS)   # 4 - 1 + 1

    call(api, "DELETE", f"/projects/{pid}/graph", expect=204)
    status = call(api, "GET", f"/projects/{pid}/graph")
    assert status["entities"] == 0 and status["pending_chunks"] == len(DOCS)
    assert before["entities"] > 0


def test_llm_extractor_build(api, corpus):
    pid, _ = corpus
    reply = {"entities": [{"name": "Marie Curie", "type": "person", "description": "Physicist."},
                          {"name": "Sorbonne", "type": "organization",
                           "description": "A university."}],
             "relations": [{"source": "Marie Curie", "target": "Sorbonne",
                            "relation": "taught at", "description": "She taught there."}]}
    fake = make_fake_llm([json.dumps(reply)])
    api.env.app.state.llm_client = fake
    call(api, "PATCH", f"/projects/{pid}", json={"graph": {"enabled": True, "extractor": "llm"}})
    result = build(api, pid)["result"]
    assert result["extractor"] == "llm" and result["done"] == len(DOCS)
    assert result["input_tokens"] == 10 * len(DOCS)
    assert len(fake.requests) == len(DOCS)
    sorbonne = entity_named(api, pid, "Sorbonne")
    assert sorbonne["type"] == "organization" and sorbonne["mentions"] == len(DOCS)
    relations = call(api, "GET", f"/projects/{pid}/graph/relations",
                     params={"entity_id": sorbonne["entity_id"]})["relations"]
    assert relations and relations[0]["relation"] == "taught at"


def test_llm_extractor_failures(api, corpus):
    pid, _ = corpus
    api.env.app.state.llm_client = make_fake_llm([RuntimeError("quota")])
    call(api, "PATCH", f"/projects/{pid}", json={"graph": {"enabled": True, "extractor": "llm"}})
    # Every chunk of the batch failed: the build fails.
    response = api.client.post(f"{V1}/projects/{pid}/graph/build", json={"background": False})
    assert response.status_code >= 400
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == len(DOCS)


# -------------------------------- browse --------------------------------

def test_browse(api, built):
    pid, ids = built
    listed = entities(api, pid)
    assert listed["total"] == len(listed["entities"]) and listed["page"] == 1
    mentions = [e["mentions"] for e in listed["entities"]]
    assert mentions == sorted(mentions, reverse=True)

    paris = entity_named(api, pid, "University of Paris")
    detail = call(api, "GET", f"/projects/{pid}/graph/entities/{paris['entity_id']}")
    assert {m["file_name"] for m in detail["mentioned_in"]} == {"curie.txt", "paris.txt"}
    related = {r["name"].lower() for r in detail["related"]}
    assert {"marie curie", "radium institute"} <= related

    subgraph = call(api, "GET", f"/projects/{pid}/graph/entities/{paris['entity_id']}/subgraph")
    names = {n["name"].lower(): n["hop"] for n in subgraph["nodes"]}
    assert names["university of paris"] == 0 and names["marie curie"] == 1
    assert subgraph["edges"]

    relations = call(api, "GET", f"/projects/{pid}/graph/relations",
                     params={"document_id": ids["curie.txt"]})["relations"]
    assert relations and all(r["document_id"] == ids["curie.txt"] for r in relations)
    assert all(r["relation"] is None for r in relations)            # co-occurrence

    call(api, "GET", f"/projects/{pid}/graph/entities/999999", expect=404)
    call(api, "GET", f"/projects/{pid}/graph/entities/999999/subgraph", expect=404)
    call(api, "GET", "/projects/999999/graph/entities", expect=404)
    other = api.create_project("other")["project_id"]
    call(api, "GET", f"/projects/{other}/graph/entities/{paris['entity_id']}", expect=404)


# ------------------------------- retrieval -------------------------------

def test_graph_retrieval_finds_linked_chunks(api, built):
    pid, _ = built
    body = {"query": "Where did Marie Curie work?", "mode": "keyword", "top_k": 10}
    plain = api.retrieve(pid, **body)
    assert "paris.txt" not in files(plain)
    assert plain.get("graph") is None

    got = api.retrieve(pid, **body, graph={})
    assert "paris.txt" in files(got)            # through the University of Paris
    assert "fruit.txt" not in files(got)
    info = got["graph"]
    assert [e["name"] for e in info["seed_entities"]] == ["Marie Curie"]
    assert info["graph_only"] >= 1 and info["ranked"] >= 2
    by_file = {r["file_name"]: r for r in got["results"]}
    paris = by_file["paris.txt"]["graph"]
    assert paris.get("base_rank") is None and paris["rank"] is not None
    assert any(e["name"] == "University of Paris" for e in paris["entities"])
    assert by_file["curie.txt"]["graph"].get("base_rank") is not None

    # Only the search's chunks as seeds.
    got = api.retrieve(pid, **body, graph={"entity_seeds": False, "seed_chunks": 1})
    assert got["graph"]["seed_entities"] == []
    api.retrieve(pid, **body, graph={"entity_seeds": False, "seed_chunks": 0}, expect=422)


def test_graph_retrieval_without_a_graph_warns(api, corpus):
    pid, _ = corpus
    got = api.retrieve(pid, query="Marie Curie", mode="keyword", graph={})
    assert any("graph" in w for w in got.get("warnings") or [])
    assert files(got)


def test_evaluation_accepts_graph(api, built):
    pid, ids = built
    response = api.client.post(f"{V1}/projects/{pid}/evaluate", json={
        "questions": [{"query": "Where did Marie Curie work?",
                       "relevant": [{"document_id": ids["paris.txt"]}]}],
        "top_k": 3,
        "configs": [{"name": "plain", "options": {"mode": "keyword"}},
                    {"name": "graph", "options": {"mode": "keyword", "graph": {}}}]})
    assert response.status_code == 200, response.text
    reports = {r["name"]: r for r in response.json()["configs"]}
    assert reports["graph"]["metrics"]["hit_rate"] == 1.0
    assert reports["plain"]["metrics"]["hit_rate"] == 0.0


# ----------------------------- permissions -----------------------------

def test_hidden_documents_stay_hidden(api):
    pid = api.create_project("graph-access")["project_id"]
    api.upload_one(pid, raw=("public.txt", b"Marie Curie worked at the University of Paris."))
    api.upload_one(pid, raw=("secret.txt", b"The University of Paris hid Project Zephyr."),
                   access=json.dumps({"users": ["ana@acme.com"]}))
    enable(api, pid)
    build(api, pid)

    def names(**params):
        return {e["name"] for e in entities(api, pid, page_size=200, **params)["entities"]}

    assert "Project Zephyr" in names()
    assert "Project Zephyr" in names(user="ana@acme.com")
    assert "Project Zephyr" not in names(user="bo@acme.com")
    zephyr = entity_named(api, pid, "Project Zephyr")
    call(api, "GET", f"/projects/{pid}/graph/entities/{zephyr['entity_id']}", expect=404,
         params={"user": "bo@acme.com"})
    paris = entity_named(api, pid, "University of Paris", user="bo@acme.com")
    assert paris["mentions"] == 1
    detail = call(api, "GET", f"/projects/{pid}/graph/entities/{paris['entity_id']}",
                  params={"user": "bo@acme.com"})
    assert {m["file_name"] for m in detail["mentioned_in"]} == {"public.txt"}
    assert "Project Zephyr" not in {r["name"] for r in detail["related"]}
    sub = call(api, "GET", f"/projects/{pid}/graph/entities/{paris['entity_id']}/subgraph",
               params={"user": "bo@acme.com", "hops": 2})
    assert "Project Zephyr" not in {n["name"] for n in sub["nodes"]}
    relations = call(api, "GET", f"/projects/{pid}/graph/relations",
                     params={"user": "bo@acme.com"})["relations"]
    assert "Project Zephyr" not in {(r["source"] or {}).get("name") for r in relations} | \
        {(r["target"] or {}).get("name") for r in relations}

    body = {"query": "Marie Curie", "mode": "keyword", "top_k": 10, "graph": {}}
    assert "secret.txt" in files(api.retrieve(pid, **body, user={"id": "ana@acme.com"}))
    hidden = api.retrieve(pid, **body, user={"id": "bo@acme.com"})
    assert files(hidden) == ["public.txt"]


def test_status_counts_what_the_user_may_see(api, monkeypatch):
    pid = api.create_project("graph-status")["project_id"]
    api.upload_one(pid, raw=("public.txt", b"Marie Curie worked at the University of Paris."))
    api.upload_one(pid, raw=("secret.txt", b"The University of Paris hid Project Zephyr."),
                   access=json.dumps({"users": ["ana@acme.com"]}))
    enable(api, pid)
    build(api, pid)
    whole = call(api, "GET", f"/projects/{pid}/graph")
    bo = call(api, "GET", f"/projects/{pid}/graph", params={"user": "bo@acme.com"})
    ana = call(api, "GET", f"/projects/{pid}/graph", params={"user": "ana@acme.com"})
    assert whole["extracted_chunks"] == ana["extracted_chunks"] == 2
    assert bo["extracted_chunks"] == 1 and bo["pending_chunks"] == 0
    assert bo["entities"] < whole["entities"] and bo["mentions"] < whole["mentions"]
    assert ana["entities"] == whole["entities"]

    # A key bound to a user sees its own counts; build and delete stay closed.
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_API_KEY)
    admin = {"Authorization": f"Bearer {ADMIN_API_KEY}"}
    key = call(api, "POST", "/auth/keys", expect=201, headers=admin,
               json={"name": "bo", "scope": "read", "user_id": "bo@acme.com"})["key"]
    headers = {"Authorization": f"Bearer {key}"}
    status = call(api, "GET", f"/projects/{pid}/graph", headers=headers)
    assert status["extracted_chunks"] == 1 and status["entities"] == bo["entities"]
    call(api, "GET", f"/projects/{pid}/graph", headers=headers, expect=403,
         params={"user": "ana@acme.com"})
    call(api, "POST", f"/projects/{pid}/graph/build", headers=headers, expect=403, json={})
    call(api, "DELETE", f"/projects/{pid}/graph", headers=headers, expect=403)


# ---------------------------- automatic builds ----------------------------

def graph_jobs(api, pid, status=None):
    params = {"kind": "graph", **({"status": status} if status else {})}
    return call(api, "GET", f"/projects/{pid}/jobs", params=params)["jobs"]


def test_auto_build_after_ingestion(api, corpus):
    pid, ids = corpus
    # Off by default: ingestion queues nothing.
    enable(api, pid)
    api.upload_one(pid, raw=("nobel.txt", b"Marie Curie won the Nobel Prize twice."))
    assert graph_jobs(api, pid) == []

    project = call(api, "PATCH", f"/projects/{pid}", json={"graph": {"auto_build": True}})
    assert project["graph"]["auto_build"] is True and project["graph"]["extractor"] == "rules"
    # Inline ingestion queues one build; more ingestion while it waits adds none.
    api.upload_one(pid, raw=("radium.txt", b"Radium was found by Marie Curie."))
    call(api, "POST", f"/projects/{pid}/documents/text",
         json={"items": [{"text": "Pierre Curie met Paul Langevin.", "file_name": "t.txt"}]})
    queued = graph_jobs(api, pid, "queued")
    assert len(queued) == 1
    # A manual build while it is queued is a 409.
    call(api, "POST", f"/projects/{pid}/graph/build", expect=409, json={})
    job = api.run_job(pid, queued[0]["job_id"])
    assert job["status"] == "succeeded", job
    assert job["result"]["total"] == len(DOCS) + 3   # every pending chunk
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == 0

    # A background ingestion job queues the build when it ends.
    started = call(api, "POST", f"/projects/{pid}/documents/text", json={
        "background": True,
        "items": [{"text": "The Radium Institute hired Irene Joliot-Curie.",
                   "file_name": "irene.txt"}]})
    assert graph_jobs(api, pid, "queued") == []
    api.run_jobs()                                 # the text job, then the build
    assert api.job(pid, started["job_id"])["status"] == "succeeded"
    jobs = graph_jobs(api, pid)
    assert len(jobs) == 2 and all(j["status"] == "succeeded" for j in jobs)
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == 0
    entity_named(api, pid, "Irene Joliot-Curie")

    # Re-processing a document inline queues a build of its new chunks.
    call(api, "POST", f"/projects/{pid}/documents/{ids['fruit.txt']}/process", json={})
    assert len(graph_jobs(api, pid, "queued")) == 1
    api.run_jobs()
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == 0

    # Nothing pending, or the graph disabled: no build.
    call(api, "PATCH", f"/projects/{pid}", json={"graph": {"enabled": False}})
    api.upload_one(pid, raw=("late.txt", b"Albert Einstein visited Paris."))
    assert graph_jobs(api, pid, "queued") == []


def test_a_graph_build_waits_for_the_running_one(api, corpus):
    pid, _ = corpus
    model = JobModel.create_instance(db_client=api.env.app.state.db_client)
    first, created = model.create_unique_job(pid, JobKindEnum.GRAPH, {"rebuild": False},
                                             blocking=[])
    assert created
    assert model.claim_next("a:1:x").job_id == first.job_id
    # Queued behind the running build: not claimed while it runs.
    second = model.create_job(pid, JobKindEnum.GRAPH, {"rebuild": False})
    other = model.create_job(pid, JobKindEnum.REINDEX, {"document_ids": []})
    assert model.claim_next("b:1:x").job_id == other.job_id
    assert model.claim_next("c:1:x") is None
    # Another project's build is not held up.
    pid2 = api.create_project("graph-other")["project_id"]
    third = model.create_job(pid2, JobKindEnum.GRAPH, {"rebuild": False})
    assert model.claim_next("d:1:x").job_id == third.job_id
    # The manual queueing sees the running and the queued build.
    existing, created = model.create_unique_job(
        pid, JobKindEnum.GRAPH, {}, blocking=["queued", "running"])
    assert not created and existing.job_id == first.job_id
    existing, created = model.create_unique_job(pid, JobKindEnum.GRAPH, {}, blocking=["queued"])
    assert not created and existing.job_id == second.job_id


def test_a_retried_rebuild_does_not_clear_again(api, built, monkeypatch):
    pid, _ = built
    monkeypatch.setattr(graph_controller_module, "BUILD_BATCH", 2)
    clears = []
    original_clear = graph_controller_module.GraphModel.clear

    def counting_clear(self, project_id):
        clears.append(project_id)
        return original_clear(self, project_id)

    monkeypatch.setattr(graph_controller_module.GraphModel, "clear", counting_clear)
    job_id = call(api, "POST", f"/projects/{pid}/graph/build", expect=202,
                  json={"rebuild": True})["job_id"]
    worker = api.worker()
    original_save = graph_controller_module.GraphModel.save

    def stop_after_first_batch(self, *args, **kwargs):
        worker._stopping.set()                     # what a shutdown does
        return original_save(self, *args, **kwargs)

    monkeypatch.setattr(graph_controller_module.GraphModel, "save", stop_after_first_batch)
    worker.run_once()
    job = api.job(pid, job_id)
    assert job["status"] == "queued" and job["progress"]["cleared"] is True, job
    assert job["progress"]["done"] == 2 and clears == [pid]
    assert call(api, "GET", f"/projects/{pid}/graph")["pending_chunks"] == len(DOCS) - 2

    monkeypatch.setattr(graph_controller_module.GraphModel, "save", original_save)
    job = api.run_job(pid, job_id)
    assert job["status"] == "succeeded", job
    assert clears == [pid]                         # not cleared again
    assert job["result"]["total"] == len(DOCS) - 2 and job["result"]["done"] == len(DOCS) - 2
    assert call(api, "GET", f"/projects/{pid}/graph")["extracted_chunks"] == len(DOCS)


# ------------------------------ gliner ------------------------------

GLINER_NAMES = {"Marie Curie": "person", "University of Paris": "organization",
                "Radium Institute": "organization", "Pierre Curie": "person",
                "Paul Langevin": "person"}


class FakeGliner:
    """Finds the names it knows, typed, like GLiNER's ``inference`` (the
    longest name where names overlap)."""

    def __init__(self, names=None):
        self.names = names or GLINER_NAMES
        self.calls = []

    def inference(self, texts, labels, threshold=0.5, batch_size=8):
        self.calls.append((list(texts), list(labels), threshold))
        found = []
        for text in texts:
            entities, taken = [], set()
            for name, label in sorted(self.names.items(), key=lambda item: -len(item[0])):
                for match in re.finditer(re.escape(name), text):
                    span = set(range(match.start(), match.end()))
                    if label in labels and not span & taken:
                        taken |= span
                        entities.append({"start": match.start(), "end": match.end(),
                                         "text": name, "label": label, "score": 0.9})
            found.append(entities)
        return found


def gliner_graph(api, monkeypatch, docs, names):
    """A project of ``docs`` with a graph built by a fake GLiNER finding
    ``names``."""
    pid = api.create_project("variants")["project_id"]
    for name, text in docs.items():
        api.upload_one(pid, raw=(name, text))
    enable(api, pid, extractor="gliner")
    model = FakeGliner(names)
    monkeypatch.setattr(api.env.app.state, "gliner_loader", lambda: model, raising=False)
    assert build(api, pid)["result"]["failed"] == 0
    return pid


VARIANT_DOCS = {
    "designer.txt": b"Tommy Flowers designed Colossus at Bletchley Park.",
    "rebuild.txt": b"The Colossus computer was rebuilt by Tony Sale.",
    "trial.txt": b"The VERA-2 trial enrolled patients at Cairo University.",
    "fruit.txt": b"Bananas grow in warm climates.",
}
VARIANT_NAMES = {"Tommy Flowers": "person", "Colossus": "product",
                 "Colossus computer": "product", "Bletchley Park": "location",
                 "Tony Sale": "person", "VERA-2 trial": "event",
                 "Cairo University": "organization"}


def test_graph_links_name_variants(api, monkeypatch):
    pid = gliner_graph(api, monkeypatch, VARIANT_DOCS, VARIANT_NAMES)
    names = {e["name"] for e in entities(api, pid, page_size=200)["entities"]}
    assert {"Colossus", "Colossus computer", "VERA-2 trial"} <= names

    # No chunk names both "Colossus" and "Colossus computer": the walk goes
    # from one to the other as variants of a name.
    body = {"query": "Who worked at Bletchley Park?", "mode": "keyword", "top_k": 10}
    assert "rebuild.txt" not in files(api.retrieve(pid, **body))
    got = api.retrieve(pid, **body, graph={})
    assert "rebuild.txt" in files(got) and "fruit.txt" not in files(got)
    rebuild = {r["file_name"]: r for r in got["results"]}["rebuild.txt"]["graph"]
    assert rebuild.get("base_rank") is None
    assert "Colossus computer" in {e["name"] for e in rebuild["entities"]}

    # A search result that mentions no entity is still a seed.
    got = api.retrieve(pid, query="Where do bananas grow?", mode="keyword", top_k=10,
                       graph={})
    assert files(got) == ["fruit.txt"] and got["graph"]["ranked"] == 1

    # A query name inside a longer entity name seeds the walk with it.
    body = {"query": "Where did VERA-2 enroll?", "mode": "keyword", "top_k": 10,
            "graph": {"seed_chunks": 0}}
    got = api.retrieve(pid, **body)
    assert [e["name"] for e in got["graph"]["seed_entities"]] == ["VERA-2 trial"]
    assert files(got)[0] == "trial.txt"
    # A lone lower-case word is not taken for part of a name.
    got = api.retrieve(pid, **{**body, "query": "which computer was rebuilt"})
    assert got.get("graph") is None
    assert any("no seed" in w and "seed_chunks is 0" in w for w in got["warnings"])


def test_common_words_are_not_name_variants(api, monkeypatch):
    clubs = [f"{city} League" for city in ("Cairo", "Giza", "Aswan", "Luxor", "Suez",
                                           "Tanta", "Minya", "Sohag", "Qena")]
    docs = {"clubs.txt": (", ".join(clubs) + ".").encode(),
            "league.txt": b"The League rules changed in 2020.",
            "cairo.txt": b"Cairo League won the cup."}
    names = {**{club: "organization" for club in clubs}, "League": "organization"}
    pid = gliner_graph(api, monkeypatch, docs, names)
    model = GraphModel.create_instance(db_client=api.env.app.state.db_client)
    ids = {e["name"]: e["entity_id"] for e in entities(api, pid, page_size=200)["entities"]}
    # "league" is in nine longer names: a common word, linked to none.
    assert model.name_variants([ids["League"]]) == []
    assert model.name_variants([ids["Cairo League"]]) == []
    assert model.match_partial([pid], ["league"]) == []
    # Under the limit it is a variant.
    assert {e["name"] for e in model.match_partial([pid], ["cairo league"])} == set()
    assert {e["name"] for e in model.match_partial([pid], ["cairo"])} == {"Cairo League"}


def test_gliner_extractor(api, corpus, monkeypatch):
    pid, _ = corpus
    enable(api, pid, extractor="gliner")
    # Without the gliner extra: a 409.
    monkeypatch.setattr(gliner_extractor, "gliner_installed", lambda: False)
    response = api.client.post(f"{V1}/projects/{pid}/graph/build", json={"background": False})
    assert response.status_code == 409 and "gliner extra" in response.text

    model = FakeGliner()
    loader = {"load": lambda: model}
    # Starlette's State can not be monkeypatched twice: one loader, swapped.
    monkeypatch.setattr(api.env.app.state, "gliner_loader", lambda: loader["load"](),
                        raising=False)
    result = build(api, pid)["result"]
    assert result["extractor"] == "gliner" and result["failed"] == 0
    assert result["input_tokens"] == 0
    assert set(model.calls[0][1]) == {"person", "organization", "location", "product",
                                      "event", "concept"}
    curie = entity_named(api, pid, "Marie Curie")
    assert curie["type"] == "person"
    detail = call(api, "GET", f"/projects/{pid}/graph/entities/{curie['entity_id']}")
    assert "University of Paris" in {r["name"] for r in detail["related"]}
    names = {e["name"] for e in entities(api, pid, page_size=200)["entities"]}
    assert "Bananas" not in names

    # A model that fails: the inline build is a 502 with the model's name.
    def broken():
        raise OSError("no such model")

    loader["load"] = broken
    response = api.client.post(f"{V1}/projects/{pid}/graph/build",
                               json={"background": False, "rebuild": True})
    assert response.status_code == 502 and "GLiNER model" in response.text
