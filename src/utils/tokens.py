"""How many tokens a text costs a language model, without its tokenizer.

Models count differently and most tokenizers are a download, so this is an
estimate: close to real counts for prose, code and tables (usually within
20 %), and rather too high than too low for most other scripts."""
import re

# Estimates of longer texts come from samples, so they stay fast.
SAMPLE_CHARS = 200_000
SAMPLES = 20

# Long runs are split, so that a cut can fall inside them.
_PIECES = re.compile(r"(?P<code>[A-Za-z0-9+/]{40,100})|(?P<word>[A-Za-z]{1,40})"
                     r"|(?P<digits>[0-9]{1,20})|(?P<space>\s+)|(?P<other>[^\x00-\x7f]{1,20})"
                     r"|(?P<symbol>.)", re.DOTALL)


def _dense(character: str) -> bool:
    """Of a script with about a token per character or syllable (Chinese,
    Japanese, Korean, Thai, Hindi, ...)."""
    return character >= "\u0900" and not "\u1e00" <= character <= "\u20ff"


def _cost(piece: "re.Match") -> float:
    kind, text = piece.lastgroup, piece.group()
    if kind == "word":
        return 1 + 0.13 * max(0, len(text) - 5)
    if kind == "space":  # a single space belongs to the word after it
        return 0 if text == " " else 1
    if kind == "symbol":
        return 0.75
    if kind == "digits":
        return 0.9 * len(text)
    if kind == "code":  # base64, hashes, long paths
        return 0.6 * len(text)
    return sum(0.75 if _dense(character) else 0.5 for character in text)


def estimate_tokens(text: str) -> int:
    """About how many tokens the text is."""
    if len(text) > SAMPLE_CHARS:
        size, step = SAMPLE_CHARS // SAMPLES, len(text) // SAMPLES
        sample = sum(estimate_tokens(text[at:at + size])
                     for at in range(0, step * SAMPLES, step))
        return round(sample * len(text) / SAMPLE_CHARS)
    return round(sum(map(_cost, _PIECES.finditer(text))))


def token_limit(text: str, max_tokens: float, start: int = 0) -> int:
    """Where the first ``max_tokens`` of the text from ``start`` end."""
    total = 0.0
    for piece in _PIECES.finditer(text, start):
        total += _cost(piece)
        if total > max_tokens:
            return piece.start()
    return len(text)


def token_cut(text: str, max_tokens: float, start: int = 0) -> int:
    """Like token_limit, but at the end of a paragraph, line, sentence or
    word when one ends in the last quarter of the part."""
    limit = token_limit(text, max_tokens, start)
    if limit >= len(text):
        return limit
    earliest = limit - (limit - start) // 4
    for ends in (r"\n\s*\n", r"\n", r"[.!?\u061f\u06d4](?=\s)|[\u3002\uff01\uff1f]", r"\s"):
        found = None
        for found in re.finditer(ends, text[earliest:limit + 1]):
            pass
        if found is not None and earliest + found.end() <= limit:
            return earliest + found.end()
    return max(limit, start + 1)
