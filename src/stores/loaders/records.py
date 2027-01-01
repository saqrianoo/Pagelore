"""Records: emails, chat conversations and tickets with typed fields.

A record is a JSON object. The export readers (``exports``) make one from
each conversation or ticket, and an app can send its own::

    {"record_type": "chat", "record_id": "eng/1704445920.0001",
     "channel": "eng", "title": "Deploy failed",
     "messages": [{"sender": "Ann Lee", "date": "2024-01-05T09:12:00Z",
                   "text": "The deploy failed."},
                  {"sender": "Bob", "date": "2024-01-05T09:15:00Z",
                   "text": "Rolling back."}]}

    {"record_type": "ticket", "record_id": "ENG-12", "title": "Login fails",
     "status": "Done", "sender": "Ann Lee", "assignee": "Bob",
     "date": "2024-01-05", "text": "Steps to reproduce: ...",
     "messages": [{"sender": "Bob", "date": "...", "text": "Fixed."}]}

``JSONLoader`` reads them: a section per message, and the fields in
``document_metadata``.
"""
import re
from datetime import date as Date, datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any, Dict, Iterable, List, Optional

from utils.record_fields import RECORD_FIELDS, RECORD_TYPE, RECORD_TYPES

from .LoaderInterface import Section, clean_text

MAX_LIST_ITEMS = 100
MAX_VALUE_LENGTH = 512
MAX_TITLE_LENGTH = 200
_LIST_FIELDS = ("sender", "participants", "labels", "components", "affects_versions",
                "fix_versions")
_DATE_FIELDS = ("date", "last_date")
# "+0000" -> "+00:00" and any number of decimals: Python 3.10 reads neither.
_ISO = re.compile(r"^(\d{4}-\d\d-\d\d)(?:[T ](\d\d:\d\d(?::\d\d)?)(?:[.,]\d+)?"
                  r"\s*(Z|UTC|[+-]\d\d:?\d\d)?)?$", re.IGNORECASE)
# Jira's CSV ("05/Jan/24 9:12 AM") and JavaScript's Date (Linear's CSV).
_DATE_FORMATS = ("%d/%b/%y %I:%M %p", "%d/%b/%y %H:%M", "%d/%b/%Y %I:%M %p", "%d/%b/%Y %H:%M",
                 "%d/%b/%y", "%a %b %d %Y %H:%M:%S GMT%z")


# ------------------------- values -------------------------

def utc_date(value: Any) -> Optional[str]:
    """A date as ``2024-01-05T09:12:00Z`` (so that text comparison is date
    order), from a datetime, a Unix time, or text: ISO 8601, an email's, or
    an export's. One without a time zone is read as UTC. None when it can't
    be read without guessing (is 01/02/2024 in January?)."""
    try:
        moment = _datetime(value)
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError, TypeError):
        return None
    return moment.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def _datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if isinstance(value, Date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    iso = _ISO.match(value)
    if iso:
        day, time, zone = iso.groups()
        if zone and zone.upper() in ("Z", "UTC"):
            zone = "+00:00"
        elif zone and ":" not in zone:
            zone = f"{zone[:3]}:{zone[3:]}"
        return datetime.fromisoformat(f"{day}T{time or '00:00'}{zone or ''}")
    for date_format in _DATE_FORMATS:
        try:
            # (JavaScript adds the zone's name: "... GMT+0000 (GMT)".)
            return datetime.strptime(re.sub(r"\s*\([^)]*\)$", "", value), date_format)
        except ValueError:
            continue
    return parsedate_to_datetime(value) if re.search(r"[A-Za-z]{3}", value) else None


def _text(value: Any) -> str:
    """A field's value as one line of text."""
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    return " ".join(str(value).split())[:MAX_VALUE_LENGTH]


def _texts(values: Any) -> List[str]:
    values = values if isinstance(values, (list, tuple)) else [values]
    return list(dict.fromkeys(text for text in map(_text, values) if text))


def one_or_list(values: List[str]) -> Any:
    """A single value as itself, several as a list: a filter on the value
    matches both."""
    return values[0] if len(values) == 1 else values[:MAX_LIST_ITEMS]


def addresses(*headers: Any) -> List[str]:
    """The email addresses in From / To / Cc headers, in lower case (the name
    of one that has none)."""
    found = []
    for header in headers:
        # One at a time: a broken header would lose the others.
        for name, address in getaddresses([str(header)]) if header else ():
            found.append(address.lower() if "@" in address else name or address)
    return _texts(found)


def shorten(text: str, length: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= length else text[:length - 1].rstrip() + "…"


def record_fields(values: Dict[str, Any]) -> Dict[str, Any]:
    """The typed fields of ``values``, cleaned; empty ones are left out."""
    fields: Dict[str, Any] = {}
    for name in RECORD_FIELDS:
        value = values.get(name)
        if name in _DATE_FIELDS:
            value = utc_date(value)
        elif name in _LIST_FIELDS:
            value = _texts(value)
            value = one_or_list(value) if name == "sender" else value[:MAX_LIST_ITEMS]
        else:
            value = _text(value)
        if value:
            fields[name] = value
    return fields


# ------------------------- records -------------------------

def is_record(data: Any) -> bool:
    """Whether a JSON value is a record; anything else is read as plain JSON."""
    if not isinstance(data, dict) or data.get(RECORD_TYPE) not in RECORD_TYPES:
        return False
    messages = data.get("messages")
    if messages is not None and not (
            isinstance(messages, list) and
            all(isinstance(m, dict) and isinstance(m.get("text", ""), str) for m in messages)):
        return False
    body = data.get("text")
    if body is not None and not isinstance(body, str):
        return False
    return bool(messages or body or (data[RECORD_TYPE] == "ticket" and data.get("title")))


def _people(record: dict) -> Dict[str, Any]:
    """Who wrote a record and everyone on it, when it does not say."""
    messages = record.get("messages") or []
    is_email = record[RECORD_TYPE] == "email"

    def names(*values: Any) -> List[str]:
        flat = [v for value in values
                for v in (value if isinstance(value, (list, tuple)) else [value])]
        return addresses(*flat) if is_email else _texts(flat)

    writers = [m.get("sender") for m in messages]
    # A ticket's sender is its reporter, not who commented on it.
    sender = record.get("sender") or (None if record[RECORD_TYPE] == "ticket" else writers)
    others = [m.get(key) for m in messages for key in ("to", "cc")]
    return {"sender": names(sender),
            "participants": names(record.get("participants")) or
            names(sender, record.get("assignee"), writers,
                  *[record.get(key) for key in ("to", "cc")], *others)}


def fields_of(record: dict) -> Dict[str, Any]:
    dates = sorted(filter(None, (utc_date(m.get("date"))
                                 for m in record.get("messages") or [])))
    first, last = utc_date(record.get("date")), utc_date(record.get("last_date"))
    first = first or (dates[0] if dates else None)
    last = last or max(filter(None, (first, dates[-1] if dates else None)), default=None)
    return record_fields({**record, **_people(record), "date": first, "last_date": last})


def record_title(record: dict) -> Optional[str]:
    title = shorten(_text(record.get("title")), MAX_TITLE_LENGTH)
    record_id = _text(record.get("record_id"))
    if record[RECORD_TYPE] == "ticket" and record_id and record_id not in title:
        title = f"{record_id}: {title}" if title else record_id
    return title or None


def _day_and_time(value: Any) -> str:
    """"2024-01-05 09:12" (UTC) as people read it; the text when it is not
    a date."""
    date = utc_date(value)
    return f"{date[:10]} {date[11:16]}" if date else _text(value)


def _join(values: Any) -> str:
    return ", ".join(_texts(values))


def _head(record: dict, fields: dict, title: Optional[str]) -> Optional[str]:
    """What the first section starts with."""
    kind = record[RECORD_TYPE]
    if kind == "chat":
        channel = fields.get("channel")
        # ("DM: Ann Lee, Bob" is not a channel's name.)
        return channel if not channel or " " in channel else f"#{channel}"
    if kind == "email":
        return ""
    lines = [title or ""]
    for label, value in (("Type", fields.get("ticket_type")), ("Status", fields.get("status")),
                         ("Resolution", fields.get("resolution")),
                         ("Priority", fields.get("priority")), ("Project", fields.get("project")),
                         ("Reporter", _join(record.get("sender"))),
                         ("Assignee", fields.get("assignee")),
                         ("Labels", _join(record.get("labels"))),
                         ("Components", _join(record.get("components"))),
                         ("Affects versions", _join(record.get("affects_versions"))),
                         ("Fix versions", _join(record.get("fix_versions"))),
                         ("Environment", _text(record.get("environment"))),
                         ("Created", _day_and_time(record.get("date"))),
                         ("Updated", _day_and_time(record.get("last_date"))),
                         ("Parent", fields.get("parent")),
                         ("Links", _join(record.get("links")))):
        if value:
            lines.append(f"{label}: {value}")
    return "\n".join(line for line in lines if line)


def _message(kind: str, message: dict) -> str:
    text = clean_text(message.get("text") or "")
    files = _join(message.get("attachments"))
    if kind == "email":
        lines = [f"{label}: {value}" for label, value in
                 (("From", _join(message.get("sender"))), ("To", _join(message.get("to"))),
                  ("Cc", _join(message.get("cc"))), ("Date", _text(message.get("date"))),
                  ("Subject", _text(message.get("subject"))), ("Attachments", files)) if value]
        return clean_text("\n".join(lines) + "\n\n" + text)
    if files:
        text = f"{text}\n[Files: {files}]".strip()
    if not text:
        return ""
    who = _text(message.get("sender")) or "Unknown"
    when = _day_and_time(message.get("date"))
    if kind == "ticket":
        return f"Comment by {who}{f' ({when})' if when else ''}:\n{text}"
    return f"{who}{f' ({when})' if when else ''}: {text}"


def record_sections(record: dict) -> List[Section]:
    """A section per message, the first with the channel or the ticket's
    fields and description."""
    kind, fields = record[RECORD_TYPE], fields_of(record)
    title = record_title(record)
    parts = [_head(record, fields, title), clean_text(record.get("text") or "")]
    first = "\n\n".join(part for part in parts if part)
    texts = [_message(kind, m) for m in record.get("messages") or []]
    if kind == "ticket":
        texts.insert(0, first)
    elif first:
        texts[:1] = ["\n\n".join(part for part in [first, *texts[:1]] if part)]
    return [Section(text=text, page=number) for number, text in enumerate(texts, start=1)
            if text.strip()]


def record_metadata(record: dict) -> Dict[str, Any]:
    """The document metadata of a record: its fields, title and author."""
    messages = record.get("messages") or []
    writers = _texts([record.get("sender") if not isinstance(record.get("sender"), list)
                      else record["sender"][0] if record["sender"] else None,
                      *[m.get("sender") for m in messages]])
    attachments = [name for m in messages for name in _texts(m.get("attachments"))]
    return {"title": record_title(record), "author": writers[0] if writers else None,
            "message_count": len(messages) or None, "attachments": attachments[:100],
            **fields_of(record)}


def merged_fields(messages: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """The fields of a document that holds several emails (a mailbox kept
    whole): everyone who wrote or got one, and the first and last date."""
    messages = list(messages)
    if len(messages) == 1:
        return messages[0]

    def every(name: str) -> List[str]:
        return [v for m in messages
                for v in (m[name] if isinstance(m.get(name), list) else [m.get(name)])]

    dates = sorted(m["date"] for m in messages if m.get("date"))
    return record_fields({RECORD_TYPE: "email", "sender": every("sender"),
                          "participants": every("participants"),
                          "date": dates[0] if dates else None,
                          "last_date": dates[-1] if dates else None})
