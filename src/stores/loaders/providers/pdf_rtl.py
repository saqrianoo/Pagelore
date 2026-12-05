"""Text of PDF pages in right-to-left scripts (Arabic, Hebrew, ...).

A PDF stores glyphs, not text, and producers write right-to-left text in
different orders: some in reading order, some left to right as it is drawn,
some in pieces (Chrome splits words at marks such as tanween). pypdf returns
the words of each line reversed, and pdfium's own text keeps those pieces in
the wrong order. So each line is rebuilt from pdfium's character boxes:

* the characters are ordered right to left by position, each mark
  (harakat, tanween) after the letter it sits on, and spaces put where the
  letters' advance boxes leave a gap (pdfium's own spaces are not always
  where the gap is);
* runs of left-to-right text inside (numbers, Latin words) are turned back
  to read left to right;
* the letters of a ligature glyph (lam-alef, lam-meem) share one box, so
  their order comes from the glyph's text, which pdfium sometimes writes
  backwards: lam ligatures are turned to start with the lam, others when
  most of the page's lam ligatures were backwards;
* fathatan drawn over a final alef is typed on the letter before it.

Lines without right-to-left letters keep pdfium's text.
"""
import bisect
import re
import unicodedata
from typing import List, Optional, Sequence, Tuple

Box = Tuple[float, float, float, float]  # left, bottom, right, top
# A character, its glyph's box and its advance box (pdfium's "loose" box:
# the advance width by the font height, so the letters of a word touch).
Char = Tuple[str, Optional[Box], Optional[Box]]

RTL_LETTERS = re.compile("[֐-ࣿיִ-﷿ﹰ-﻿]")
FATHATAN_ON_ALEF = re.compile("(?<=[ب-ي])اً")
DIGITS = re.compile("[0-9٠-٩۰-۹]")
# A gap between two letters' advance boxes wider than this share of the line
# height is a space (a space is 0.2-0.5 of it; letters of a word touch).
SPACE_GAP = 0.1


def is_rtl(ch: str) -> bool:
    return unicodedata.bidirectional(ch) in ("R", "AL")


def is_ltr(ch: str) -> bool:
    return unicodedata.bidirectional(ch) == "L"


def is_mark(ch: str) -> bool:
    return unicodedata.category(ch) in ("Mn", "Me")


def textpage_chars(textpage) -> List[Char]:
    """(character, box, advance box) for every character of a pypdfium2
    text page; the boxes are None for characters pdfium made up (line breaks)."""
    count = textpage.count_chars()
    text = textpage.get_text_range()
    if len(text) != count:  # characters outside the BMP: read one at a time
        text = "".join(textpage.get_text_range(index, 1) or " " for index in range(count))

    def box(index, loose):
        try:
            return tuple(textpage.get_charbox(index, loose=loose))
        except Exception:
            return None

    return [(text[index], box(index, False), box(index, True)) for index in range(count)]


def rtl_page_text(chars: Sequence[Char]) -> str:
    """The page's text, lines in pdfium's order, each in reading order."""
    chars = fix_ligatures(list(chars))
    return "\n".join(line_text(line) for line in visual_lines(chars))


def fix_ligatures(chars: List[Char]) -> List[Char]:
    groups, index = [], 0
    while index < len(chars):
        end = index + 1
        while (end < len(chars) and chars[index][1] is not None
               and chars[end][1] == chars[index][1]):
            end += 1
        letters = "".join(ch for ch, *_ in chars[index:end])
        if end - index > 1 and all(is_rtl(ch) for ch in letters):
            groups.append((index, end, letters))
        index = end
    # Lam ligatures (lam-alef, lam-meem, ...) start with the lam; other
    # ligatures follow the page's lam ligatures (pdfium writes them backwards
    # in some pieces of a page and not in others, so the lam decides first).
    backwards = sum(1 for *_, g in groups if g[-1] == "ل" and g[0] != "ل")
    forwards = sum(1 for *_, g in groups if g[0] == "ل" and g[-1] != "ل")
    for start, end, letters in groups:
        if letters[-1] == "ل" and letters[0] != "ل":
            turn = True
        elif letters[0] == "ل":
            turn = False
        else:
            turn = backwards > forwards
        if turn:
            chars[start:end] = chars[start:end][::-1]
    return chars


def visual_lines(chars: Sequence[Char]) -> List[List[Char]]:
    """pdfium's lines, with neighbouring pieces of one visual line joined."""
    pieces, piece = [], []
    for char in chars:
        if char[0] in "\r\n":
            if piece:
                pieces.append(piece)
            piece = []
        elif char[1] is not None or char[0].isspace():
            piece.append(char)
    if piece:
        pieces.append(piece)

    lines, last_span = [], None
    for piece in pieces:
        span = _vertical_span(piece)
        if lines and span and last_span and _same_line(span, last_span):
            lines[-1].extend(piece)
            last_span = (min(span[0], last_span[0]), max(span[1], last_span[1]))
        else:
            lines.append(list(piece))
            last_span = span or last_span
    return lines


def _vertical_span(piece):
    boxes = [box for ch, box, _ in piece if box and not ch.isspace() and box[3] > box[1]]
    return (min(b[1] for b in boxes), max(b[3] for b in boxes)) if boxes else None


def _same_line(a, b) -> bool:
    overlap = min(a[1], b[1]) - max(a[0], b[0])
    return overlap > 0.5 * min(a[1] - a[0], b[1] - b[0])


def line_text(line: Sequence[Char]) -> str:
    if not any(is_rtl(ch) for ch, *_ in line):
        return "".join(ch for ch, *_ in line)
    # The line's direction is its first letter's, in pdfium's order (which
    # follows the content stream, mostly reading order).
    rtl = next((is_rtl(ch) for ch, *_ in line if is_rtl(ch) or is_ltr(ch)), True)
    letters = [(ch, box, loose or box) for ch, box, loose in line if box and not ch.isspace()]
    bases = [char for char in letters if not is_mark(char[0])]
    # The letter before each mark in pdfium's order.
    stream_base, last = {}, None
    for position, char in enumerate(letters):
        if is_mark(char[0]):
            stream_base[position] = last
        else:
            last = char
    if not bases:
        return "".join(ch for ch, *_ in line).strip()
    height = max(b[2][3] for b in bases) - min(b[2][1] for b in bases)

    # Letters by position, the marks after the letter they sit on. A letter's
    # extent covers its marks: a mark can fill the gap to the next letter.
    bases.sort(key=lambda char: _center(char[1]), reverse=rtl)
    attached = [[base[0]] for base in bases]
    extents = [[base[2][0], base[2][2]] for base in bases]
    # Letters left to right, to look up the few near each mark.
    order = sorted(range(len(bases)), key=lambda i: _center(bases[i][1]))
    centers = [_center(bases[i][1]) for i in order]
    index_of = {id(base): i for i, base in enumerate(bases)}
    for position, (ch, box, _) in enumerate(letters):
        if is_mark(ch):
            before = stream_base.get(position)
            if before is not None and _distance(box, before[1]) <= SPACE_GAP * height:
                target = index_of[id(before)]  # right after its letter, and on it
            else:
                at = bisect.bisect_left(centers, _center(box))
                near = order[max(at - 3, 0):at + 3]
                target = min(near, key=lambda i: _distance(box, bases[i][1]))
            attached[target].append(ch)
            extents[target] = [min(extents[target][0], box[0]), max(extents[target][1], box[2])]

    out: List[str] = []
    for index, group in enumerate(attached):
        if index:
            before, after = extents[index - 1], extents[index]
            gap = before[0] - after[1] if rtl else after[0] - before[1]
            if gap > SPACE_GAP * height:
                out.append(" ")
        out.extend(group)
    # Fathatan drawn over the alef is typed on the letter before it ("يومًا").
    return FATHATAN_ON_ALEF.sub("ًا", "".join(_turn_runs(out, rtl))).strip()


def _center(box: Box) -> float:
    return (box[0] + box[2]) / 2


def _distance(mark: Box, base: Box) -> float:
    """How far a mark's middle is from a letter (0 when above or below it)."""
    x = _center(mark)
    return 0.0 if base[0] <= x <= base[2] else min(abs(x - base[0]), abs(x - base[2]))


MIRRORED = dict(zip("()[]{}<>«»‹›", ")(][}{><»«›‹"))
# Separators that join two numbers into one ("1,250.5", "10:30", "3/4").
NUMBER_SEPARATORS = set(".,:/-+")


def _turn_runs(chars: List[str], rtl: bool) -> List[str]:
    """The line in reading order from the characters in visual order.

    Runs of the other direction are turned back: Latin words and numbers in
    a right-to-left line (with the spaces and punctuation between Latin
    words, and one separator inside a number), Arabic or Hebrew words in a
    left-to-right line. Brackets and quotes outside them are drawn mirrored
    in right-to-left text, so they are swapped back."""
    def other(ch):
        return (is_ltr(ch) or bool(DIGITS.match(ch))) if rtl else is_rtl(ch)

    def neutral(ch):
        return not (is_rtl(ch) or is_ltr(ch) or DIGITS.match(ch))

    result, turned, index = list(chars), [False] * len(chars), 0
    while index < len(result):
        if not other(result[index]):
            index += 1
            continue
        end = index + 1
        while end < len(result):
            if other(result[end]):
                end += 1
                continue
            stop = end
            while stop < len(result) and neutral(result[stop]):
                stop += 1
            if stop < len(result) and _joins(result[end - 1], result[end:stop], result[stop], rtl):
                end = stop
            else:
                break
        result[index:end] = result[index:end][::-1]
        turned[index:end] = [True] * (end - index)
        index = end
    flip = (lambda i: not turned[i]) if rtl else (lambda i: turned[i])
    return [MIRRORED.get(ch, ch) if flip(i) else ch for i, ch in enumerate(result)]


def _joins(before: str, gap: List[str], after: str, rtl: bool) -> bool:
    """Whether the neutrals between two runs make them one: any between
    two Latin (or two Arabic) letters, one separator between two digits."""
    if not rtl:
        return is_rtl(after)
    if is_ltr(before) and is_ltr(after):
        return True
    if DIGITS.match(before) and DIGITS.match(after):
        return len(gap) == 1 and gap[0] in NUMBER_SEPARATORS
    return False
