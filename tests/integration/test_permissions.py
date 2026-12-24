"""Document access lists end to end: setting them (upload, text, S3, PATCH,
bulk), who sees what in retrieval and the document endpoints, stored
groups, and keys bound to a user."""
import json
import sys

import pytest

from fakes import FakeS3
from models import KeywordIndexModel

V1 = "/api/v1"
ADMIN_API_KEY = "pl_test-admin-key-0123456789abcdefghijklmnop"
PUBLIC = {"public": True, "users": [], "groups": []}


def call(api, method, path, expect=200, headers=None, **kwargs):
    response = api.client.request(method, f"{V1}{path}", headers=headers, **kwargs)
    assert response.status_code == expect, response.text
    return response.json() if response.content else None


def files(response):
    return sorted({r["file_name"] for r in response["results"]})


@pytest.fixture
def corpus(api):
    """Four documents that all mention "budget": public, Ana's, legal's, and
    one nobody restricted may see."""
    pid = api.create_project("permissions")["project_id"]
    ids = {
        "public": api.upload_one(pid, raw=("public.txt", b"The budget is public."))
        ["document_id"],
        "ana": api.upload_one(pid, raw=("ana.txt", b"Ana's budget notes."),
                              access=json.dumps({"users": ["ana@acme.com"]}))["document_id"],
        "legal": api.upload_one(pid, raw=("legal.txt", b"The legal budget review."),
                                access=json.dumps({"groups": ["legal"]}))["document_id"],
        "nobody": api.upload_one(pid, raw=("hidden.txt", b"A hidden budget draft."),
                                 access=json.dumps({"public": False}))["document_id"],
    }
    return pid, ids


def search(api, pid, user=None, mode="vector", **body):
    if user is not None:
        body["user"] = user
    return files(api.retrieve(pid, query="budget", top_k=20, mode=mode, **body))


# ------------------------- setting access -------------------------

def test_upload_access_and_versions(api, corpus):
    pid, ids = corpus
    documents = {d["file_name"]: d for d in api.documents(pid)["documents"]}
    assert documents["public.txt"]["access"] == PUBLIC
    assert documents["ana.txt"]["access"] == {"public": False, "users": ["ana@acme.com"],
                                              "groups": []}
    assert documents["hidden.txt"]["access"] == {"public": False, "users": [], "groups": []}
    assert api.sql("select acl from documents where document_id = :d", d=ids["legal"]) == \
        ["group:legal"]

    # A new version keeps the access unless it is given.
    v2 = api.upload_one(pid, raw=("ana.txt", b"Ana's budget notes, second draft."))
    assert v2["version"] == 2 and v2["access"]["users"] == ["ana@acme.com"]
    v3 = api.upload_one(pid, raw=("ana.txt", b"Ana's budget notes, final."),
                        access=json.dumps({"public": True}))
    assert v3["version"] == 3 and v3["access"] == PUBLIC

    for bad in ('{"public": true, "users": ["a"]}', '{"groups": ["no spaces"]}', "{nope",
                '{"everyone": true}'):
        api.upload(pid, raw=[("x.txt", b"x")], access=bad, expect=400)


def test_text_items_override_the_request(api):
    pid = api.create_project("text-access")["project_id"]
    response = call(api, "POST", f"/projects/{pid}/documents/text", json={
        "access": {"groups": ["eng"]},
        "items": [{"text": "Shared with eng.", "file_name": "eng.txt"},
                  {"text": "Only Bo.", "file_name": "bo.txt", "access": {"users": ["bo"]}}]})
    access = {r["file_name"]: r["document"]["access"] for r in response["results"]}
    assert access == {"eng.txt": {"public": False, "users": [], "groups": ["eng"]},
                      "bo.txt": {"public": False, "users": ["bo"], "groups": []}}
    call(api, "POST", f"/projects/{pid}/documents/text", expect=422,
         json={"access": {"public": True, "users": ["a"]}, "items": [{"text": "x"}]})


def test_patch_and_bulk_access(api, corpus):
    pid, ids = corpus
    api.upload_one(pid, raw=("public.txt", b"The budget is public, version two."),
                   on_conflict="keep_both")
    patched = call(api, "PATCH", f"/projects/{pid}/documents/{ids['public']}",
                   json={"access": {"users": ["bo"]}})
    assert patched["access"] == {"public": False, "users": ["bo"], "groups": []}
    versions = [d for d in api.documents(pid)["documents"] if d["file_name"] == "public.txt"]
    assert len(versions) == 2 and all(d["access"]["users"] == ["bo"] for d in versions)
    call(api, "PATCH", f"/projects/{pid}/documents/{ids['public']}", expect=422, json={})

    result = call(api, "PUT", f"/projects/{pid}/documents/access", json={"documents": [
        {"external_id": "public.txt", "access": {"public": True}},
        {"document_id": ids["nobody"], "access": {"groups": ["legal"]}},
        {"external_id": "missing.txt", "access": {"public": True}},
    ]})
    assert result["updated"] == 3 and result["not_found"] == 1
    assert [len(r["updated"]) for r in result["results"]] == [2, 1, 0]
    assert search(api, pid, {"groups": ["legal"]}) == ["hidden.txt", "legal.txt", "public.txt"]
    for bad in ({"documents": []}, {"documents": [{"access": {}}]},
                {"documents": [{"document_id": 1, "external_id": "x", "access": {}}]}):
        call(api, "PUT", f"/projects/{pid}/documents/access", expect=422, json=bad)
    call(api, "PUT", "/projects/999999/documents/access", expect=404,
         json={"documents": [{"document_id": 1, "access": {}}]})


def test_s3_background_import_keeps_access(api):
    pid = api.create_project("s3-access")["project_id"]
    api.env.app.state.s3_client = FakeS3({"docs": {"a.txt": b"Quarterly budget."}})
    response = call(api, "POST", f"/projects/{pid}/documents/s3", json={
        "bucket": "docs", "background": True, "access": {"groups": ["finance"]}})
    assert api.sql("select payload->'access' from jobs where job_id = :j", j=response["job_id"]) \
        == {"public": False, "users": [], "groups": ["finance"]}
    job = api.run_job(pid, response["job_id"])
    assert job["status"] == "succeeded", job
    [document] = api.documents(pid)["documents"]
    assert document["access"]["groups"] == ["finance"]


# ------------------------- who sees what -------------------------

@pytest.mark.parametrize("mode", ["vector", "keyword", "hybrid"])
def test_retrieval_sees_only_what_the_user_may(api, corpus, mode):
    pid, _ = corpus
    everything = ["ana.txt", "hidden.txt", "legal.txt", "public.txt"]
    assert search(api, pid, mode=mode) == everything                  # no identity
    assert search(api, pid, {"id": "ana@acme.com"}, mode) == ["ana.txt", "public.txt"]
    assert search(api, pid, {"groups": ["legal"]}, mode) == ["legal.txt", "public.txt"]
    assert search(api, pid, {"id": "ana@acme.com", "groups": ["legal"]}, mode) == \
        ["ana.txt", "legal.txt", "public.txt"]
    assert search(api, pid, {"id": "someone"}, mode) == ["public.txt"]
    assert search(api, pid, {"groups": []}, mode) == ["public.txt"]
    # Users and groups don't mix: a user named "legal" is not the group.
    assert search(api, pid, {"id": "legal"}, mode) == ["public.txt"]
    # With other filters too.
    assert search(api, pid, {"id": "ana@acme.com"}, mode,
                  filters={"external_ids": ["ana.txt", "legal.txt"]}) == ["ana.txt"]


def test_the_compact_keyword_index_keeps_permissions(api, corpus, monkeypatch):
    pid, ids = corpus
    index = KeywordIndexModel.create_instance(api.env.app.state.db_client, merge_chunks=1)
    assert index.merge_waiting() == 4
    # Not the short way for filters of a few chunks: read the merged index.
    monkeypatch.setattr(sys.modules["models.KeywordIndexModel"], "SCAN_CHUNKS", 0)

    everyone = ["ana.txt", "hidden.txt", "legal.txt", "public.txt"]
    for mode in ("keyword", "hybrid"):
        assert search(api, pid, mode=mode) == everyone
        assert search(api, pid, {"id": "ana@acme.com"}, mode) == ["ana.txt", "public.txt"]
        assert search(api, pid, {"id": "bob", "groups": ["legal"]}, mode) == \
            ["legal.txt", "public.txt"]
        assert search(api, pid, {"id": "stranger"}, mode) == ["public.txt"]

    # Access changes apply at once: they are not part of the index.
    call(api, "PATCH", f"/projects/{pid}/documents/{ids['public']}",
         json={"access": {"public": False}})
    assert search(api, pid, {"id": "stranger"}, "keyword") == []
    assert api.sql("select bool_and(keyword_merged) from documents") is True


def test_evaluation_searches_as_each_configs_user(api, corpus):
    pid, ids = corpus
    # The hidden draft answers the question; only an unrestricted search finds it.
    question = {"id": "draft", "query": "budget",
                "relevant": [{"document_id": ids["nobody"]}]}
    report = call(api, "POST", f"/projects/{pid}/evaluate", json={
        "questions": [question], "top_k": 20, "details": "all",
        "configs": [{"name": "everyone", "options": {"mode": "vector"}},
                    {"name": "ana", "options": {"mode": "vector",
                                                "user": {"id": "ana@acme.com"}}},
                    {"name": "legal", "options": {"mode": "vector",
                                                  "user": {"groups": ["legal"]}}}]})
    configs = {c["name"]: c for c in report["configs"]}
    seen = {name: sorted({r["file_name"] for r in c["details"][0]["results"]})
            for name, c in configs.items()}
    assert seen == {"everyone": ["ana.txt", "hidden.txt", "legal.txt", "public.txt"],
                    "ana": ["ana.txt", "public.txt"],
                    "legal": ["legal.txt", "public.txt"]}
    assert configs["everyone"]["metrics"]["hit_rate"] == 1.0
    assert configs["ana"]["metrics"]["hit_rate"] == 0.0
    assert configs["legal"]["metrics"]["hit_rate"] == 0.0

def test_retrieval_across_projects_and_bad_identities(api, corpus):
    pid, _ = corpus
    other = api.create_project("other")["project_id"]
    api.upload_one(other, raw=("other.txt", b"Another budget, for legal only."),
                   access=json.dumps({"groups": ["legal"]}))
    response = call(api, "POST", "/retrieve", json={
        "project_ids": [pid, other], "query": "budget", "top_k": 20,
        "user": {"groups": ["legal"]}})
    assert files(response) == ["legal.txt", "other.txt", "public.txt"]
    for user in ({}, {"id": ""}, {"groups": ["bad name"]}, {"id": "a", "role": "x"}):
        api.retrieve(pid, expect=422, query="budget", user=user)


def test_all_public_projects_skip_the_access_filter(api):
    pid = api.create_project("open")["project_id"]
    api.upload_one(pid, raw=("a.txt", b"An open budget."))
    assert search(api, pid, {"id": "anyone"}) == ["a.txt"]


def test_document_endpoints_hide_what_the_user_may_not_see(api, corpus):
    pid, ids = corpus

    def listed(**params):
        return sorted(d["file_name"] for d in api.documents(pid, **params)["documents"])

    assert listed() == ["ana.txt", "hidden.txt", "legal.txt", "public.txt"]
    assert listed(user="ana@acme.com") == ["ana.txt", "public.txt"]
    assert listed(groups=["legal", "eng"]) == ["legal.txt", "public.txt"]
    as_ana = api.documents(pid, user="ana@acme.com")
    assert as_ana["total"] == 2 and all(d["access"] is None for d in as_ana["documents"])

    base = f"/projects/{pid}/documents"
    for suffix in ("", "/chunks", "/parents"):
        call(api, "GET", f"{base}/{ids['legal']}{suffix}", params={"user": "ana@acme.com"},
             expect=404)
        call(api, "GET", f"{base}/{ids['legal']}{suffix}", params={"groups": "legal"})
        call(api, "GET", f"{base}/{ids['public']}{suffix}", params={"user": "ana@acme.com"})
    document = call(api, "GET", f"{base}/{ids['ana']}", params={"user": "ana@acme.com"})
    assert document["access"] is None
    assert call(api, "GET", f"{base}/{ids['ana']}")["access"]["users"] == ["ana@acme.com"]
    call(api, "GET", base, params={"groups": "bad name"}, expect=400)


# ------------------------- stored groups -------------------------

def test_stored_groups(api, corpus):
    pid, ids = corpus
    created = call(api, "PUT", "/access/groups/legal", expect=201,
                   json={"description": "Legal team", "members": ["bo", "cy", "bo"]})
    assert created["created"] is True and created["members"] == ["bo", "cy"]
    assert created["member_count"] == 2
    assert search(api, pid, {"id": "bo"}) == ["legal.txt", "public.txt"]

    # A sync sends the full list each time; omitting members keeps them.
    replaced = call(api, "PUT", "/access/groups/legal", json={"members": ["cy", "dee"]})
    assert replaced["created"] is False and replaced["members"] == ["cy", "dee"]
    assert replaced["description"] == "Legal team"
    kept = call(api, "PUT", "/access/groups/legal", json={"description": "Legal"})
    assert kept["members"] == ["cy", "dee"] and kept["description"] == "Legal"
    assert search(api, pid, {"id": "bo"}) == ["public.txt"]

    assert call(api, "POST", "/access/groups/legal/members",
                json={"users": ["bo", "cy"]})["changed"] == 1
    assert call(api, "POST", "/access/groups/legal/members/remove",
                json={"users": ["cy", "zed"]})["changed"] == 1
    assert call(api, "GET", "/access/groups/legal")["members"] == ["bo", "dee"]
    assert call(api, "GET", "/access/users/bo/groups") == {"user_id": "bo", "groups": ["legal"]}
    call(api, "PUT", "/access/groups/eng", expect=201, json={})
    listing = call(api, "GET", "/access/groups")
    assert [(g["name"], g["member_count"]) for g in listing["groups"]] == [("eng", 0),
                                                                          ("legal", 2)]
    assert listing["total"] == 2 and listing["groups"][0].get("members") is None

    # Deleting the group lets no one in through it (the access list keeps it).
    call(api, "DELETE", "/access/groups/legal", expect=204)
    assert search(api, pid, {"id": "bo"}) == ["public.txt"]
    for method, path, body in (("GET", "/access/groups/legal", None),
                               ("DELETE", "/access/groups/legal", None),
                               ("POST", "/access/groups/legal/members", {"users": ["a"]}),
                               ("POST", "/access/groups/legal/members/remove",
                                {"users": ["a"]})):
        call(api, method, path, expect=404, json=body)
    call(api, "PUT", "/access/groups/bad name", expect=400, json={})
    call(api, "PUT", "/access/groups/x", expect=422, json={"members": [""]})
    assert api.sql("select count(*) from access_group_members") == 0


# ------------------------- keys bound to a user -------------------------

@pytest.fixture
def auth(api, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_API_KEY)
    return {"Authorization": f"Bearer {ADMIN_API_KEY}"}


def test_keys_bound_to_a_user(api, auth):
    pid = call(api, "POST", "/projects", expect=201, headers=auth,
               json={"project_name": "bound"})["project_id"]
    for name, access in (("public.txt", None), ("ana.txt", {"users": ["ana@acme.com"]}),
                         ("legal.txt", {"groups": ["legal"]})):
        call(api, "POST", f"/projects/{pid}/documents/text", headers=auth, json={
            "items": [{"text": f"The budget in {name}.", "file_name": name,
                       **({"access": access} if access else {})}]})
    call(api, "PUT", "/access/groups/legal", expect=201, headers=auth,
         json={"members": ["ana@acme.com"]})

    created = call(api, "POST", "/auth/keys", expect=201, headers=auth,
                   json={"name": "ana", "scope": "read", "user_id": "ana@acme.com"})
    assert created["user_id"] == "ana@acme.com"
    ana = {"Authorization": f"Bearer {created['key']}"}
    call(api, "POST", "/auth/keys", expect=400, headers=auth,
         json={"name": "w", "scope": "write", "user_id": "ana@acme.com"})
    assert call(api, "GET", "/auth/me", headers=ana)["user_id"] == "ana@acme.com"

    body = {"query": "budget", "top_k": 20}
    # Ana with her stored group, whatever the request says.
    got = call(api, "POST", f"/projects/{pid}/retrieve", headers=ana, json=body)
    assert files(got) == ["ana.txt", "legal.txt", "public.txt"]
    got = call(api, "POST", f"/projects/{pid}/retrieve", headers=ana,
               json={**body, "user": {"id": "ana@acme.com"}})
    assert files(got) == ["ana.txt", "legal.txt", "public.txt"]
    for user in ({"id": "bo"}, {"groups": ["admins"]}):
        call(api, "POST", f"/projects/{pid}/retrieve", headers=ana, expect=403,
             json={**body, "user": user})
    call(api, "POST", "/retrieve", headers=ana, expect=403,
         json={**body, "project_ids": [pid], "user": {"id": "bo"}})

    documents = call(api, "GET", f"/projects/{pid}/documents", headers=ana)["documents"]
    assert len(documents) == 3 and all(d["access"] is None for d in documents)
    call(api, "PUT", "/access/groups/legal", headers=auth,
         json={"members": []})
    documents = call(api, "GET", f"/projects/{pid}/documents", headers=ana)["documents"]
    assert sorted(d["file_name"] for d in documents) == ["ana.txt", "public.txt"]
    call(api, "GET", f"/projects/{pid}/documents", headers=ana, expect=403,
         params={"user": "bo"})

    # Jobs (whose results name files) and admin endpoints are closed to it.
    call(api, "GET", f"/projects/{pid}/jobs", headers=ana, expect=403)
    call(api, "GET", "/access/groups", headers=ana, expect=403)
    call(api, "GET", f"/projects/{pid}/jobs", headers=auth)
