"""The MCP endpoint without a database: a stub REST API stands in for the
real one, to check that tools call it with the caller's key, that the
endpoint follows AUTH_ENABLED, and how results and errors come back."""
import re

import anyio
import pytest
from fastapi import FastAPI, HTTPException, Request

from controllers import Principal
from mcp_client import mcp_client
from models.enums import ApiKeyScopeEnum
from routes import mcp_server
from routes.mcp_server import (MCP_PATH, SHORT_CHARS, MCPEndpoint, _extract,
                               transport_security)
from utils.tokens import estimate_tokens

KEYS = {"read-key": ApiKeyScopeEnum.READ, "write-key": ApiKeyScopeEnum.WRITE}

# A page longer than a part, two short ones and an empty one.
LONG_SECTIONS = [
    {"page": page, "title": title,
     "text": " ".join(f"Sentence {page}.{i} says what the two sides agreed on." for i in range(n))}
    for page, title, n in ((1, "Terms", 40), (2, None, 3), (3, None, 0), (4, None, 10),
                           (5, None, 3))]


def stub_api(total_projects=1, documents=()):
    """An app with /mcp and stand-ins for the REST endpoints the tools call.
    ``app.seen`` records each REST request (path, headers, query, body)."""
    app = FastAPI()
    app.add_route(MCP_PATH, MCPEndpoint(), methods=["GET", "POST", "DELETE"])
    app.seen = []

    async def record(request: Request):
        body = await request.json() if request.method == "POST" else None
        app.seen.append({"path": request.url.path, "headers": dict(request.headers),
                         "query": dict(request.query_params), "body": body,
                         "query_list": request.query_params.multi_items()})
        return body

    @app.get("/api/v1/projects")
    async def projects(request: Request):
        await record(request)
        return {"projects": [{"project_id": 7, "project_name": "guide", "description": None,
                              "collection_name": "c7", "chunking": {}}],
                "total": total_projects, "page": 1, "page_size": 20}

    @app.post("/api/v1/retrieve")
    async def retrieve(request: Request):
        await record(request)
        return {"query": "q", "mode": "hybrid", "project_ids": [7],
                "documents": list(documents),
                "stats": {}, "warnings": ["a warning"],
                "results": [{"rank": 1, "score": 0.912345, "chunk_id": 3, "project_id": 7,
                             "document_id": 2, "file_name": "guide.pdf", "chunk_index": 0,
                             "text": "Cairo is the capital.", "context": "Before. Cairo is "
                             "the capital. After.", "metadata": {"page": 4},
                             "citation": "guide.pdf, page 4"}]}

    @app.get("/api/v1/projects/{project_id}/documents")
    async def list_documents(project_id: int, request: Request):
        await record(request)
        return {"documents": list(documents), "total": len(documents), "page": 1,
                "page_size": 50}

    @app.get("/api/v1/projects/{project_id}/documents/counts")
    async def count_documents(project_id: int, request: Request):
        await record(request)
        return {"by": request.query_params["by"], "total": 9, "groups_total": 5,
                "groups": [{"value": "legal", "documents": 6},
                           {"value": None, "documents": 3}]}

    @app.get("/api/v1/projects/{project_id}/documents/{document_id}")
    async def document(project_id: int, document_id: int, request: Request):
        await record(request)
        if document_id == 404:
            raise HTTPException(404, "Document 404 does not exist.")
        if document_id == 5:
            return {"document_id": 5, "file_name": "long.pdf", "status": "indexed",
                    "metadata": {"team": "legal"}, "page_unit": "page", "sections": LONG_SECTIONS}
        if document_id == 6:
            return {"document_id": 6, "file_name": "notes.txt", "status": "indexed",
                    "sections": [{"text": "A note."}]}
        return {"document_id": document_id, "file_name": "guide.pdf", "status": "indexed",
                "chunk_count": 2, "metadata": {}, "access": None,
                "sections": [{"page": 1, "text": "First page."},
                             {"page": 2, "title": "Luxor", "text": "Second page."},
                             {"page": 3, "text": "  "}]}

    @app.post("/api/v1/projects/{project_id}/documents/text")
    async def add_text(project_id: int, request: Request):
        await record(request)
        if request.headers.get("authorization") == "Bearer read-key":
            raise HTTPException(403, "This key has the 'read' scope; this endpoint needs "
                                     "'write'.")
        return {"project_id": project_id, "processing": "inline", "counts": {"indexed": 1},
                "warnings": [],
                "results": [{"file_name": "notes.md", "status": "indexed",
                             "document": {"document_id": 9, "chunk_count": 1}}]}

    @app.post("/api/v1/projects/{project_id}/documents/url")
    async def add_urls(project_id: int, request: Request):
        await record(request)
        raise HTTPException(422, [{"loc": ["body", "urls", 0], "msg": "Not a URL"}])

    return app


def run(app, scenario, base_url="http://localhost:8000"):
    async def main():
        async with mcp_client(app, base_url) as client:
            await scenario(client)
    anyio.run(main)


class FakeAuth:
    def authenticate(self, key, admin_key):
        scope = KEYS.get(key)
        return Principal(scope=scope) if scope else None


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(mcp_server, "get_auth_controller", lambda request: FakeAuth())


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


# ------------------------- the endpoint -------------------------

def test_the_app_serves_mcp():
    import main
    assert any(getattr(route, "path", None) == MCP_PATH for route in main.app.routes)


def test_tools_and_instructions():
    app = stub_api()

    async def scenario(client):
        info = await client.initialize()
        assert info["serverInfo"]["name"] == "pagelore"
        assert "search" in info["instructions"]
        tools = {tool["name"]: tool for tool in await client.tools()}
        assert set(tools) == {"list_projects", "search", "list_documents", "read_document",
                              "add_text", "add_urls", "get_job"}
        assert tools["search"]["annotations"]["readOnlyHint"] is True
        assert tools["add_text"]["annotations"]["readOnlyHint"] is False
        assert tools["search"]["inputSchema"]["required"] == ["query"]

    run(app, scenario)


def test_without_authentication_no_key_is_needed():
    app = stub_api()

    async def scenario(client):
        projects = await client.call("list_projects")
        assert projects == {"projects": [{"project_id": 7, "project_name": "guide"}],
                            "total": 1, "page": 1}

    run(app, scenario)
    assert "authorization" not in app.seen[0]["headers"]


def test_without_authentication_only_localhost_may_call():
    # A web page can't reach a local server through another host name.
    app = stub_api()

    async def scenario(client):
        response = await client.post("tools/list")
        assert response.status_code == 421

    run(app, scenario, base_url="http://evil.example")


def test_with_authentication_a_key_is_required(auth_on):
    app = stub_api()

    async def scenario(client):
        missing = await client.post("tools/list")
        assert missing.status_code == 401 and "API key is required" in missing.text
        assert missing.headers["www-authenticate"] == "Bearer"
        wrong = await client.post("tools/list", headers=bearer("nope"))
        assert wrong.status_code == 401 and "Invalid or expired" in wrong.text
        assert len(await client.tools(headers=bearer("read-key"))) == 7

    run(app, scenario, base_url="http://pagelore.example.com")  # any host, with a key
    assert app.seen == []


@pytest.mark.parametrize("headers", [bearer("write-key"), {"X-API-Key": "write-key"}])
def test_the_key_is_passed_to_the_rest_api(auth_on, headers):
    app = stub_api()

    async def scenario(client):
        await client.call("list_projects", headers=headers)

    run(app, scenario)
    sent = app.seen[0]["headers"]
    for name, value in headers.items():
        assert sent[name.lower()] == value


def test_the_rest_api_decides_what_a_key_may_do(auth_on):
    app = stub_api()

    async def scenario(client):
        error = await client.error("add_text", {"project_id": 7, "text": "Notes."},
                                   headers=bearer("read-key"))
        assert error.endswith("403: This key has the 'read' scope; this endpoint needs "
                              "'write'.")
        added = await client.call("add_text", {"project_id": 7, "text": "Notes.",
                                               "file_name": "notes.md", "format": "markdown",
                                               "metadata": {"team": "a"}},
                                  headers=bearer("write-key"))
        assert added == {"project_id": 7, "processing": "inline", "counts": {"indexed": 1},
                         "results": [{"file_name": "notes.md", "status": "indexed",
                                      "document_id": 9, "chunk_count": 1}]}

    run(app, scenario)
    assert app.seen[-1]["body"] == {"items": [{"text": "Notes.", "format": "markdown",
                                               "file_name": "notes.md"}],
                                    "metadata": {"team": "a"}}


def test_mcp_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("MCP_ENABLED", "false")
    app = stub_api()

    async def scenario(client):
        response = await client.post("tools/list")
        assert response.status_code == 404 and "MCP_ENABLED" in response.text

    run(app, scenario)


@pytest.mark.parametrize("auth, hosts, protected, allowed", [
    (False, "", True, ["localhost:*", "127.0.0.1:*"]),
    (True, "", False, None),
    (True, "pagelore.example.com", True, ["pagelore.example.com"]),
    (False, " a.example , b.example:8000 ", True, ["a.example", "b.example:8000"]),
    (False, "*", False, None),
])
def test_allowed_hosts(auth, hosts, protected, allowed):
    from types import SimpleNamespace
    security = transport_security(SimpleNamespace(AUTH_ENABLED=auth, MCP_ALLOWED_HOSTS=hosts))
    assert security.enable_dns_rebinding_protection is protected
    for host in allowed or []:
        assert host in security.allowed_hosts
        assert f"https://{host}" in security.allowed_origins


# ------------------------- tools -------------------------

def test_search_every_project_and_short_results():
    app = stub_api()

    async def scenario(client):
        found = await client.call("search", {"query": "capital of Egypt", "neighbors": 1,
                                             "file_extensions": ["pdf"], "user": "u1",
                                             "groups": ["staff"]})
        assert found == {"query": "capital of Egypt", "mode": "hybrid", "warnings": ["a warning"],
                         "results": [{"rank": 1, "score": 0.9123,
                                      "citation": "guide.pdf, page 4",
                                      "text": "Before. Cairo is the capital. After.",
                                      "project_id": 7, "document_id": 2,
                                      "file_name": "guide.pdf", "chunk_id": 3}]}

    run(app, scenario)
    assert [seen["path"] for seen in app.seen] == ["/api/v1/projects", "/api/v1/retrieve"]
    assert app.seen[1]["body"] == {"query": "capital of Egypt", "project_ids": [7],
                                   "mode": "hybrid", "top_k": 5, "neighbors": 1,
                                   "filters": {"file_extensions": ["pdf"]},
                                   "user": {"id": "u1", "groups": ["staff"]}}


def test_search_passes_its_options_on():
    app = stub_api()
    options = {"mode": "vector", "rerank": True, "max_per_document": 1}
    filters = {"document_ids": [2], "folder": "s3://acme/legal", "sources": ["url", "s3"],
               "created_after": "2026-01-01",
               "created_before": "2026-02-01T10:00:00Z",
               "metadata": {"year": {"$gte": 2024}, "$not": {"draft": True}}}

    async def scenario(client):
        await client.call("search", {"query": "x", "project_ids": [7], **options, **filters})
        await client.call("search", {"query": "x", "project_ids": [7], "rerank": False})

    run(app, scenario)
    base = {"query": "x", "project_ids": [7], "mode": "hybrid", "top_k": 5, "neighbors": 0}
    assert app.seen[0]["body"] == {**base, **options, "filters": filters}
    assert app.seen[1]["body"] == {**base, "rerank": False}


def test_search_shows_each_documents_date_source_and_metadata():
    app = stub_api(documents=[{
        "document_id": 2, "project_id": 7, "file_name": "guide.pdf", "source": "url",
        "source_uri": "https://example.com/guide.pdf", "external_id": None, "version": 1,
        "created_at": "2026-01-02T03:04:05Z", "metadata": {"team": "travel"},
        "document_metadata": {"producer": "x"}, "hits": 1, "best_score": 0.9}])

    async def scenario(client):
        found = await client.call("search", {"query": "x"})
        assert found["documents"] == [{
            "document_id": 2, "source": "url", "source_uri": "https://example.com/guide.pdf",
            "created_at": "2026-01-02T03:04:05Z", "metadata": {"team": "travel"}}]
        assert "documents" not in await client.call("search", {"query": "x", "short": True})

    run(app, scenario)


def test_search_shows_which_document_is_current():
    app = stub_api(documents=[{
        "document_id": 2, "source": "upload", "created_at": "2026-01-02T03:04:05Z",
        "content_date": "2025-01-10T00:00:00Z", "metadata": {},
        "document_metadata": {"record_type": "ticket", "date": "2025-01-01T00:00:00Z",
                              "last_date": "2025-01-10T00:00:00Z"},
        "replaced_by": [{"document_id": 9, "file_name": "new.pdf", "content_date": None}]}])

    async def scenario(client):
        (document,) = (await client.call("search", {"query": "x"}))["documents"]
        assert document == {
            "document_id": 2, "source": "upload", "created_at": "2026-01-02T03:04:05Z",
            "content_date": "2025-01-10T00:00:00Z",
            "metadata": {"record_type": "ticket", "date": "2025-01-01T00:00:00Z"},
            "replaced_by": [{"document_id": 9, "file_name": "new.pdf"}]}
        (result,) = (await client.call("search", {"query": "x", "short": True}))["results"]
        assert result["content_date"] == "2025-01-10T00:00:00Z"
        assert result["replaced_by"] == [9]

    run(app, scenario)


def test_short_search_results():
    app = stub_api()

    async def scenario(client):
        found = await client.call("search", {"query": "capital", "short": True, "neighbors": 2})
        assert found["results"] == [{"score": 0.9123, "citation": "guide.pdf, page 4",
                                     "text": "Cairo is the capital.", "project_id": 7,
                                     "document_id": 2}]

    run(app, scenario)
    assert app.seen[-1]["body"]["neighbors"] == 0


def test_extracts_show_the_words_of_the_query():
    filler = "Nothing to see in this sentence. " * 40
    text = f"{filler}The Refunds are paid within\n 14 days. {filler}"
    extract = _extract(text, "when is a refund paid?")
    assert "The Refunds are paid within 14 days." in extract
    assert extract.startswith("…") and extract.endswith("…")
    assert len(extract) <= SHORT_CHARS + 2
    assert set(extract.strip("…").split()) <= set(text.split())  # no cut words

    # The rarer word decides between two places.
    text = f"paid paid. {filler} The refund. {filler} paid"
    assert "refund" in _extract(text, "refund paid")

    assert _extract("Short  text.", "refund") == "Short text."
    assert _extract(filler, "refund").startswith("Nothing to see")
    ending = _extract(f"{filler}last refund", "refund")
    assert ending.endswith("last refund") and ending.startswith("…")


def test_extracts_in_other_scripts():
    filler = "هذه جملة عادية لا تفيد. " * 40
    assert "الاسترداد خلال أسبوعين" in _extract(f"{filler}الاسترداد خلال أسبوعين. {filler}",
                                                "متى يتم الاسترداد؟")
    unspaced = _extract("返" * 1000, "返金")
    assert unspaced == "返" * SHORT_CHARS + "…"


def test_results_are_compact_json():
    app = stub_api()

    async def scenario(client):
        result = await client.call_raw("search", {"query": "القاهرة"})
        text = result["content"][0]["text"]
        assert "\n" not in text and '"query":"القاهرة"' in text
        assert result.get("structuredContent") is None

    run(app, scenario)


def test_search_asks_for_projects_when_there_are_many():
    app = stub_api(total_projects=21)

    async def scenario(client):
        error = await client.error("search", {"query": "x"})
        assert "There are 21 projects; pass project_ids" in error
        await client.call("search", {"query": "x", "project_ids": [7], "mode": "keyword"})

    run(app, scenario)
    assert app.seen[-1]["body"]["mode"] == "keyword"


def test_read_document_text_by_section():
    app = stub_api()

    async def scenario(client):
        document = await client.call("read_document", {"project_id": 7, "document_id": 2,
                                                       "user": "u1"})
        assert document == {"document_id": 2, "file_name": "guide.pdf", "status": "indexed",
                            "chunk_count": 2, "text": "## Page 1\n\nFirst page.\n\n"
                                                      "## Page 2 · Luxor\n\nSecond page."}
        error = await client.error("read_document", {"project_id": 7, "document_id": 404})
        assert error.endswith("404: Document 404 does not exist.")

    run(app, scenario)
    assert app.seen[0]["query"] == {"with_sections": "true", "user": "u1"}


def test_read_document_in_parts():
    app = stub_api()
    parts = []

    async def scenario(client):
        start = 0
        while start is not None:
            part = await client.call("read_document", {
                "project_id": 7, "document_id": 5, "max_tokens": 200, "start": start,
                "user": "u1"})
            parts.append(part)
            start = part.get("next_start")

    run(app, scenario)
    assert len(parts) > 3
    assert all(estimate_tokens(part["text"]) <= 200 for part in parts)
    # Only the first part describes the document.
    assert parts[0]["metadata"] == {"team": "legal"}
    assert set(parts[1]) == {"document_id", "file_name", "text", "total_tokens", "next_start"}
    assert len({part["total_tokens"] for part in parts}) == 1
    # Nothing is lost or repeated, and no sentence is cut.
    read = " ".join(re.sub(r"## Page.*", "", part["text"]) for part in parts)
    assert read.split() == " ".join(s["text"] for s in LONG_SECTIONS).split()
    assert all(part["text"].endswith(".") for part in parts)
    # A part that starts inside a page says which.
    assert parts[1]["text"].startswith("## Page 1 · Terms (continued)\n\nSentence ")
    # A part ends before a page when one starts near the limit.
    assert any(part["text"].startswith("## Page 4\n\n") for part in parts)
    assert all(request["query"]["user"] == "u1" for request in app.seen)


def test_read_document_from_a_page():
    app = stub_api()

    async def scenario(client):
        async def read(document_id=5, call=client.call, **options):
            return await call("read_document", {"project_id": 7, "document_id": document_id,
                                                **options})

        part = await read(page=4)
        assert part["text"].startswith("## Page 4\n\n") and "next_start" not in part
        assert part["metadata"] == {"team": "legal"} and part["total_tokens"] > 500
        assert (await read(page=3))["text"] == part["text"]  # page 3 has no text
        assert "There is no page 9; the last page with text is 5." in await read(
            page=9, call=client.error)
        assert "no page numbers" in await read(6, page=1, call=client.error)
        assert "start or page, not both" in await read(page=2, start=5, call=client.error)
        assert "past the end" in await read(start=10**6, call=client.error)

    run(app, scenario)


def test_validation_errors_name_the_field():
    app = stub_api()

    async def scenario(client):
        error = await client.error("add_urls", {"project_id": 7, "urls": ["nope"]})
        assert error == "Error executing tool add_urls: 422: urls.0: Not a URL"

    run(app, scenario)


def test_tool_arguments_are_checked_before_the_api_is_called():
    app = stub_api()

    async def scenario(client):
        await client.error("search", {"query": ""})
        await client.error("search", {"query": "x", "top_k": 500})
        await client.error("search", {"query": "x", "max_per_document": 0})
        await client.error("search", {"query": "x", "sources": ["email"]})

    run(app, scenario)
    assert app.seen == []


def test_list_documents_passes_the_filters_and_keeps_entries_short():
    plain = {"document_id": 1, "file_name": "a.txt", "external_id": "a.txt", "version": 1,
             "status": "indexed", "source": "upload", "chunk_count": 2, "metadata": {}}
    app = stub_api(documents=[
        plain,
        {**plain, "document_id": 2, "external_id": "hr/a.txt", "version": 3, "status": "failed",
         "error": "Empty file."},
        {**plain, "document_id": 3, "source": "url", "source_uri": "https://a.com/x",
         "external_id": "https://a.com/x"}])

    async def scenario(client):
        listed = await client.call("list_documents", {
            "project_id": 7, "folder": "hr", "file_extensions": ["pdf", "docx"],
            "sources": ["upload"], "created_after": "2026-01-01", "metadata": {"team": "hr"}})
        assert listed["total"] == 3
        assert listed["documents"] == [
            {"document_id": 1, "file_name": "a.txt", "source": "upload", "chunk_count": 2},
            {"document_id": 2, "file_name": "a.txt", "source": "upload", "chunk_count": 2,
             "external_id": "hr/a.txt", "version": 3, "status": "failed",
             "error": "Empty file."},
            {"document_id": 3, "file_name": "a.txt", "source": "url", "chunk_count": 2,
             "source_uri": "https://a.com/x"}]
        assert app.seen[-1]["query_list"] == [
            ("page", "1"), ("page_size", "50"), ("folder", "hr"), ("file_extension", "pdf"),
            ("file_extension", "docx"), ("source", "upload"), ("created_after", "2026-01-01"),
            ("metadata", '{"team": "hr"}')]

    run(app, scenario)


def test_list_documents_counts():
    app = stub_api()

    async def scenario(client):
        counted = await client.call("list_documents", {
            "project_id": 7, "count_by": "metadata.team", "status": "indexed"})
        assert counted == {"total": 9, "count_by": "metadata.team", "groups_not_shown": 3,
                           "counts": [{"value": "legal", "documents": 6},
                                      {"value": None, "documents": 3}]}
        assert app.seen[-1]["path"].endswith("/documents/counts")
        assert app.seen[-1]["query"] == {"by": "metadata.team", "status": "indexed"}

    run(app, scenario)
