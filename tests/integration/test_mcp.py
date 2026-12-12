"""The MCP endpoint end to end, with the real REST API behind its tools:
without authentication, and with API keys (scopes, projects, bound users)."""
import json

import anyio
import pytest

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
        assert "Valley of the Kings" in read["text"] and read["truncated"] is False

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

        # The same key in X-API-Key works too.
        projects = await client.call("list_projects", headers={"X-API-Key": keys["write"]})
        assert projects["total"] == 2

    # With a key required, any host name may be used.
    run(api.env.app, scenario, base_url="http://pagelore.example.com")


def test_tool_results_are_json_text(api):
    api.create_project("guide")

    async def scenario(client):
        result = await client.call_raw("list_projects")
        assert result["content"][0]["type"] == "text"
        assert json.loads(result["content"][0]["text"])["total"] == 1

    run(api.env.app, scenario)
