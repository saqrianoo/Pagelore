"""The ``rules`` extractor: no LLM, no model download. Entities are names
written with capitals ("Bank of Egypt", "Marie Curie"), acronyms ("NASA"),
quoted terms and code identifiers (``camelCase``, ``snake_case``); two
entities in the same sentence are related (co-occurrence, untyped).

Cheap and predictable, but shallow: no types, no descriptions, and scripts
without letter case (Arabic, Chinese, ...) only yield quoted terms and
identifiers. The ``llm`` extractor reads the text instead."""
import re
from typing import List, Tuple

from .extraction import LEADING_TITLES, STOP_WORDS, Extraction, ExtractionBuilder, pairs, sentences

# Words that may join capitalized words inside one name ("Bank of America",
# "Ministry for Foreign Affairs", "Johnson & Johnson"); not "and", which
# mostly lists names ("NASA and SpaceX").
CONNECTOR_WORDS = ("of", "for", "de", "del", "der", "du", "la", "le", "van", "von", "al", "el",
                   "bin", "the", "&")
CONNECTORS = "(?:" + "|".join(re.escape(w) for w in CONNECTOR_WORDS) + ")"
CAPITALIZED = r"[A-Z][\w'’&.-]*\w|[A-Z]"
NAME = re.compile(rf"(?<![\w'’])(?:{CAPITALIZED})(?:\s+(?:{CONNECTORS}\s+)?(?:{CAPITALIZED}))*")
QUOTED = re.compile(r"[\"“«]([^\"”»\n]{2,60})[\"”»]")
IDENTIFIER = re.compile(r"(?<![\w.])(?:[a-z]+(?:[A-Z][a-z0-9]+)+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)"
                        r"(?![\w])")
MAX_NAME_WORDS = 6
# Entities related within one sentence (pairs grow as the square).
MAX_PAIRED_PER_SENTENCE = 8


def _trim(words: List[str]) -> List[str]:
    """Drop leading / trailing connectors and capitalized stop words
    ("The", "In", "However")."""
    connectors = set(CONNECTOR_WORDS)
    while words and (words[0].lower() in STOP_WORDS or words[0].lower() in connectors):
        words = words[1:]
    while words and (words[-1].lower() in STOP_WORDS or words[-1].lower() in connectors):
        words = words[:-1]
    return words


def _sentence_names(sentence: str) -> List[Tuple[str, bool]]:
    """``(name, at_sentence_start)`` for each capitalized name, quoted term
    and identifier in the sentence."""
    found: List[Tuple[str, bool]] = []
    for match in NAME.finditer(sentence):
        words = _trim(match.group(0).rstrip(".-'’").split())
        if not words or len(words) > MAX_NAME_WORDS:
            continue
        # A title alone ("Dr" when the name follows on another line) is
        # not an entity.
        if len(words) == 1 and words[0].lower().rstrip(".") in LEADING_TITLES:
            continue
        at_start = not sentence[:match.start()].strip(" \t\"'“‘([-*•#>0123456789.)")
        # The sentence's first word is capitalized anyway: only trust it as
        # a name when it is part of a longer name or an acronym.
        if at_start and len(words) == 1 and not (len(words[0]) > 1 and words[0].isupper()) \
                and words[0] == match.group(0).split()[0]:
            continue
        found.append((" ".join(words), at_start))
    for match in QUOTED.finditer(sentence):
        term = match.group(1).strip(" .,;:")
        if term and len(term.split()) <= MAX_NAME_WORDS:
            found.append((term, False))
    for match in IDENTIFIER.finditer(sentence):
        found.append((match.group(0), False))
    return found


class RulesExtractor:
    name = "rules"

    def __init__(self, max_entities: int = 20):
        self.max_entities = max_entities

    def extract(self, text: str) -> Extraction:
        builder = ExtractionBuilder(self.max_entities)
        for sentence in sentences(text):
            keys = []
            for name, _ in _sentence_names(sentence):
                key = builder.entity(name)
                if key is not None:
                    keys.append(key)
            for source, target in pairs(keys, MAX_PAIRED_PER_SENTENCE):
                builder.relation(source, target)
        return builder.build()
