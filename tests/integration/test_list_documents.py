"""Listing and counting documents with filters (REST and MCP)."""
import json

import anyio
import pytest
from sqlalchemy import text

from mcp_client import mcp_client

pytestmark = pytest.mark.integration

DOCUMENTS = [
    # external_id, metadata, created_at, access
    ("s3://acme/legal/2026/lease.txt", {"team": "legal", "tags": ["a", "b"]}, "2026-03-31", None),
    ("s3://acme/legal/nda.txt", {"team": "legal", "year": 2026}, "2026-04-02", None),
    ("s3://acme/readme.txt", None, "2026-04-03", {"users": ["ana"]}),
    ("https://a.com/docs/x", {"team": None, "tags": []}, "2026-05-01", None),
    ("100%_real/a.md", {"team": "hr", "tags": ["a", "a"]}, "2026-05-02", None),
    ("100x_real/b.md", {"team": 7}, "2026-05-03", None),
    ("notes.txt", None, "2026-05-04", None),
]


@pytest.fixture
def corpus(api):
    pid = api.create_project("files")["project_id"]
    items = [{"text": f"The document {key}.", "external_id": key, "metadata": metadata or {},
              "file_name": key.rsplit("/", 1)[-1], **({"access": access} if access else {})}
             for key, metadata, _, access in DOCUMENTS]
    response = api.client.post(f"/api/v1/projects/{pid}/documents/text", json={"items": items})
    assert response.status_code == 200, response.text
    assert response.json()["counts"] == {"indexed": len(DOCUMENTS)}, response.text
    for key, _, created, _ in DOCUMENTS:
        with api.env.engine.begin() as connection:
            connection.execute(text("UPDATE documents SET created_at = :at WHERE project_id = "
                                    ":pid AND external_id = :key"),
                               {"at": f"{created}T00:30:00+00:00", "pid": pid, "key": key})
    return pid


def keys(api, pid, **params):
    body = api.documents(pid, **params)
    assert body["total"] == len(body["documents"])
    return {d["external_id"] for d in body["documents"]}


def counts(api, pid, by, expect=200, **params):
    response = api.client.get(f"/api/v1/projects/{pid}/documents/counts",
                              params={"by": by, **params})
    assert response.status_code == expect, response.text
    return response.json() if expect == 200 else response.json()["detail"]


def groups(api, pid, by, **params):
    return [(g["value"], g["documents"]) for g in counts(api, pid, by, **params)["groups"]]


def test_list_filters(api, corpus):
    pid = corpus
    legal = {"s3://acme/legal/2026/lease.txt", "s3://acme/legal/nda.txt"}
    assert keys(api, pid, folder="s3://acme/legal") == legal
    assert keys(api, pid, folder="s3://acme/legal/") == legal
    assert keys(api, pid, folder="s3://acme/leg") == set()  # whole names only
    assert keys(api, pid, folder="100%_real") == {"100%_real/a.md"}  # no wildcards
    assert len(keys(api, pid, folder="/")) == len(DOCUMENTS)

    assert keys(api, pid, created_after="2026-05-01", created_before="2026-05-03") == \
        {"https://a.com/docs/x", "100%_real/a.md"}
    # One end with a time zone, one without.
    assert keys(api, pid, created_after="2026-04-01",
                created_before="2026-04-03T00:00:00+00:00") == {"s3://acme/legal/nda.txt"}
    text_only = keys(api, pid, source=["text", "url"], file_extension=[".TXT", "md"])
    assert "notes.txt" in text_only
    assert keys(api, pid, source=["upload", "s3"]) == set()
    assert keys(api, pid, file_extension="pdf") == set()
    assert keys(api, pid, folder="s3://acme", metadata=json.dumps({"year": 2026})) == \
        {"s3://acme/legal/nda.txt"}


def test_counts(api, corpus):
    pid = corpus
    assert groups(api, pid, "folder") == [
        ("s3://acme", 3), ("100%_real", 1), ("100x_real", 1), ("https://a.com", 1), (None, 1)]
    assert groups(api, pid, "folder", folder="s3://acme") == [("s3://acme/legal", 2), (None, 1)]
    assert groups(api, pid, "folder", folder="s3://acme/legal/") == [
        ("s3://acme/legal/2026", 1), (None, 1)]
    assert groups(api, pid, "month") == [("2026-05", 4), ("2026-04", 2), ("2026-03", 1)]
    assert groups(api, pid, "source") == [("text", 7)]
    assert sum(n for _, n in groups(api, pid, "file_extension")) == 7
    assert groups(api, pid, "metadata") == [("team", 5), ("tags", 3), ("year", 1)]
    # A null value and a missing key count together; 7 stays a number.
    teams = groups(api, pid, "metadata.team")
    assert teams[:2] == [(None, 3), ("legal", 2)]
    assert sorted(teams[2:], key=str) == [("hr", 1), (7, 1)]
    # Once per item of a list, and once per document.
    assert groups(api, pid, "metadata.tags") == [(None, 5), ("a", 2), ("b", 1)]

    body = counts(api, pid, "folder", limit=2)
    assert (body["total"], body["groups_total"], len(body["groups"])) == (7, 5, 2)
    empty = counts(api, pid, "source", folder="nowhere")
    assert empty == {"by": "source", "total": 0, "groups": [], "groups_total": 0}


def test_counts_follow_permissions(api, corpus):
    pid = corpus
    assert groups(api, pid, "folder", folder="s3://acme", user="bob") == [("s3://acme/legal", 2)]
    assert counts(api, pid, "source", user="ana")["total"] == 7
    assert counts(api, pid, "source", groups=["legal"])["total"] == 6


def test_errors(api, corpus):
    pid = corpus
    assert "by must be one of" in counts(api, pid, "size", expect=400)
    counts(api, pid, "metadata.$x", expect=400)
    counts(api, pid, "metadata.", expect=400)
    counts(api, pid, "source", metadata="{nope", expect=400)
    counts(api, 999, "source", expect=404)
    dates = {"created_after": "2026-05-02", "created_before": "2026-05-01T00:00:00Z"}
    assert "earlier" in counts(api, pid, "source", expect=400, **dates)
    url = f"/api/v1/projects/{pid}/documents"
    assert api.client.get(url, params=dates).status_code == 400
    assert api.client.get(url, params={"source": "ftp"}).status_code == 422


def test_search_in_a_folder(api, corpus):
    def found(**filters):
        response = api.retrieve(corpus, query="document", top_k=20, filters=filters, **options)
        return {r["file_name"] for r in response["results"]}

    for mode in ("vector", "keyword", "hybrid"):
        options = {"mode": mode}
        assert found(folder="s3://acme/legal") == {"lease.txt", "nda.txt"}
        assert found(folder="s3://acme/legal/") == {"lease.txt", "nda.txt"}
        assert found(folder="s3://acme/leg") == set()
        assert found(folder="100%_real") == {"a.md"}
        assert found(folder="s3://acme", metadata={"year": 2026}) == {"nda.txt"}
        assert len(found(folder="/")) == len(DOCUMENTS)
        options["user"] = {"id": "bob"}
        assert found(folder="s3://acme") == {"lease.txt", "nda.txt"}  # not ana's readme


def test_search_with_mixed_date_formats(api, corpus):
    response = api.retrieve(corpus, query="document", top_k=20, filters={
        "created_after": "2026-04-01", "created_before": "2026-04-03T00:00:00Z"})
    assert {r["file_name"] for r in response["results"]} == {"nda.txt"}


def test_mcp_tool(api, corpus):
    async def main():
        async with mcp_client(api.env.app, "http://localhost:8000") as client:
            await client.initialize()
            top = await client.call("list_documents", {"project_id": corpus,
                                                       "count_by": "folder"})
            assert top["total"] == 7
            assert top["counts"][0] == {"value": "s3://acme", "documents": 3}
            listed = await client.call("list_documents", {
                "project_id": corpus, "folder": top["counts"][0]["value"],
                "metadata": {"team": "legal"}, "sources": ["text"],
                "created_after": "2026-04-01"})
            assert [d["external_id"] for d in listed["documents"]] == ["s3://acme/legal/nda.txt"]
            found = await client.call("search", {"query": "document", "top_k": 20,
                                                 "project_ids": [corpus],
                                                 "folder": "s3://acme/legal"})
            assert {r["file_name"] for r in found["results"]} == {"lease.txt", "nda.txt"}
            assert "by must be one of" in await client.error(
                "list_documents", {"project_id": corpus, "count_by": "size"})
    anyio.run(main)
