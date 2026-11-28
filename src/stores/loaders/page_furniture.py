"""Running headers and footers: lines repeated at the top or bottom of the
pages of a document (a title, a company name, "Page 3 of 40", the page
number). They carry no content, and left in the text they end up inside
chunks, between two halves of a sentence.

Only the first and last ``EDGE_LINES`` non-empty lines of each page are
looked at, and a line is removed only when the same line (digits aside) is
at that edge of enough pages, so text in the body of a page is never
touched. A page number is a line holding just a number (or roman numeral)
that follows the page order: the same offset from the page's position on
enough pages (so "2026" on a cover page is kept).
"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Set, Tuple

from .LoaderInterface import Section

# Lines looked at from each edge of a page.
EDGE_LINES = 3
# A line is a header / footer when it is at that edge of this share of the
# pages (and at least MIN_PAGES of them).
MIN_SHARE = 0.3
MIN_PAGES = 3

_DIGITS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")
_ROMAN = re.compile(r"^(?=[ivxlcdm]+$)m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
# Decoration around a page number: "- 12 -", "[12]", "Page 12", "12 / 40".
_PAGE_NUMBER = re.compile(r"^(?:page|p\.|pg\.?)?\s*[-–—\[(|]*\s*([0-9]{1,5}|[ivxlcdm]{1,8})\s*"
                          r"[-–—\])|]*$", re.IGNORECASE)

Key = Tuple[str, object]


@dataclass
class RemovedFurniture:
    """What was taken out: the number of lines, and the distinct lines."""

    line_count: int = 0
    lines: List[str] = field(default_factory=list)  # one example per header / footer
    _keys: Set[Key] = field(default_factory=set, repr=False)

    def add(self, line: str, key: Key):
        self.line_count += 1
        if key not in self._keys:
            self._keys.add(key)
            self.lines.append("<page number>" if key[0] == "page-number" else line.strip())

    def to_metadata(self, limit: int = 5) -> Optional[dict]:
        if not self.line_count:
            return None
        return {"removed_lines": self.line_count, "examples": self.lines[:limit]}


def _roman_value(text: str) -> int:
    total = 0
    for char, following in zip(text, text[1:] + " "):
        value = _ROMAN_VALUES[char]
        total += -value if _ROMAN_VALUES.get(following, 0) > value else value
    return total


def line_key(line: str, page: int) -> Optional[Key]:
    """What makes two lines "the same" header or footer: the text with its
    numbers blanked out, or for a lone page number its offset from the page."""
    text = _SPACES.sub(" ", line.strip()).lower()
    if not text:
        return None
    number = _PAGE_NUMBER.match(text)
    if number:
        value = number.group(1)
        if value.isdigit():
            return ("page-number", page - int(value))
        if _ROMAN.match(value):
            return ("page-number", page - _roman_value(value))
    return ("text", _DIGITS.sub("#", text))


def _edges(lines: Sequence[str]) -> Tuple[List[int], List[int]]:
    """Indexes of the first and the last EDGE_LINES non-empty lines."""
    filled = [i for i, line in enumerate(lines) if line.strip()]
    return filled[:EDGE_LINES], filled[::-1][:EDGE_LINES]


def _repeated(counts: Counter, pages: int) -> Set[Key]:
    needed = max(MIN_PAGES, math.ceil(pages * MIN_SHARE))
    return {key for key, count in counts.items() if count >= needed}


def remove_headers_footers(sections: List[Section]) -> Tuple[List[Section], RemovedFurniture]:
    """``sections`` (one per page) without their running headers and footers.
    Pages left empty are dropped; documents with fewer than MIN_PAGES pages
    are returned as they are."""
    removed = RemovedFurniture()
    pages = [s for s in sections if s.page is not None]
    if len(pages) < MIN_PAGES:
        return sections, removed

    split = {id(s): s.text.split("\n") for s in pages}
    top, bottom = Counter(), Counter()
    for section in pages:
        lines = split[id(section)]
        first, last = _edges(lines)
        top.update({line_key(lines[i], section.page) for i in first} - {None})
        bottom.update({line_key(lines[i], section.page) for i in last} - {None})
    headers, footers = _repeated(top, len(pages)), _repeated(bottom, len(pages))
    if not headers and not footers:
        return sections, removed

    result = []
    for section in sections:
        if section.page is None:
            result.append(section)
            continue
        lines = split[id(section)]
        drop = set()
        first, last = _edges(lines)
        for index in first:  # from the top edge down, while they repeat
            if line_key(lines[index], section.page) not in headers:
                break
            drop.add(index)
        for index in last:  # from the bottom edge up
            if index in drop or line_key(lines[index], section.page) not in footers:
                break
            drop.add(index)
        if not drop:
            result.append(section)
            continue
        for index in sorted(drop):
            removed.add(lines[index], line_key(lines[index], section.page))
        text = "\n".join(line for i, line in enumerate(lines) if i not in drop)
        text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
        if text.strip():
            result.append(Section(text=text, page=section.page, title=section.title,
                                  kind=section.kind, start_time=section.start_time,
                                  end_time=section.end_time, metadata=dict(section.metadata)))
    return result, removed
