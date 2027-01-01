"""The MCP server: Pagelore's search and ingestion as tools for AI agents
(Claude, Cursor, any MCP client), at ``/mcp`` (Streamable HTTP).

Each tool calls the REST API inside this process with the caller's own
credentials, so MCP follows the same rules as the REST API:

* with ``AUTH_ENABLED=false`` anyone who can reach the server can use every
  tool;
* with it on, a request without a valid API key is refused (401) before MCP
  sees it, and each tool runs with the key's scope (a ``read`` key can search
  but not add documents), its projects, and its bound user (who only finds
  the documents they may see).

The server is stateless: every request stands on its own, so any replica can
answer it. It runs with the app (started and stopped by its lifespan).
"""
import contextvars
import functools
import json
import logging
import re
import time
from collections import Counter
from contextlib import asynccontextmanager
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

import httpx
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from utils import metrics, tracing
from utils.config import get_settings
from utils.record_fields import RECORD_FIELDS, RECORD_TYPE
from utils.tokens import estimate_tokens, token_cut
from .auth import auth_failed
from .dependencies import get_auth_controller

MCP_PATH = "/mcp"
# Hosts a local server is reached by. With authentication off, MCP requests
# must name one of them (unless MCP_ALLOWED_HOSTS says otherwise), so a web
# page can't reach a local server through DNS rebinding.
LOCAL_HOSTS = ("localhost:*", "127.0.0.1:*", "[::1]:*", "localhost", "127.0.0.1", "[::1]")
# Request headers that carry the API key, passed on to the REST API.
CREDENTIAL_HEADERS = ("authorization", "x-api-key")
# search without project_ids searches every project the caller can use, up to
# the most POST /retrieve takes at once.
MAX_SEARCH_PROJECTS = 20
# read_document returns about this many tokens of text at a time.
DEFAULT_READ_TOKENS = 5_000
# The most of a section's title repeated when a part starts inside it.
CONTINUED_CHARS = 120
# search with short=true cuts each passage to about this much text.
SHORT_CHARS = 300

INSTRUCTIONS = """\
Pagelore is a document search service. Its documents are grouped in projects.

- list_projects shows the projects you can use; search finds the passages most
  relevant to a question, each with a citation (file, page, section).
- For a question that needs several documents, search with short=true, a higher
  top_k and max_per_document=1, then search again inside the documents that
  matter (document_ids) for their full passages. Try other words when a
  search misses.
- list_documents lists or counts every document of a kind (folder, type,
  source, date, metadata), for "all" and "how many" questions.
- When results disagree, compare content_date (when the document last changed)
  and replaced_by (the documents that replace it): answer from the current one
  and say what the older one says. created_at is only when a document was
  added to Pagelore.
- Quote or cite the `citation` of the results you use. When the passages are
  not enough, read_document reads the document from its start or from a page,
  a part at a time.
- add_text and add_urls add documents (they need a key that may write).
"""

# The REST API app and the caller's credentials, for the tools of the request
# being handled (set by MCPEndpoint; copied into the tasks MCP starts for it).
_call_context: contextvars.ContextVar = contextvars.ContextVar("pagelore_mcp_call")


# ------------------------- the endpoint -------------------------

def transport_security(settings) -> TransportSecuritySettings:
    """Which Host (and Origin) headers MCP requests may carry:
    MCP_ALLOWED_HOSTS when set ("*" = any), else only localhost when
    authentication is off, and any host when it is on (a key is needed)."""
    hosts = [h.strip() for h in (settings.MCP_ALLOWED_HOSTS or "").split(",") if h.strip()]
    if "*" in hosts or (not hosts and settings.AUTH_ENABLED):
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    hosts = hosts or list(LOCAL_HOSTS)
    origins = [f"{scheme}://{host}" for host in hosts for scheme in ("http", "https")]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                     allowed_hosts=hosts, allowed_origins=origins)


def _error(status_code: int, message: str, **headers) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status_code, headers=headers or None)


def _api_key(request: Request) -> str:
    key = request.headers.get("x-api-key") or ""
    if not key:
        scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            key = credentials
    return key.strip()


class MCPEndpoint:
    """The ASGI app at ``/mcp``: checks the API key as the REST API does,
    then hands the request to the running MCP session manager."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        settings = get_settings()
        manager = getattr(request.app.state, "mcp_session_manager", None)
        if manager is None:
            response = (_error(404, "The MCP server is off (MCP_ENABLED=false).")
                        if not settings.MCP_ENABLED else
                        _error(503, "The MCP server is not running yet."))
            return await response(scope, receive, send)
        if settings.AUTH_ENABLED:
            key = _api_key(request)
            unauthorized = {"WWW-Authenticate": "Bearer"}
            if not key:
                auth_failed("missing_key")
                return await _error(401, "An API key is required: send `Authorization: Bearer "
                                         "<key>` or `X-API-Key: <key>`.",
                                    **unauthorized)(scope, receive, send)
            principal = await run_in_threadpool(get_auth_controller(request).authenticate, key,
                                                settings.ADMIN_API_KEY)
            if principal is None:
                auth_failed("invalid_key")
                return await _error(401, "Invalid or expired API key.",
                                    **unauthorized)(scope, receive, send)
        credentials = {name: request.headers[name] for name in CREDENTIAL_HEADERS
                       if name in request.headers}
        token = _call_context.set((request.app, credentials))
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            _call_context.reset(token)


@asynccontextmanager
async def run_mcp(app: FastAPI, settings=None):
    """Run the MCP server while the app runs (from its lifespan). A new
    session manager each time, since one can only be run once."""
    settings = settings or get_settings()
    if not settings.MCP_ENABLED:
        app.state.mcp_session_manager = None
        yield
        return
    server = build_server(settings)
    server.streamable_http_app(streamable_http_path=MCP_PATH, stateless_http=True,
                               json_response=True,
                               transport_security=transport_security(settings))
    manager = server.session_manager
    async with manager.run():
        app.state.mcp_session_manager = manager
        try:
            yield
        finally:
            app.state.mcp_session_manager = None


# ------------------------- calling the REST API -------------------------

def _error_detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail", response.text)
    except (ValueError, AttributeError):
        detail = response.text
    if isinstance(detail, list):  # validation errors
        detail = "; ".join(
            f"{'.'.join(str(p) for p in error.get('loc', [])[1:]) or 'request'}: "
            f"{error.get('msg')}" for error in detail if isinstance(error, dict)) or str(detail)
    return f"{response.status_code}: {detail}"


async def call_api(method: str, path: str, *, params: Optional[dict] = None,
                   body: Optional[dict] = None) -> Any:
    """Call the REST API in this process as the MCP caller; an error
    response becomes a ToolError with the API's message."""
    try:
        app, credentials = _call_context.get()
    except LookupError:
        raise ToolError("Pagelore tools run only through the /mcp endpoint.")
    if params:
        params = {k: v for k, v in params.items() if v is not None}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://pagelore.internal",
                                 headers=credentials, timeout=None) as client:
        response = await client.request(method, path, params=params, json=body)
    if response.status_code >= 400:
        raise ToolError(_error_detail(response))
    return response.json() if response.content else None


# ------------------------- tools -------------------------

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
ADDS_DOCUMENTS = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                 idempotentHint=False, openWorldHint=False)
FETCHES_URLS = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                               idempotentHint=False, openWorldHint=True)

ProjectId = Annotated[int, Field(ge=1, description="The project's id (from list_projects).")]
UserIdArg = Annotated[Optional[str], Field(
    min_length=1, max_length=256,
    description="Only use the documents this user may see. A key bound to a user always does, "
                "and can't name another one.")]
GroupsArg = Annotated[Optional[List[str]], Field(
    description="Only use the documents these groups may see.")]

FolderArg = Annotated[Optional[str], Field(
    max_length=2048, description="Only documents below this folder, e.g. "
                                 "\"s3://bucket/contracts\" (list_documents with "
                                 "count_by=folder shows the folders).")]
FileExtensionsArg = Annotated[Optional[List[str]], Field(
    description="Only these file types, e.g. [\"pdf\", \"docx\"].")]
SourcesArg = Annotated[Optional[List[Literal["upload", "text", "url", "s3"]]], Field(
    description="Only documents added this way.")]
CreatedAfterArg = Annotated[Optional[str], Field(
    description="Only documents added to Pagelore at or after this date or time (ISO 8601).")]
CreatedBeforeArg = Annotated[Optional[str], Field(
    description="Only documents added before this date or time.")]
MetadataArg = Annotated[Optional[Dict[str, Any]], Field(
    description="Only documents whose metadata matches, e.g. {\"team\": \"legal\", \"year\": "
                "{\"$gte\": 2024}}. Operators: $eq $ne $in $nin $gt $gte $lt $lte $exists, $and "
                "$or $not. Emails, chats and tickets have record_type (email, chat, ticket), "
                "sender, participants, channel, date, last_date, status, resolution, assignee, "
                "labels, components, record_id, thread and parent (the record_id it "
                "answers). list_documents with count_by=metadata shows the keys in use.")]


def _identity(user: Optional[str], groups: Optional[List[str]]) -> Optional[dict]:
    if user is None and not groups:
        return None
    return {"id": user, "groups": groups or None}


def _as_params(user: Optional[str], groups: Optional[List[str]]) -> dict:
    return {"user": user, "groups": groups or None}


def _metadata(document: dict) -> dict:
    """What the metadata filters see: the user's metadata over the typed
    fields of an email, chat or ticket, without those that say nothing new."""
    found = document.get("document_metadata") or {}
    fields = {k: found[k] for k in RECORD_FIELDS if k in found} if RECORD_TYPE in found else {}
    fields.pop("participants", None)
    if fields.get("thread") == fields.get("record_id"):
        fields.pop("thread", None)
    if fields.get("last_date") in (fields.get("date"), document.get("content_date")):
        fields.pop("last_date", None)
    return {**fields, **(document.get("metadata") or {})}


def _shown(document: dict, keys: Tuple[str, ...]) -> dict:
    """These fields of a document, without the empty ones."""
    replaced_by = [{k: v for k, v in other.items() if v is not None}
                   for other in document.get("replaced_by") or []]
    document = {**document, "metadata": _metadata(document), "replaced_by": replaced_by}
    return {k: document.get(k) for k in keys if document.get(k) not in (None, {}, [])}


def _document_summary(document: dict) -> dict:
    keys = ("document_id", "file_name", "status", "source", "source_uri", "external_id",
            "version", "chunk_count", "content_date", "replaced_by", "metadata", "error",
            "created_at")
    return _shown(document, keys)


def _listed_document(document: dict) -> dict:
    """A short entry, since a list can be long: without what says nothing
    new (a first version, a key that repeats the name)."""
    summary = _document_summary(document)
    if summary.get("status") == "indexed":
        del summary["status"]
    if summary.get("version") == 1:
        del summary["version"]
    if summary.get("external_id") in (summary.get("file_name"), summary.get("source_uri")):
        summary.pop("external_id", None)
    return summary


def _upload_summary(body: dict) -> dict:
    results = []
    for result in body.get("results", []):
        item = {"file_name": result.get("file_name"), "status": result.get("status")}
        document = result.get("document") or {}
        for key in ("document_id", "chunk_count"):
            if document.get(key) is not None:
                item[key] = document[key]
        for key in ("source_uri", "message"):
            if result.get(key):
                item[key] = result[key]
        results.append(item)
    summary = {"project_id": body.get("project_id"), "processing": body.get("processing"),
               "counts": body.get("counts", {}), "results": results}
    if body.get("job_id") is not None:
        summary["job_id"] = body["job_id"]
    if body.get("warnings"):
        summary["warnings"] = body["warnings"]
    return summary


def _extract(text: str, query: str, length: int = SHORT_CHARS) -> str:
    """The part of a passage (about ``length`` characters) that holds the
    most words of the query, the rarer in the passage the better; its start
    when it holds none. Words match on their first letters, so "refund"
    finds "refunds"."""
    text = " ".join(text.split())
    if len(text) <= length:
        return text
    wanted = {word[:5] for word in re.findall(r"\w{3,}", query.lower())}
    hits = [(match.start(), match.group().lower()[:5]) for match in re.finditer(r"\w{3,}", text)]
    hits = [(at, word) for at, word in hits if word in wanted]
    counts = Counter(word for _, word in hits)
    lead = length // 6  # some text before the first match
    start, best = 0, 0.0
    for index, (at, _) in enumerate(hits):
        words = set()
        for position, word in hits[index:]:
            if position >= at - lead + length:
                break
            words.add(word)
        score = sum(1 / counts[word] for word in words)
        if score > best:
            start, best = max(0, at - lead), score
    start = min(start, len(text) - length)
    end = start + length
    # Cut between words, unless the text has no spaces to cut at.
    if start:
        space = text.find(" ", start - 1, start + lead)
        start = space + 1 if space >= 0 else start
    if end < len(text):
        space = text.rfind(" ", end - lead, end + 1)
        end = space if space >= 0 else end
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _short_result(result: dict, query: str, document: dict) -> dict:
    # The citation names the file, and the order gives the rank.
    short = {"score": round(result["score"], 4), "citation": result["citation"],
             "text": _extract(result["text"], query),
             "project_id": result["project_id"], "document_id": result["document_id"]}
    if document.get("content_date"):
        short["content_date"] = document["content_date"]
    if document.get("replaced_by"):
        short["replaced_by"] = [other["document_id"] for other in document["replaced_by"]]
    return short


def _full_result(result: dict) -> dict:
    return {"rank": result["rank"], "score": round(result["score"], 4),
            "citation": result["citation"], "text": result.get("context") or result["text"],
            "project_id": result["project_id"], "document_id": result["document_id"],
            "file_name": result["file_name"], "chunk_id": result["chunk_id"]}


def _found_document(document: dict) -> dict:
    return _shown(document, ("document_id", "source", "source_uri", "content_date",
                             "replaced_by", "created_at", "metadata"))


def _section_heading(section: dict, unit: Optional[str]) -> str:
    """"Page 3 · Title"; ``unit`` is what the document's numbers count (page,
    slide, sheet, message, ...)."""
    parts = []
    if section.get("page") is not None:
        parts.append(f"{(unit or 'page').capitalize()} {section['page']}")
    title = section.get("title") or section.get("heading")
    if title:
        parts.append(str(title))
    return " · ".join(parts)


async def list_projects(
    page: Annotated[int, Field(ge=1)] = 1,
    page_size: Annotated[int, Field(ge=1, le=100)] = 50,
) -> Dict[str, Any]:
    """The document projects you can use, newest first."""
    body = await call_api("GET", "/api/v1/projects",
                          params={"page": page, "page_size": page_size})
    keys = ("project_id", "project_name", "description", "text_search_language", "created_at")
    return {"projects": [{k: p.get(k) for k in keys if p.get(k) is not None}
                         for p in body["projects"]],
            "total": body["total"], "page": body["page"]}


async def search(
    query: Annotated[str, Field(min_length=1, max_length=8000,
                                description="The question or keywords to search for.")],
    project_ids: Annotated[Optional[List[int]], Field(
        description=f"The projects to search; omit to search every project you can "
                          f"use (at most {MAX_SEARCH_PROJECTS}).")] = None,
    top_k: Annotated[int, Field(ge=1, le=50, description="Passages to return.")] = 5,
    mode: Annotated[Literal["vector", "keyword", "hybrid"], Field(
        description="hybrid (meaning and exact words; usually finds the most), vector "
                    "(meaning) or keyword (exact words, names, codes).")] = "hybrid",
    rerank: Annotated[Optional[bool], Field(
        description="Put the best matches in a more accurate order (slower; needs a reranker "
                    "on the server). Omit for the server's default.")] = None,
    short: Annotated[bool, Field(
        description=f"Return about {SHORT_CHARS} characters of each passage, around the words "
                    "of the query, to look through many results cheaply (ignores "
                    "neighbors).")] = False,
    max_per_document: Annotated[Optional[int], Field(
        ge=1, description="At most this many passages from one document; 1 finds the most "
                          "different documents.")] = None,
    neighbors: Annotated[int, Field(
        ge=0, le=10, description="Add this many chunks before and after each passage, for "
                                 "more context.")] = 0,
    document_ids: Annotated[Optional[List[int]], Field(
        description="Only search these documents.")] = None,
    folder: FolderArg = None,
    file_extensions: FileExtensionsArg = None,
    sources: SourcesArg = None,
    created_after: CreatedAfterArg = None,
    created_before: CreatedBeforeArg = None,
    metadata: MetadataArg = None,
    user: UserIdArg = None,
    groups: GroupsArg = None,
) -> Dict[str, Any]:
    """Find the passages most relevant to a query, each with its citation
    (file, page, section) and the document it comes from. `documents` holds
    each document's dates, source and metadata: content_date is when it last
    changed, and replaced_by names the newer documents that replace it (with
    short=true, their ids in each result); search in those (document_ids) for
    the current answer."""
    if not project_ids:
        listed = await call_api("GET", "/api/v1/projects",
                                params={"page": 1, "page_size": MAX_SEARCH_PROJECTS})
        project_ids = [p["project_id"] for p in listed["projects"]]
        if not project_ids:
            raise ToolError("There are no projects to search.")
        if listed["total"] > MAX_SEARCH_PROJECTS:
            raise ToolError(f"There are {listed['total']} projects; pass project_ids (at most "
                            f"{MAX_SEARCH_PROJECTS}, from list_projects).")
    request: Dict[str, Any] = {"query": query, "project_ids": project_ids, "mode": mode,
                               "top_k": top_k, "neighbors": 0 if short else neighbors}
    request.update({k: v for k, v in (("rerank", rerank),
                                      ("max_per_document", max_per_document))
                    if v is not None})
    filters = {k: v for k, v in (("document_ids", document_ids), ("folder", folder),
                                 ("file_extensions", file_extensions), ("sources", sources),
                                 ("created_after", created_after),
                                 ("created_before", created_before),
                                 ("metadata", metadata)) if v}
    if filters:
        request["filters"] = filters
    identity = _identity(user, groups)
    if identity:
        request["user"] = identity
    body = await call_api("POST", "/api/v1/retrieve", body=request)
    found = {d["document_id"]: d for d in body.get("documents") or []}
    results = [_short_result(result, query, found.get(result["document_id"], {}))
               if short else _full_result(result)
               for result in body["results"]]
    answer: Dict[str, Any] = {"query": query, "mode": body.get("mode"), "results": results}
    if body.get("documents") and not short:
        answer["documents"] = [_found_document(d) for d in body["documents"]]
    if body.get("warnings"):
        answer["warnings"] = body["warnings"]
    return answer


async def list_documents(
    project_id: ProjectId,
    count_by: Annotated[Optional[str], Field(
        max_length=140,
        description="Count the documents instead of listing them, by: folder (the folders "
                    "directly below `folder`), source, file_extension, month (added in), "
                    "metadata (the keys in use) or metadata.<key> (its values).")] = None,
    folder: FolderArg = None,
    file_extensions: FileExtensionsArg = None,
    sources: SourcesArg = None,
    created_after: CreatedAfterArg = None,
    created_before: CreatedBeforeArg = None,
    metadata: MetadataArg = None,
    status: Annotated[Optional[Literal["pending", "processing", "indexed", "failed"]], Field(
        description="Only documents with this status.")] = None,
    page: Annotated[int, Field(ge=1)] = 1,
    page_size: Annotated[int, Field(ge=1, le=100)] = 50,
    user: UserIdArg = None,
    groups: GroupsArg = None,
) -> Dict[str, Any]:
    """Every document of a project that matches the filters, last added
    first, with the total; or how many there are of each kind (count_by). Use
    it for "all", "every" and "how many" questions, where search only finds
    the best matches. content_date is when a document last changed, and
    replaced_by names the newer documents that replace it."""
    path = f"/api/v1/projects/{project_id}/documents"
    params = {"folder": folder or None, "file_extension": file_extensions or None,
              "source": sources or None, "created_after": created_after or None,
              "created_before": created_before or None, "status": status,
              "metadata": json.dumps(metadata) if metadata else None,
              **_as_params(user, groups)}
    if count_by is not None:
        body = await call_api("GET", f"{path}/counts", params={"by": count_by, **params})
        answer = {"total": body["total"], "count_by": count_by, "counts": body["groups"]}
        if body["groups_total"] > len(body["groups"]):
            answer["groups_not_shown"] = body["groups_total"] - len(body["groups"])
        return answer
    body = await call_api("GET", path, params={"page": page, "page_size": page_size, **params})
    return {"documents": [_listed_document(d) for d in body["documents"]],
            "total": body["total"], "page": body["page"]}


def _document_text(body: dict) -> Tuple[str, List[dict]]:
    """The document's text with a heading per section, and where each
    section starts in it (``start``, ``heading``, ``page``)."""
    parts, sections, length = [], [], 0
    for section in body.get("sections") or []:
        text = (section.get("text") or "").strip()
        if not text:
            continue
        heading = _section_heading(section, body.get("page_unit"))
        part = f"## {heading}\n\n{text}" if heading else text
        sections.append({"start": length, "heading": heading, "page": section.get("page")})
        parts.append(part)
        length += len(part) + 2
    return "\n\n".join(parts), sections


def _page_start(sections: List[dict], page: int, unit: str) -> int:
    """Where a page starts, or the next one with text."""
    pages = [s for s in sections if s["page"] is not None]
    if not pages:
        raise ToolError("This document has no page numbers; use start instead.")
    for section in pages:
        if section["page"] >= page:
            return section["start"]
    raise ToolError(f"There is no {unit} {page}; the last {unit} with text is "
                    f"{max(s['page'] for s in pages)}.")


def _read_part(text: str, sections: List[dict], start: int, max_tokens: int) -> Tuple[str, int]:
    """About ``max_tokens`` of the text from ``start``, and where the rest
    starts. It ends with a section when one ends near the limit, and repeats
    the heading of a section it starts inside, so its page can be cited."""
    lead = ""
    inside = next((s for s in reversed(sections) if s["start"] <= start), None)
    if inside and inside["start"] < start and inside["heading"]:
        lead = f"## {inside['heading'][:CONTINUED_CHARS]} (continued)\n\n"
    budget = max(max_tokens - estimate_tokens(lead), max_tokens // 2)
    end = token_cut(text, budget, start)
    if end < len(text):
        for section in reversed(sections):
            begins = section["start"]
            if start < begins <= end:
                # Also before a heading whose text would not fit.
                body = begins + len(f"## {section['heading']}\n\n")
                if begins >= end - (end - start) // 4 or body >= end:
                    end = begins
                break
    rest = text[end:]
    return lead + text[start:end].rstrip(), end + len(rest) - len(rest.lstrip())


async def read_document(
    project_id: ProjectId,
    document_id: Annotated[int, Field(ge=1, description="The document's id (from search or "
                                                        "list_documents).")],
    max_tokens: Annotated[int, Field(ge=100, le=50_000, description="Return about this many "
                                                                    "tokens of text at most.")]
    = DEFAULT_READ_TOKENS,
    start: Annotated[int, Field(ge=0, description="Read on from here: the next_start of the "
                                                  "part before.")] = 0,
    page: Annotated[Optional[int], Field(
        ge=1, description="Start at this page (or slide, sheet, message), e.g. one that a "
                          "citation names.")] = None,
    user: UserIdArg = None,
    groups: GroupsArg = None,
) -> Dict[str, Any]:
    """A document's extracted text, section by section (with page, slide or
    title headings). A long one comes in parts of max_tokens: while there is
    a next_start, call again with start=next_start for more. total_tokens is
    the size of the whole document. When it has replaced_by, those documents
    are the current ones."""
    if start and page is not None:
        raise ToolError("Pass start or page, not both.")
    body = await call_api("GET", f"/api/v1/projects/{project_id}/documents/{document_id}",
                          params={"with_sections": "true", **_as_params(user, groups)})
    return await run_in_threadpool(_read_answer, body, max_tokens, start, page)


def _read_answer(body: dict, max_tokens: int, start: int, page: Optional[int]) -> dict:
    text, sections = _document_text(body)
    document = _document_summary(body)
    if start:
        if start >= len(text):
            raise ToolError("start is past the end of the document (it may have changed); "
                            "read it again from the beginning.")
        # The first part already told the rest.
        document = {k: document[k] for k in ("document_id", "file_name") if k in document}
    elif page is not None:
        start = _page_start(sections, page, body.get("page_unit") or "page")
    part, following = _read_part(text, sections, start, max_tokens)
    document["text"] = part
    if start or following < len(text):
        document["total_tokens"] = estimate_tokens(text)
    if following < len(text):
        document["next_start"] = following
    return document


async def add_text(
    project_id: ProjectId,
    text: Annotated[str, Field(min_length=1, description="The document's content.")],
    file_name: Annotated[Optional[str], Field(
        min_length=1, max_length=512,
        description="A name for the document, e.g. \"meeting-notes.md\".")] = None,
    format: Annotated[Literal["text", "markdown", "html"], Field(
        description="How the text is written.")] = "text",
    metadata: Annotated[Optional[Dict[str, Any]], Field(
        description="Your metadata for the document (filterable).")] = None,
) -> Dict[str, Any]:
    """Add a text, Markdown or HTML document to a project; it is chunked
    and indexed at once. Needs a key that may write."""
    item: Dict[str, Any] = {"text": text, "format": format}
    if file_name:
        item["file_name"] = file_name
    request: Dict[str, Any] = {"items": [item]}
    if metadata:
        request["metadata"] = metadata
    body = await call_api("POST", f"/api/v1/projects/{project_id}/documents/text", body=request)
    return _upload_summary(body)


async def add_urls(
    project_id: ProjectId,
    urls: Annotated[List[str], Field(min_length=1, max_length=50,
                                     description="Web pages or files to import.")],
    max_depth: Annotated[int, Field(ge=0, le=10, description="Follow links this many clicks "
                                                             "away (same site).")] = 0,
    max_pages: Annotated[Optional[int], Field(ge=1, description="Import at most this "
                                                                      "many pages.")] = None,
    background: Annotated[bool, Field(description="Return at once with a job_id to check "
                                                  "with get_job (for whole sites).")] = False,
) -> Dict[str, Any]:
    """Import web pages or files from URLs into a project. Needs a key that
    may write."""
    request: Dict[str, Any] = {"urls": urls, "max_depth": max_depth, "background": background}
    if max_pages is not None:
        request["max_pages"] = max_pages
    body = await call_api("POST", f"/api/v1/projects/{project_id}/documents/url", body=request)
    return _upload_summary(body)


async def get_job(
    project_id: ProjectId,
    job_id: Annotated[int, Field(ge=1, description="The job_id add_urls returned.")],
) -> Dict[str, Any]:
    """The progress of a background import."""
    return await call_api("GET", f"/api/v1/projects/{project_id}/jobs/{job_id}")


TOOLS = (
    (list_projects, "List projects", READ_ONLY),
    (search, "Search documents", READ_ONLY),
    (list_documents, "List documents", READ_ONLY),
    (read_document, "Read a document", READ_ONLY),
    (add_text, "Add a text document", ADDS_DOCUMENTS),
    (add_urls, "Import URLs", FETCHES_URLS),
    (get_job, "Check an import job", READ_ONLY),
)


def compact(function):
    """The tool, answering with compact JSON. The SDK would indent it, which
    costs the model tokens for nothing."""
    @functools.wraps(function)
    async def tool(*args, **kwargs) -> str:
        return json.dumps(await function(*args, **kwargs), ensure_ascii=False,
                          separators=(",", ":"))

    return tool


mcp_logger = logging.getLogger("pagelore.mcp")


def observed(function):
    """The tool, counted and timed (pagelore_mcp_tool_*), in a span, and
    logged with its outcome (never its arguments: they hold queries and
    documents). The SDK reads the signature through ``__wrapped__``."""
    name = function.__name__

    @functools.wraps(function)
    async def tool(*args, **kwargs):
        started = time.perf_counter()
        error: Optional[BaseException] = None
        with tracing.span(f"mcp.tool {name}", {"mcp.tool": name}) as current:
            try:
                return await function(*args, **kwargs)
            except BaseException as raised:
                error = raised
                tracing.mark_error(current, raised)
                raise
            finally:
                elapsed = time.perf_counter() - started
                outcome = metrics.outcome_of(error)
                metrics.MCP_TOOL_CALLS.labels(tool=name, outcome=outcome).inc()
                metrics.MCP_TOOL_DURATION.labels(tool=name).observe(elapsed)
                extra = {"mcp_tool": name, "outcome": outcome,
                         "duration_ms": round(elapsed * 1000, 1)}
                if error is not None:
                    extra["error_type"] = type(error).__name__
                mcp_logger.info(f"MCP tool {name}: {outcome}", extra=extra)

    return tool


def build_server(settings=None) -> MCPServer:
    settings = settings or get_settings()
    server = MCPServer(name="pagelore", title="Pagelore", version=settings.APP_VERSION,
                       instructions=INSTRUCTIONS,
                       website_url="https://saqrianoo.github.io/Pagelore/")
    for function, title, annotations in TOOLS:
        # Results as JSON text only: structured copies would double what the
        # model reads.
        server.add_tool(compact(observed(function)), title=title, annotations=annotations,
                        structured_output=False)
    return server
