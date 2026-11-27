"""Parent chunks for small-to-big retrieval.

Small chunks embed and match precisely, but are often too short to answer
from. Parents group consecutive chunks into larger pieces: the chunks are
embedded and searched as before, and a search returns the parent of each
matching chunk. The chunks themselves are not changed.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .ChunkerInterface import Chunk

# Section titles kept per parent (as ChunkerFactory.MAX_TITLES for chunks).
MAX_TITLES = 5
SEPARATOR = "\n\n"


@dataclass
class Parent:
    """Consecutive chunks of a document as one piece. ``chunk_start`` and
    ``chunk_end`` are the chunk_index range of its chunks."""

    text: str
    char_start: int
    char_end: int
    parent_index: int
    chunk_start: int
    chunk_end: int
    metadata: Dict[str, Any] = field(default_factory=dict)


def _verbatim(document_text: str, chunk: Chunk) -> bool:
    """The chunk text is its span of the document text (table and JSON
    chunks are re-rendered, so are not)."""
    return document_text[chunk.char_start:chunk.char_end] == chunk.text


def _section(chunk: Chunk) -> tuple:
    """Where the chunk is in the document's structure."""
    metadata = chunk.metadata
    return tuple(metadata.get("headings") or ()), tuple(metadata.get("titles") or ())


def _table(chunk: Chunk) -> tuple:
    """The sheet / table of a table chunk; a parent never spans two."""
    return chunk.metadata.get("sheet"), chunk.metadata.get("table")


def _text(document_text: str, chunks: List[Chunk], verbatim: bool) -> str:
    if verbatim:
        return document_text[chunks[0].char_start:max(c.char_end for c in chunks)]
    return SEPARATOR.join(chunk.text for chunk in chunks)


def _common_prefix(lists: List[list]) -> list:
    prefix = list(lists[0])
    for other in lists[1:]:
        size = 0
        while size < min(len(prefix), len(other)) and prefix[size] == other[size]:
            size += 1
        prefix = prefix[:size]
    return prefix


def parent_metadata(chunks: List[Chunk]) -> Dict[str, Any]:
    """The chunks' locations combined: the page / row / time ranges they
    cover, their titles, and the headings they all share."""
    metadata: Dict[str, Any] = {}
    pages = [c.metadata for c in chunks if c.metadata.get("page_start") is not None]
    if pages:
        metadata["page_start"] = min(m["page_start"] for m in pages)
        metadata["page_end"] = max(m.get("page_end", m["page_start"]) for m in pages)
        unit = next((m["page_unit"] for m in pages if m.get("page_unit")), None)
        if unit:
            metadata["page_unit"] = unit
    titles: List[str] = []
    for chunk in chunks:
        for title in chunk.metadata.get("titles") or ():
            if title not in titles:
                titles.append(title)
    if titles:
        metadata["titles"] = titles[:MAX_TITLES]
    headings = [c.metadata.get("headings") for c in chunks if c.metadata.get("headings")]
    if headings and len(headings) == len(chunks):
        common = _common_prefix(headings)
        if common:
            metadata["headings"] = common
    for key, pick in (("start_time", min), ("end_time", max),
                      ("row_start", min), ("row_end", max)):
        values = [c.metadata[key] for c in chunks if c.metadata.get(key) is not None]
        if values:
            metadata[key] = pick(values)
    for key in ("sheet", "table"):
        if chunks[0].metadata.get(key) is not None:
            metadata[key] = chunks[0].metadata[key]
    return metadata


def build_parents(document_text: str, chunks: List[Chunk], parent_size: int,
                  length: Optional[Callable[[str], int]] = None) -> List[Parent]:
    """Group consecutive ``chunks`` (in chunk_index order) into parents of at
    most about ``parent_size`` (measured with ``length``, characters by
    default). A parent that is at least half full also ends where the
    section (headings, titles) changes, and always at a new sheet or
    table. A chunk larger than ``parent_size`` is a parent on its own.

    Parents of chunks that are verbatim spans of ``document_text`` are that
    text, from the first chunk's start to the last one's end (overlaps kept
    once, the text between chunks filled in); others join the chunk texts
    with blank lines."""
    length = length or len
    chunks = sorted(chunks, key=lambda c: c.chunk_index)
    if not chunks:
        return []
    verbatim = all(_verbatim(document_text, chunk) for chunk in chunks)

    groups: List[List[Chunk]] = []
    group: List[Chunk] = []
    used = 0  # length of the group's text, measured piece by piece
    for chunk in chunks:
        if group:
            previous = group[-1]
            if verbatim:
                end = max(c.char_end for c in group)
                added = length(document_text[end:max(end, chunk.char_end)])
            else:
                added = length(SEPARATOR + chunk.text)
            new_section = _section(chunk) != _section(previous) and used * 2 >= parent_size
            if used + added > parent_size or new_section or _table(chunk) != _table(previous):
                groups.append(group)
                group, used = [], 0
            else:
                group.append(chunk)
                used += added
                continue
        group.append(chunk)
        used = length(chunk.text)
    groups.append(group)

    parents = []
    for index, members in enumerate(groups):
        char_start = min(c.char_start for c in members)
        char_end = max(c.char_end for c in members)
        parents.append(Parent(
            text=_text(document_text, members, verbatim),
            char_start=char_start,
            char_end=char_end,
            parent_index=index,
            chunk_start=members[0].chunk_index,
            chunk_end=members[-1].chunk_index,
            metadata={**parent_metadata(members), "char_start": char_start,
                      "char_end": char_end, "chunk_start": members[0].chunk_index,
                      "chunk_end": members[-1].chunk_index},
        ))
    return parents


def assign_parents(parents: List[Parent]) -> Dict[int, int]:
    """``{chunk_index: parent_index}``."""
    return {chunk_index: parent.parent_index for parent in parents
            for chunk_index in range(parent.chunk_start, parent.chunk_end + 1)}
