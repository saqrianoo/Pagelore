"""The compact keyword index without a database: reading a tsquery, and
picking the best scores."""
import numpy as np
import pytest

from models.KeywordIndexModel import (SEGMENT_BITS, QueryExpression, SegmentScores,
                                      inverse_frequency)

# Which of four chunks hold each word.
HOLDING = {"cat": [1, 1, 0, 0], "dog": [0, 1, 1, 0], "it's": [1, 0, 0, 1]}


def matches(tsquery):
    expression = QueryExpression(tsquery)
    found = expression.matches(
        lambda word: np.array(HOLDING.get(word, [0, 0, 0, 0]), bool))
    return found.astype(int).tolist(), expression.exact


@pytest.mark.parametrize("tsquery, found", [
    ("'cat'", [1, 1, 0, 0]),
    ("'cat' & 'dog'", [0, 1, 0, 0]),
    ("'cat' | 'dog'", [1, 1, 1, 0]),
    ("!'cat'", [0, 0, 1, 1]),
    ("!!'cat'", [1, 1, 0, 0]),
    ("'cat' & !'dog'", [1, 0, 0, 0]),
    ("'dog' | 'cat' & !'dog'", [1, 1, 1, 0]),     # & binds closer than |
    ("( 'dog' | 'cat' ) & !'dog'", [1, 0, 0, 0]),
    ("!( 'cat' | 'dog' )", [0, 0, 0, 1]),
    ("'it''s'", [1, 0, 0, 1]),
    ("'missing' | 'dog'", [0, 1, 1, 0]),
])
def test_expressions(tsquery, found):
    assert matches(tsquery) == (found, True)


@pytest.mark.parametrize("tsquery, found", [
    ("'cat' <-> 'dog'", [0, 1, 0, 0]),            # both words, in some order
    ("'cat' <2> 'dog' | 'it''s'", [1, 1, 0, 1]),
    ("!( 'cat' <-> 'dog' )", [1, 1, 1, 1]),       # may be in another order
    ("'cat' & !( 'cat' <-> 'dog' )", [1, 1, 0, 0]),
])
def test_phrases_leave_no_match_out(tsquery, found):
    assert matches(tsquery) == (found, False)


def test_words_with_quotes_and_backslashes():
    assert QueryExpression(r"'it''s' & 'a\\b' & 'x&y'").lexemes == ["it's", "a\\b", "x&y"]


@pytest.mark.parametrize("tsquery", ["'cat' &", "( 'cat'", "'cat' 'dog'", "'cat' )"])
def test_what_is_not_a_query(tsquery):
    with pytest.raises(ValueError):
        QueryExpression(tsquery)


def test_the_best_scores_of_several_segments():
    rng = np.random.default_rng(1)
    result, everything = SegmentScores(), []
    for segment in (0, 3):
        # Few different values: many ties, which go by chunk id.
        scores = rng.integers(0, 6, 1000).astype("f4")
        result.scores[1, segment] = scores
        everything += [(-score, (segment << SEGMENT_BITS) + i)
                       for i, score in enumerate(scores.tolist()) if score > 0]
    everything.sort()
    for count in (1, 10, 400, 5000):
        ids, scores = result.best(count)
        assert [(-s, i) for s, i in zip(scores.tolist(), ids.tolist())] == everything[:count]


def test_no_scores():
    ids, scores = SegmentScores().best(10)
    assert len(ids) == len(scores) == 0


def test_inverse_frequency():
    assert inverse_frequency(1000, 1) > inverse_frequency(1000, 500) > 0
    assert inverse_frequency(10, 10) > 0
    assert inverse_frequency(5, 10) == inverse_frequency(10, 10)
