"""Dates: reading them in the many ways files and services write them, and
when a document's content last changed."""
import re
from datetime import date as Date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

from .record_fields import RECORD_TYPE

# "+0000" -> "+00:00" and any number of decimals: Python 3.10 reads neither.
_ISO = re.compile(r"^(\d{4}-\d\d-\d\d)(?:[T ](\d\d:\d\d(?::\d\d)?)(?:[.,]\d+)?"
                  r"\s*(Z|UTC|[+-]\d\d:?\d\d)?)?$", re.IGNORECASE)
# Jira's CSV ("05/Jan/24 9:12 AM") and JavaScript's Date (Linear's CSV).
_DATE_FORMATS = ("%d/%b/%y %I:%M %p", "%d/%b/%y %H:%M", "%d/%b/%Y %I:%M %p", "%d/%b/%Y %H:%M",
                 "%d/%b/%y", "%a %b %d %Y %H:%M:%S GMT%z")

# The field of ``document_metadata`` with the date a file itself gives for
# its last change (``stores.loaders.file_dates``).
MODIFIED = "modified"
# A server that says a page changed when it was fetched is giving the time of
# its answer.
_ANSWER_TIME = timedelta(minutes=1)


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


def content_date(document: Any) -> Optional[str]:
    """When a document's content last changed, as far as known (UTC, like
    ``utc_date``); not when it was added to Pagelore. The first of:

    * the user's own metadata: ``last_date``, or else ``date``;
    * the last message of an email or chat, a ticket's last update;
    * the date in the file (``modified``);
    * what the web server or S3 says."""
    own = document.user_metadata or {}
    found = document.document_metadata or {}
    typed = found if RECORD_TYPE in found else {}
    dates = [own.get("last_date"), own.get("date"),
             typed.get("last_date"), typed.get("date"), found.get(MODIFIED)]
    for value in dates:
        # (A number may be a year as well as a time.)
        date = utc_date(value) if isinstance(value, str) else None
        if date:
            return date
    info = document.source_info or {}
    date = utc_date(info.get("last_modified"))
    fetched = utc_date(info.get("fetched_at"))
    if date and fetched and document.source == "url":
        if datetime.fromisoformat(fetched[:-1]) - datetime.fromisoformat(date[:-1]) < _ANSWER_TIME:
            return None
    return date
