"""The MCP endpoint end to end, with the real REST API behind its tools:
without authentication, and with API keys (scopes, projects, bound users)."""
import json

import anyio
import pytest
from sqlalchemy import text

from mcp_client import mcp_client

ADMIN_API_KEY = "pl_test-admin-key-0123456789abcdefghijklmnop"
V1 = "/api/v1"


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def run(app, scenario, base_url="http://localhost:8000"):
    async def main():
        async with mcp_client(app, base_url) as client:
            await scenario(client)
    anyio.run(main)


def test_without_authentication(api):
    project_id = api.create_project("guide")["project_id"]
    document = api.upload_one(project_id, "notes.txt")

    async def scenario(client):
        projects = await client.call("list_projects")
        assert [p["project_name"] for p in projects["projects"]] == ["guide"]

        found = await client.call("search", {"query": "chunking search quality"})
        assert found["results"][0]["document_id"] == document["document_id"]
        assert found["results"][0]["citation"].startswith("notes.txt")
        assert "chunking matters" in found["results"][0]["text"]

        added = await client.call("add_text", {"project_id": project_id,
                                               "file_name": "luxor.md", "format": "markdown",
                                               "text": "# Luxor\n\nLuxor has the Valley of the "
                                                       "Kings."})
        assert added["results"][0]["status"] == "indexed"
        new_id = added["results"][0]["document_id"]

        documents = await client.call("list_documents", {"project_id": project_id})
        assert {d["file_name"] for d in documents["documents"]} == {"notes.txt", "luxor.md"}

        read = await client.call("read_document", {"project_id": project_id,
                                                   "document_id": new_id})
        assert "Valley of the Kings" in read["text"] and "next_start" not in read

        found = await client.call("search", {"query": "Valley of the Kings",
                                             "project_ids": [project_id], "top_k": 1})
        assert found["results"][0]["file_name"] == "luxor.md"

        missing = await client.error("read_document", {"project_id": project_id,
                                                       "document_id": 999})
        assert "404" in missing

    run(api.env.app, scenario)


@pytest.fixture
def keys(api, monkeypatch):
    """Authentication on; two projects (one with a document only ana may
    see) and keys of each kind."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_API_KEY)
    admin = bearer(ADMIN_API_KEY)
    client = api.client

    def post(path, expect=201, **body):
        response = client.post(f"{V1}{path}", json=body, headers=admin)
        assert response.status_code == expect, response.text
        return response.json()

    open_id = post("/projects", project_name="open")["project_id"]
    other_id = post("/projects", project_name="other")["project_id"]
    post(f"/projects/{open_id}/documents/text", expect=200, items=[
        {"text": "The museum opens at nine.", "file_name": "public.txt"},
        {"text": "The museum safe code is 4711.", "file_name": "ana.txt",
         "access": {"users": ["ana"]}}])

    def key(scope, **body):
        return post("/auth/keys", name=scope, scope=scope, **body)["key"]

    return {"open": open_id, "other": other_id,
            "write": key("write"),
            "read_open": key("read", project_ids=[open_id]),
            "bob": key("read", user_id="bob"),
            "ana": key("read", user_id="ana")}


def test_with_authentication(api, keys):
    open_id, other_id = keys["open"], keys["other"]

    async def scenario(client):
        # No key, or a wrong one: refused before any tool runs.
        assert (await client.post("tools/list")).status_code == 401
        assert (await client.post("tools/list", headers=bearer("pl_nope"))).status_code == 401

        # The ADMIN_API_KEY and write keys can do everything.
        for key in (ADMIN_API_KEY, keys["write"]):
            projects = await client.call("list_projects", headers=bearer(key))
            assert projects["total"] == 2

        # A read key limited to one project: only that project, and no writing.
        read = bearer(keys["read_open"])
        projects = await client.call("list_projects", headers=read)
        assert [p["project_id"] for p in projects["projects"]] == [open_id]
        found = await client.call("search", {"query": "museum"}, headers=read)
        assert {r["project_id"] for r in found["results"]} == {open_id}
        denied = await client.error("search", {"query": "museum", "project_ids": [other_id]},
                                    headers=read)
        assert "403" in denied and f"project {other_id}" in denied
        denied = await client.error("add_text", {"project_id": open_id, "text": "x"},
                                    headers=read)
        assert "403" in denied and "'write'" in denied

        # Keys bound to a user find only what that user may see.
        bob = await client.call("search", {"query": "museum safe code",
                                           "project_ids": [open_id]},
                                headers=bearer(keys["bob"]))
        assert {r["file_name"] for r in bob["results"]} == {"public.txt"}
        ana = await client.call("search", {"query": "museum safe code",
                                           "project_ids": [open_id]},
                                headers=bearer(keys["ana"]))
        assert "ana.txt" in {r["file_name"] for r in ana["results"]}
        impersonate = await client.error("search", {"query": "safe", "project_ids": [open_id],
                                                    "user": "ana"},
                                         headers=bearer(keys["bob"]))
        assert "403" in impersonate
        listed = await client.call("list_documents", {"project_id": open_id},
                                   headers=bearer(keys["bob"]))
        assert [d["file_name"] for d in listed["documents"]] == ["public.txt"]
        hidden = {"project_id": open_id, "start": 5, "document_id": next(
            r["document_id"] for r in ana["results"] if r["file_name"] == "ana.txt")}
        assert "404" in await client.error("read_document", hidden,
                                           headers=bearer(keys["bob"]))
        part = await client.call("read_document", hidden, headers=bearer(keys["ana"]))
        assert part["text"].endswith("useum safe code is 4711.")

        # The same key in X-API-Key works too.
        projects = await client.call("list_projects", headers={"X-API-Key": keys["write"]})
        assert projects["total"] == 2

    # With a key required, any host name may be used.
    run(api.env.app, scenario, base_url="http://pagelore.example.com")


def test_reading_a_long_document_in_parts(api):
    project_id = api.create_project("rules")["project_id"]
    chapters = ["\n\n".join(f"Rule {chapter}.{n} says that parcels are checked.\n"
                            f"القاعدة {chapter}.{n} تنص على فحص الطرود." for n in range(60))
                for chapter in range(1, 5)]
    response = api.client.post(f"{V1}/projects/{project_id}/documents/text", json={"items": [
        {"text": "\n\n".join(chapters), "file_name": "rules.txt", "metadata": {"year": 2024}}]})
    assert response.status_code == 200, response.text
    document_id = response.json()["results"][0]["document"]["document_id"]

    async def scenario(client):
        async def read(**options):
            return await client.call("read_document", {
                "project_id": project_id, "document_id": document_id, **options})

        whole = await read(max_tokens=50_000)
        assert whole["text"].count("parcels") == 240 and "next_start" not in whole
        parts, start = [], 0
        while start is not None:
            parts.append(await read(max_tokens=1500, start=start))
            start = parts[-1].get("next_start")
        assert len(parts) > 3
        assert "\n\n".join(part["text"] for part in parts) == whole["text"]
        assert parts[0]["metadata"] == {"year": 2024}
        assert parts[0]["total_tokens"] == parts[-1]["total_tokens"] > 1500 * 3

    run(api.env.app, scenario)


def test_search_options(api, make_reranker):
    project_id = api.create_project("shop")["project_id"]
    items = [{"text": " ".join(f"Refund rule {n}: parcels sent back in week {n} are paid."
                               for n in range(200)),
              "file_name": "rules.txt", "metadata": {"team": "sales", "year": 2023}},
             {"text": "A refund is paid within 14 days.", "file_name": "new.txt",
              "metadata": {"team": "sales", "year": 2026}},
             {"text": "The engine needs oil; no refund for that.", "file_name": "engine.txt"}]
    for item in items:
        response = api.client.post(f"{V1}/projects/{project_id}/documents/text",
                                   json={"items": [item]})
        assert response.status_code == 200, response.text
    api.upload_one(project_id, raw=("upload.txt", b"Uploaded: how a refund is paid."))
    with api.env.engine.begin() as connection:
        connection.execute(text("UPDATE documents SET created_at = '2020-05-01' "
                                "WHERE file_name = 'rules.txt'"))

    async def scenario(client):
        async def search(**options):
            return await client.call("search", {"query": "refund paid", "mode": "hybrid",
                                                "top_k": 10, **options})

        def files(found):
            return {r["file_name"] for r in found["results"]}

        everything = await search()
        names = [r["file_name"] for r in everything["results"]]
        assert names.count("rules.txt") > 1
        documents = {d["document_id"]: d for d in everything["documents"]}
        assert set(documents) == {r["document_id"] for r in everything["results"]}
        assert {"team": "sales", "year": 2026} in [d.get("metadata")
                                                   for d in documents.values()]

        one_each = await search(max_per_document=1)
        assert len(one_each["results"]) == len(files(one_each)) == 4
        assert files(await search(sources=["upload"])) == {"upload.txt"}
        assert files(await search(created_before="2021-01-01")) == {"rules.txt"}
        assert files(await search(created_after="2021-01-01T00:00:00Z",
                                  sources=["text"])) == {"new.txt", "engine.txt"}
        assert files(await search(metadata={"team": "sales",
                                            "year": {"$gte": 2024}})) == {"new.txt"}

        short = await search(short=True)
        assert all(len(r["text"]) <= 302 and "efund" in r["text"] for r in short["results"])
        assert len(json.dumps(short)) < len(json.dumps(everything)) / 2

        # Mistakes come back in words the agent can act on.
        failed = await client.error("search", {"query": "x", "created_after": "last week"})
        assert "422: filters.created_after" in failed
        failed = await client.error("search", {"query": "x", "metadata": {"a": {"$like": "b"}}})
        assert "422: filters.metadata" in failed
        failed = await client.error("search", {"query": "x", "rerank": True})
        assert "409: No reranker is configured" in failed

        api.env.app.state.reranker_client = make_reranker(
            lambda query, text: 0.9 if "engine" in text.lower() else 0.1)
        reranked = await search(rerank=True)
        assert reranked["results"][0]["file_name"] == "engine.txt"

    run(api.env.app, scenario)


def test_tool_results_are_json_text(api):
    api.create_project("guide")

    async def scenario(client):
        result = await client.call_raw("list_projects")
        assert result["content"][0]["type"] == "text"
        assert json.loads(result["content"][0]["text"])["total"] == 1

    run(api.env.app, scenario)
