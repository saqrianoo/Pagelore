"""The token estimate, and cutting a text at a number of tokens."""
import pytest

from utils.tokens import SAMPLE_CHARS, estimate_tokens, token_cut, token_limit

ENGLISH = "The contract ends in May. It can be renewed for a year, if both sides agree. "
ARABIC = "ينتهي العقد في شهر مايو. ويمكن تجديده لمدة سنة إذا وافق الطرفان. "
TABLE = "1042,2024-03-17,INV-88213,1450.75,TRUE\n"


def test_tokens_per_character_depend_on_the_text():
    def characters_per_token(text):
        return len(text) / estimate_tokens(text)

    assert 3 < characters_per_token(ENGLISH * 50) < 5
    assert 1.5 < characters_per_token(ARABIC * 50) < 3
    assert 1 < characters_per_token(TABLE * 50) < 2
    assert 1 < characters_per_token("合同将于五月结束。" * 50) < 2
    assert estimate_tokens("") == 0


def test_a_long_text_is_sampled():
    text = (ENGLISH * 40 + ARABIC * 40) * 100
    assert len(text) > 2 * SAMPLE_CHARS
    parts = [text[at:at + SAMPLE_CHARS] for at in range(0, len(text), SAMPLE_CHARS)]
    assert estimate_tokens(text) == pytest.approx(sum(map(estimate_tokens, parts)), rel=0.05)


@pytest.mark.parametrize("text", [ENGLISH * 60, ARABIC * 60, TABLE * 60, "合同将于五月结束。" * 60,
                                  "x" * 3000, "aB3/" * 800, " \n" * 900, "é" * 900])
def test_cutting_a_text_into_parts_keeps_all_of_it(text):
    start, parts = 0, []
    while start < len(text):
        end = token_cut(text, 100, start)
        assert end > start
        parts.append(text[start:end])
        start = end
    assert "".join(parts) == text
    assert all(estimate_tokens(part) <= 101 for part in parts)


def test_it_cuts_at_the_best_end_near_the_limit():
    for text, end in ((ENGLISH * 60, ". "), (ARABIC * 60, ". "), (TABLE * 60, "\n"),
                      ("word " * 500, " "), ("合同将于五月结束。" * 60, "。")):
        part = text[:token_cut(text, 100)]
        assert (part + text[len(part):len(part) + 1]).endswith(end) or part.endswith(end[0])
    paragraphs = (ENGLISH + "\n\n") * 60
    assert paragraphs[:token_cut(paragraphs, 100)].endswith("agree. \n\n")


def test_a_short_text_is_not_cut():
    assert token_cut(ENGLISH, 1000) == token_limit(ENGLISH, 1000) == len(ENGLISH)
    assert token_cut(ENGLISH, 1000, start=30) == len(ENGLISH)
