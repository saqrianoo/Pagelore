"""Exports that hold many conversations or tickets in one file: each becomes
a document of its own (a record, see ``records``), so it can be found,
filtered and replaced by itself."""
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

from models.access import Access

from ..records import shorten

MAX_NAME_LENGTH = 80


@dataclass
class ExportedDocument:
    """One conversation or ticket of an export."""

    # Below the export's own file name.
    file_name: str
    # The same in every export of the same source, so that a newer export
    # makes new versions of what changed.
    external_id: str
    record: Optional[Dict[str, Any]] = None
    source_uri: Optional[str] = None
    # Who may see it, when the export says so (None: as the upload says).
    access: Optional[Access] = None
    # Why it could not be read (then there is no record).
    error: Optional[str] = None


def name_part(text: str) -> str:
    """A title as one part of a file name."""
    return shorten(re.sub(r"[/\\\x00-\x1f]+", " ", text), MAX_NAME_LENGTH)
