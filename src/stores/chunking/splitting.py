"""Span-based text splitting shared by the chunking strategies.

Everything works on ``(start, end)`` character ranges into one text, never
on copies, so every chunk knows exactly where it came from. A separator
stays attached to the start of the piece after it (and is trimmed away when
the chunk is built), so no text is ever dropped.
"""
import re
import threading
from collections import deque
from typing import Callable, List, Optional, Pattern, Sequence, Tuple

Span = Tuple[int, int]

# Words with a period that does not end the sentence: titles before a name
# ("Dr. Amina", "د. أمينة", "أ. محمد") and Latin abbreviations. Words that
# often end a sentence too ("etc.", "Inc.") are left out.
NON_FINAL_ABBREVIATIONS = ("Dr", "Mr", "Mrs", "Ms", "Mx", "Prof", "Eng", "vs", "e.g", "i.e", "د", "أ")
_AFTER_ABBREVIATION = "".join(rf"(?<!\b(?i:{re.escape(word)})\.)" for word in NON_FINAL_ABBREVIATIONS)
# "م." is a title after a word ("زارها م. عادل") but ends a year ("عام 2023 م.").
_AFTER_ABBREVIATION += r"(?<![^\d\s]\sم\.)"
# A list number at the start of a line ("1. Book the tickets", indented up to
# four spaces or a tab) belongs to its item. Lookbehinds need a fixed width,
# hence one per indent and digit count.
_AFTER_LIST_NUMBER = "".join(rf"(?<!{start}{indent}\d{{{digits}}}\.)"
                             for start in ("^", "\n")
                             for indent in ("", " ", "  ", "   ", "    ", "\t")
                             for digits in (1, 2))
# Sentence ends: whitespace after . ! ? ؟ … (optionally after a closing quote
# or bracket) unless the period ends an abbreviation or a list number, right
# after CJK full stops (which need no space), and blank lines.
SENTENCE_PATTERN = (rf"(?<=[.!?؟…]){_AFTER_ABBREVIATION}{_AFTER_LIST_NUMBER}\s+"
                    r"|(?<=[.!?؟…][\"'”’)\]])\s+|(?<=[。！？])|\n\s*\n")
PARAGRAPH_PATTERN = r"\n\s*\n"
# Paragraphs, sentences, lines, words, then characters ("" = hard split).
# Sentences come before lines: PDF and other hard-wrapped text breaks lines
# mid-sentence (and at hyphens, "real-\ntime"), so splitting a long
# paragraph at line breaks would start and end chunks mid-sentence. Text
# without sentence ends (lists, tables, code) still falls through to lines.
DEFAULT_SEPARATORS = [PARAGRAPH_PATTERN, SENTENCE_PATTERN, r"\n", r"\s+", ""]


class ChunkingError(ValueError):
    """Bad chunking settings, or the text could not be chunked."""


def compile_separators(separators: Sequence[str], is_regex: bool) -> List[Optional[Pattern]]:
    """Compiled patterns; ``None`` stands for the hard split ("")."""
    compiled = []
    for separator in separators:
        if separator == "":
            compiled.append(None)
            continue
        try:
            compiled.append(re.compile(separator if is_regex else re.escape(separator)))
        except re.error as error:
            raise ChunkingError(f"Invalid separator pattern {separator!r}: {error}")
    return compiled


class LengthFunction:
    """Measures text in characters or tokens and makes fixed windows."""

    _encodings = {}
    _lock = threading.Lock()

    def __init__(self, unit: str = "chars", encoding: str = "cl100k_base"):
        self.unit = unit
        self._encoding = self._load_encoding(encoding) if unit == "tokens" else None

    @classmethod
    def _load_encoding(cls, name: str):
        with cls._lock:
            if name not in cls._encodings:
                try:
                    import tiktoken
                except ImportError:
                    raise ChunkingError("Counting tokens needs tiktoken "
                                        "(uv sync --extra tiktoken); use length_unit=chars.")
                try:
                    cls._encodings[name] = tiktoken.get_encoding(name)
                except ValueError:
                    raise ChunkingError(f"Unknown token encoding '{name}'.")
                except Exception as error:  # the encoding file is fetched on first use
                    raise ChunkingError(f"The token encoding '{name}' could not be loaded "
                                        f"(it is downloaded on first use): {error}")
            return cls._encodings[name]

    def __call__(self, text: str) -> int:
        if self._encoding is None:
            return len(text)
        return len(self._encoding.encode(text, disallowed_special=()))

    def windows(self, text: str, start: int, end: int, size: int, overlap: int = 0) -> List[Span]:
        """Consecutive windows of ``size`` units, each ``overlap`` units into the last."""
        step = max(size - overlap, 1)
        if self._encoding is None:
            spans, position = [], start
            while position < end:
                spans.append((position, min(position + size, end)))
                if position + size >= end:
                    break
                position += step
            return spans

        tokens = self._encoding.encode(text[start:end], disallowed_special=())
        if not tokens:
            return [(start, end)] if start < end else []
        decoded, offsets = self._encoding.decode_with_offsets(tokens)
        if decoded != text[start:end]:  # cannot map tokens back; fall back to characters
            return LengthFunction("chars").windows(text, start, end, size * 4, overlap * 4)
        spans, index = [], 0
        while index < len(tokens):
            stop = index + size
            spans.append((start + offsets[index],
                          start + offsets[stop] if stop < len(tokens) else end))
            if stop >= len(tokens):
                break
            index += step
        return spans


def split_at(pattern: Pattern, text: str, start: int, end: int) -> List[Span]:
    """Cut ``[start, end)`` at every match start of ``pattern``."""
    cuts = [start]
    for match in pattern.finditer(text, start, end):
        if cuts[-1] < match.start() < end:
            cuts.append(match.start())
    cuts.append(end)
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if a < b]


def recursive_spans(text: str, start: int, end: int, patterns: Sequence[Optional[Pattern]],
                    length: LengthFunction, size: int) -> List[Span]:
    """Pieces of ``[start, end)`` that each fit ``size``: split by the first
    separator found, and split pieces that are still too long by the next
    ones. A piece no separator can split is returned as it is."""
    if length(text[start:end]) <= size:
        return [(start, end)]
    for index, pattern in enumerate(patterns):
        if pattern is None:
            return length.windows(text, start, end, size)
        pieces = split_at(pattern, text, start, end)
        if len(pieces) < 2:
            continue
        spans = []
        for a, b in pieces:
            if length(text[a:b]) <= size:
                spans.append((a, b))
            else:
                spans.extend(recursive_spans(text, a, b, patterns[index + 1:], length, size))
        return spans
    return [(start, end)]


def merge_spans(text: str, spans: Sequence[Span], length: LengthFunction,
                size: int, overlap: int) -> List[Span]:
    """Join neighbouring pieces into chunks of at most ``size``, each chunk
    starting with up to ``overlap`` worth of the end of the one before."""
    chunks, window, total = [], deque(), 0
    for a, b in spans:
        n = length(text[a:b])
        if window and total + n > size:
            chunks.append((window[0][0], window[-1][1]))
            while window and (total > overlap or total + n > size):
                total -= window.popleft()[2]
        window.append((a, b, n))
        total += n
    if window:
        chunks.append((window[0][0], window[-1][1]))
    return chunks


def trim_span(text: str, start: int, end: int) -> Optional[Span]:
    """The span without leading / trailing whitespace; None if nothing is left."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def split_and_merge(text: str, start: int, end: int, patterns: Sequence[Optional[Pattern]],
                    length: LengthFunction, size: int, overlap: int) -> List[Span]:
    """Recursive split, merge with overlap, trim; the usual pipeline."""
    if patterns and patterns[0] is None:
        # Only the hard split: fixed windows. Merging can not overlap pieces
        # that are each a full chunk, so the windows carry the overlap.
        merged = length.windows(text, start, end, size, overlap)
    else:
        merged = merge_spans(text, recursive_spans(text, start, end, patterns, length, size),
                             length, size, overlap)
    spans = []
    for a, b in merged:
        trimmed = trim_span(text, a, b)
        if trimmed and (not spans or spans[-1] != trimmed):
            spans.append(trimmed)
    return spans


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile (numpy's default method)."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * min(max(q, 0.0), 100.0) / 100.0
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)
