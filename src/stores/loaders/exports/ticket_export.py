"""Tickets exported from Jira, Linear and GitHub."""
import csv
import io
import json
import re
import sys
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

from utils.record_fields import RECORD_TYPE

from ..LoaderInterface import read_text_file
from .ExportReader import ExportedDocument, name_part

_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")
_GITHUB_URL = re.compile(r"^https://[^/]+/([^/]+/[^/]+)/(?:issues|pull)/\d+$")
_LINEAR_PRIORITIES = {1: "Urgent", 2: "High", 3: "Medium", 4: "Low"}


def _clean(record: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in record.items() if v not in (None, "", [], {})}


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    """A list, or the ``nodes`` of a GraphQL connection."""
    value = value.get("nodes") if isinstance(value, dict) else value
    return value if isinstance(value, list) else []


def _name(value: Any, *keys: str) -> Optional[str]:
    """What a person, status or label object is called."""
    if isinstance(value, str):
        return value or None
    for key in keys or ("displayName", "name", "login"):
        if _dict(value).get(key):
            return str(value[key])
    return None


def _names(values: Any) -> List[str]:
    return [name for name in map(_name, _list(values)) if name]


def _ticket(source: str, record: Dict[str, Any],
            source_uri: Optional[str] = None) -> ExportedDocument:
    key = record["record_id"]
    title = name_part(f"{key} {record.get('title') or ''}")
    return ExportedDocument(f"{title}.json", f"{source}/{key.replace('#', '/')}",
                            _clean({RECORD_TYPE: "ticket", "thread": key, **record}),
                            source_uri=source_uri)


# ------------------------- CSV -------------------------

def csv_tickets(path: str) -> Optional[Iterator[ExportedDocument]]:
    """The tickets of a Jira or Linear CSV export; None for any other CSV."""
    text = read_text_file(path)
    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
    # Jira can export with ";" too.
    head = text[:65536].split("\n", 1)[0]
    delimiter = ";" if head.count(";") > head.count(",") else ","
    try:
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        header = [name.strip() for name in next(rows, [])]
        names = set(header)
        if {"Issue key", "Summary"} <= names and names & {"Issue Type", "Status"}:
            key, read = "Issue key", _jira_rows
        elif {"ID", "Team", "Title", "Status", "Created"} <= names:
            key, read = "ID", _linear_rows
        else:
            return None
        records = [_Row(header, row) for row in rows if any(cell.strip() for cell in row)]
    except csv.Error:
        return None  # the CSV loader says what is wrong
    if not records or not all(_KEY.match(row.get(key) or "") for row in records):
        return None
    return read(records)


class _Row:
    """A CSV row by column name; Jira repeats a column for each value."""

    def __init__(self, header: List[str], cells: List[str]):
        self.values: Dict[str, List[str]] = {}
        for name, cell in zip(header, cells):
            if cell.strip():
                self.values.setdefault(name, []).append(cell.strip())

    def all(self, name: str) -> List[str]:
        return self.values.get(name, [])

    def get(self, *names: str) -> Optional[str]:
        return next((self.values[name][0] for name in names if name in self.values), None)


def _jira_rows(rows: List[_Row]) -> Iterator[ExportedDocument]:
    keys = {row.get("Issue id"): row.get("Issue key") for row in rows}
    # Jira Cloud names the author of a comment by account id.
    people = {row.get(f"{role} Id"): row.get(role) for row in rows
              for role in ("Assignee", "Reporter", "Creator") if row.get(role)}
    for row in rows:
        messages = []
        for comment in row.all("Comment"):
            parts = comment.split(";", 2)
            if len(parts) == 3:
                date, author, text = parts
                messages.append(_clean({"sender": people.get(author, author), "date": date,
                                        "text": text}))
            else:
                messages.append({"text": comment})
        parent = row.get("Parent key", "Custom field (Epic Link)", "Parent", "Parent id")
        links = [f"{re.sub(r'^(Out|In)ward issue link ', '', name).strip('()')} {key}"
                 for name, found in row.values.items() if "ward issue link (" in name
                 for key in found]
        yield _ticket("jira", {
            "record_id": row.get("Issue key"), "title": row.get("Summary"),
            # (A parent outside the export is only known by its number.)
            "parent": keys.get(parent, parent if _KEY.match(parent or "") else None),
            "project": row.get("Project name", "Project key"),
            "ticket_type": row.get("Issue Type"), "status": row.get("Status"),
            "priority": row.get("Priority"), "assignee": row.get("Assignee"),
            "sender": row.get("Reporter", "Creator"), "labels": row.all("Labels"),
            "resolution": row.get("Resolution"),
            "components": row.all("Component/s") or row.all("Components"),
            "affects_versions": row.all("Affects Version/s") or row.all("Affects versions"),
            "fix_versions": row.all("Fix Version/s") or row.all("Fix versions"),
            "environment": row.get("Environment"),
            "date": row.get("Created"), "last_date": row.get("Updated"), "links": links,
            "text": row.get("Description"), "messages": messages})


def _linear_rows(rows: List[_Row]) -> Iterator[ExportedDocument]:
    for row in rows:
        priority = row.get("Priority")
        links = [f"{name} {row.get(name)}"
                 for name in ("Related to", "Blocked by", "Duplicate of") if row.get(name)]
        yield _ticket("linear", {
            "record_id": row.get("ID"), "title": row.get("Title"),
            "parent": row.get("Parent issue"), "project": row.get("Project", "Team"),
            "status": row.get("Status"),
            "priority": None if priority == "No priority" else priority,
            "assignee": row.get("Assignee"), "sender": row.get("Creator"),
            "labels": [label.strip() for label in (row.get("Labels") or "").split(",")
                       if label.strip()],
            "date": row.get("Created"), "last_date": row.get("Updated"), "links": links,
            "text": row.get("Description")})


# ------------------------- JSON -------------------------

def json_tickets(path: str) -> Optional[Iterator[ExportedDocument]]:
    """The tickets of a JSON file with a list of them (an API response or an
    export); None for any other JSON, and for a single ticket, which
    ``JSONLoader`` reads as it is."""
    text = read_text_file(path)
    if not any(name in text for name in ('"fields"', '"identifier"', '"number"')):
        return None  # don't parse what can't be one
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None  # the JSON loader says what is wrong
    if isinstance(data, dict):
        data = _dict(data.get("data")) or data
        data = data.get("issues")
    items = _list(data)
    # All of them, or it is some other list.
    if not items or not all(is_ticket(item) for item in items):
        return None
    return (_json_ticket(item) for item in items)


def is_ticket(item: Any) -> bool:
    """Whether a JSON value is an issue as Jira, Linear or GitHub gives it."""
    return _reader(item) is not None


def ticket_record(item: dict) -> Dict[str, Any]:
    return _json_ticket(item).record


def _json_ticket(item: dict) -> ExportedDocument:
    return _reader(item)(item)


def _reader(item: Any):
    if not isinstance(item, dict):
        return None
    if _KEY.match(str(item.get("key"))) and "summary" in _dict(item.get("fields")):
        return _jira_issue
    if _KEY.match(str(item.get("identifier"))) and isinstance(item.get("title"), str):
        return _linear_issue
    if isinstance(item.get("number"), int) and isinstance(item.get("title"), str) and \
            isinstance(item.get("state"), str) and _GITHUB_URL.match(_github_url(item)):
        return _github_issue
    return None


def _jira_issue(item: dict) -> ExportedDocument:
    fields = item["fields"]
    links = []
    for link in _list(fields.get("issuelinks")):
        for side in ("inward", "outward"):
            key = _dict(_dict(link).get(f"{side}Issue")).get("key")
            if key:
                links.append(f"{_name(link.get('type'), side, 'name') or 'relates to'} {key}")
    messages = [_clean({"sender": _name(c.get("author")), "date": c.get("created"),
                        "text": _jira_text(c.get("body"))})
                for c in _list(_dict(fields.get("comment")).get("comments"))
                if isinstance(c, dict)]
    site = urlsplit(str(item.get("self") or ""))
    return _ticket("jira", {
        "record_id": item["key"], "title": fields.get("summary"),
        "parent": _dict(fields.get("parent")).get("key"),
        "project": _name(fields.get("project"), "name", "key"),
        "ticket_type": _name(fields.get("issuetype")), "status": _name(fields.get("status")),
        "priority": _name(fields.get("priority")), "assignee": _name(fields.get("assignee")),
        "sender": _name(fields.get("reporter")) or _name(fields.get("creator")),
        "labels": _names(fields.get("labels")), "resolution": _name(fields.get("resolution")),
        "components": _names(fields.get("components")),
        "affects_versions": _names(fields.get("versions")),
        "fix_versions": _names(fields.get("fixVersions")),
        "environment": _jira_text(fields.get("environment")), "date": fields.get("created"),
        "last_date": fields.get("updated"), "links": links,
        "text": _jira_text(fields.get("description")), "messages": messages,
    }, source_uri=f"{site.scheme}://{site.netloc}/browse/{item['key']}"
        if site.scheme in ("http", "https") and site.netloc else None)


def _linear_issue(item: dict) -> ExportedDocument:
    priority = item.get("priorityLabel") or _LINEAR_PRIORITIES.get(
        item["priority"] if isinstance(item.get("priority"), (int, float)) else 0)
    messages = [_clean({"sender": _name(c.get("user")), "date": c.get("createdAt"),
                        "text": _jira_text(c.get("body"))})
                for c in _list(item.get("comments")) if isinstance(c, dict)]
    url = str(item.get("url") or "")
    return _ticket("linear", {
        "record_id": item["identifier"], "title": item["title"],
        "parent": _name(item.get("parent"), "identifier"),
        "project": _name(item.get("project")) or _name(item.get("team")),
        "status": _name(item.get("state")) or _name(item.get("status")),
        "priority": None if priority == "No priority" else priority,
        "assignee": _name(item.get("assignee")), "sender": _name(item.get("creator")),
        "labels": _names(item.get("labels")), "date": item.get("createdAt"),
        "last_date": item.get("updatedAt"), "text": _jira_text(item.get("description")),
        "messages": messages,
    }, source_uri=url if url.startswith("https://") else None)


def _github_url(item: dict) -> str:
    # ``gh issue list --json`` has the page's address in "url"; in the REST
    # API that is the API's own.
    return str(item.get("html_url") or item.get("url") or "")


def _login(person: Any) -> Optional[str]:
    # ``gh`` gives the name of an author, but only the login of who comments.
    return _name(person, "login", "name")


def _github_issue(item: dict) -> ExportedDocument:
    url = _github_url(item)
    repository = _GITHUB_URL.match(url).group(1)
    messages = [_clean({"sender": _login(c.get("user")) or _login(c.get("author")),
                        "date": c.get("created_at") or c.get("createdAt"),
                        "text": _jira_text(c.get("body"))})
                for c in _list(item.get("comments")) if isinstance(c, dict)]
    is_pull = "/pull/" in url or bool(item.get("pull_request"))
    return _ticket("github", {
        "record_id": f"{repository}#{item['number']}", "title": item["title"],
        "project": repository, "ticket_type": "pull request" if is_pull else "issue",
        "status": item["state"].lower(),
        "assignee": next(filter(None, map(_login, _list(item.get("assignees")))),
                         _login(item.get("assignee"))),
        "sender": _login(item.get("user")) or _login(item.get("author")),
        "labels": _names(item.get("labels")),
        "date": item.get("created_at") or item.get("createdAt"),
        "last_date": item.get("updated_at") or item.get("updatedAt"),
        "text": _jira_text(item.get("body")), "messages": messages}, source_uri=url)


# ------------------------- Atlassian Document Format -------------------------

_ADF_BLOCKS = ("paragraph", "heading", "codeBlock", "listItem", "taskItem", "decisionItem",
               "tableRow", "blockquote", "panel", "rule", "mediaSingle", "expand")


def _jira_text(value: Any) -> str:
    """A description or comment: text, or the JSON tree Jira's newer API
    has for it."""
    if isinstance(value, str):
        return value
    text = _adf(value) if isinstance(value, dict) else ""
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _adf(node: Any, depth: int = 0) -> str:
    if not isinstance(node, dict) or depth > 100:
        return ""
    kind, attrs = node.get("type"), _dict(node.get("attrs"))
    if kind == "text":
        text = str(node.get("text") or "")
        link = next((_dict(_dict(m).get("attrs")).get("href") for m in _list(node.get("marks"))
                     if _dict(m).get("type") == "link"), None)
        return f"{text} ({link})" if link and link != text else text
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "status", "emoji"):
        return str(attrs.get("text") or attrs.get("shortName") or "")
    if kind in ("inlineCard", "blockCard", "embedCard"):
        return str(attrs.get("url") or "")
    children = [_adf(child, depth + 1) for child in _list(node.get("content"))]
    if kind == "tableRow":
        return " | ".join(child.strip().replace("\n", " ") for child in children) + "\n"
    text = "".join(children)
    if kind in ("listItem", "taskItem", "decisionItem"):
        return "- " + text.strip() + "\n"
    if kind in ("bulletList", "orderedList", "taskList", "table"):
        return text + "\n"
    return text + "\n\n" if kind in _ADF_BLOCKS else text
