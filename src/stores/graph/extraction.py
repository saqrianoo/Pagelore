"""What an extractor finds in a chunk, and how entity names are made one:
``normalize_name`` maps the ways a name is written ("The ACME Corp.",
"ACME corp") to one key, so the same entity found in several chunks or
documents is one node."""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

MAX_NAME_CHARS = 256
MAX_DESCRIPTION_CHARS = 1000
MAX_RELATION_CHARS = 128
# Query word sequences tried as entity names.
MAX_NAME_WORDS = 6

LEADING_ARTICLES = frozenset({"the", "a", "an"})
# Titles dropped from the start of a name ("Dr. Mona Fawzy", "المهندسة نادية
# فؤاد" are the same person as "Mona Fawzy", "نادية فؤاد"). Case-folded,
# without their dot.
LEADING_TITLES = frozenset("""
dr mr mrs ms mx miss prof professor sir dame eng
د الدكتور الدكتورة المهندس المهندسة الأستاذ الأستاذة الاستاذ الاستاذة السيد السيدة الشيخ
""".split())
# Name variants: a name contained in at most this many longer names of a
# project is linked to them ("Colossus" and "Colossus computer"); one in
# more is a common word ("league", "station"), not a variant.
MAX_NAME_VARIANTS = 8
_POSSESSIVE = re.compile(r"['’]s\b")
_POSSESSIVE_ANY_CASE = re.compile(r"['’][sS]\b")
_NON_WORD = re.compile(r"[\W_]+")

# Words that are never an entity on their own (sentence starts, pronouns,
# question words, ...). Lower case.
STOP_WORDS = frozenset("""
a about above after again against all also am an and any are as at be because been
before being below between both but by can could did do does doing down during each
even ever every few for from further had has have having he her here hers herself him
himself his how however i if in into is it its itself just let me more most my myself
no nor not now of off on once only or other our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there these they
this those through to too under until up very was we were what when where which while
who whom whose why will with would yes yet you your yours yourself yourselves
according although another many may might must much one ones per since still thus
via within without first second new see figure table section chapter page note notes
""".split())


def normalize_name(name: str) -> str:
    """The key that makes names one entity: NFKC, case-folded,
    possessives, punctuation, a leading article and leading titles ("Dr.",
    "المهندسة") dropped, spaces collapsed. Empty when nothing is left."""
    if not name:
        return ""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = _POSSESSIVE.sub("", text)
    words = _NON_WORD.sub(" ", text).split()
    if len(words) > 1 and words[0] in LEADING_ARTICLES:
        words = words[1:]
    # A title goes when a name is left after it ("Professor of Medicine"
    # keeps its head word).
    while len(words) > 1 and words[0] in LEADING_TITLES and words[1] not in STOP_WORDS:
        words = words[1:]
    return " ".join(words)[:MAX_NAME_CHARS].strip()


def name_runs(key: str, max_words: int = MAX_NAME_WORDS) -> List[str]:
    """The runs of 1 to ``max_words`` words inside a normalized name, the
    whole name excepted: the shorter names it contains ("colossus" in
    "colossus computer")."""
    words = key.split()
    runs: Dict[str, None] = {}
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + max_words) + 1):
            if end - start < len(words):
                runs[" ".join(words[start:end])] = None
    return list(runs)


def variant_keys(key: str) -> List[str]:
    """The shorter names inside ``key`` that may be the same entity: valid
    names of three characters or more."""
    return [run for run in name_runs(key) if len(run) >= 3 and is_valid_key(run)]


def is_valid_key(key: str) -> bool:
    """A normalized name worth a node: not a stop word, not one character,
    not only digits."""
    if len(key) < 2 or key in STOP_WORDS:
        return False
    words = key.split()
    return not all(w in STOP_WORDS or w.isdigit() for w in words)


def query_words(query: str) -> List[str]:
    """The query's words as written (NFKC, possessives and punctuation
    dropped)."""
    text = _POSSESSIVE_ANY_CASE.sub("", unicodedata.normalize("NFKC", query or ""))
    return _NON_WORD.sub(" ", text).split()


def query_name_spans(query: str, max_words: int = MAX_NAME_WORDS
                     ) -> Dict[str, List[Tuple[int, int]]]:
    """Every run of 1 to ``max_words`` query words, normalized as a name,
    with the word spans it covers (to prefer the longest match)."""
    words = [w.casefold() for w in query_words(query)]
    spans: Dict[str, List[Tuple[int, int]]] = {}
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + max_words) + 1):
            key = normalize_name(" ".join(words[start:end]))
            if is_valid_key(key):
                spans.setdefault(key, []).append((start, end))
    return spans


def partial_name_spans(query: str, spans: Dict[str, List[Tuple[int, int]]],
                       taken: Iterable[str]) -> Dict[str, List[Tuple[int, int]]]:
    """The spans that may be part of a longer entity name ("VERA-2" of
    "VERA-2 trial"): outside the ``taken`` (exactly matched) names, of
    three characters or more, and two words or more, or one written with
    a capital or a digit (a name, not a common word)."""
    words = query_words(query)
    used: Set[int] = set()
    for key in taken:
        for start, end in spans.get(key, ()):
            used.update(range(start, end))
    partial: Dict[str, List[Tuple[int, int]]] = {}
    for key, occurrences in spans.items():
        if key in taken or len(key) < 3:
            continue
        for start, end in occurrences:
            if used & set(range(start, end)):
                continue
            if len(key.split()) >= 2 or any(c.isupper() or c.isdigit()
                                            for word in words[start:end] for c in word):
                partial.setdefault(key, []).append((start, end))
    return partial


def longest_matches(spans: Dict[str, List[Tuple[int, int]]], found: Iterable[str]) -> List[str]:
    """The found names, dropping those whose every occurrence lies inside
    a longer found one ("america" in "bank of america")."""
    found = [key for key in found if key in spans]
    occurrences = sorted(((s, e, key) for key in found for s, e in spans[key]),
                         key=lambda item: (-(item[1] - item[0]), item[0]))
    taken: Set[int] = set()
    kept: Dict[str, None] = {}
    for start, end, key in occurrences:
        positions = set(range(start, end))
        if positions & taken:
            continue
        taken |= positions
        kept[key] = None
    return list(kept)


def clip(text: Optional[str], limit: int) -> Optional[str]:
    """One line, at most ``limit`` characters; None when empty."""
    if not text:
        return None
    text = " ".join(str(text).split())
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text or None


@dataclass
class ExtractedEntity:
    key: str                     # normalized_name
    name: str
    entity_type: Optional[str] = None
    description: Optional[str] = None
    count: int = 1               # occurrences in the chunk


@dataclass
class ExtractedRelation:
    source: str                  # entity keys
    target: str
    relation: Optional[str] = None
    description: Optional[str] = None
    weight: float = 1.0


@dataclass
class Extraction:
    """One chunk's entities (unique keys) and relations (between them)."""

    entities: List[ExtractedEntity] = field(default_factory=list)
    relations: List[ExtractedRelation] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class ExtractionBuilder:
    """Collects entities and relations, merging repeats, then keeps the
    ``max_entities`` most frequent entities (first found on ties) and the
    relations between kept ones."""

    def __init__(self, max_entities: int):
        self.max_entities = max_entities
        self.entities: Dict[str, ExtractedEntity] = {}
        self.order: Dict[str, int] = {}
        self.relations: Dict[Tuple[str, str, Optional[str]], ExtractedRelation] = {}

    def entity(self, name: str, entity_type: Optional[str] = None,
               description: Optional[str] = None) -> Optional[str]:
        """Add (or count again) an entity; its key, None when the name is
        not a valid entity."""
        name = clip(name, MAX_NAME_CHARS)
        key = normalize_name(name or "")
        if not is_valid_key(key):
            return None
        description = clip(description, MAX_DESCRIPTION_CHARS)
        found = self.entities.get(key)
        if found is None:
            self.entities[key] = ExtractedEntity(key, name, entity_type, description)
            self.order[key] = len(self.order)
        else:
            found.count += 1
            found.entity_type = found.entity_type or entity_type
            if description and description != found.description:
                found.description = clip(f"{found.description} {description}"
                                         if found.description else description,
                                         MAX_DESCRIPTION_CHARS)
        return key

    def relation(self, source: str, target: str, relation: Optional[str] = None,
                 description: Optional[str] = None, weight: float = 1.0) -> None:
        if source == target:
            return
        relation = clip(relation, MAX_RELATION_CHARS)
        if relation is None:
            # Co-occurrence is undirected: one key per pair.
            source, target = sorted((source, target))
        key = (source, target, relation.lower() if relation else None)
        found = self.relations.get(key)
        if found is None:
            self.relations[key] = ExtractedRelation(
                source, target, relation, clip(description, MAX_DESCRIPTION_CHARS), weight)
        else:
            found.weight += weight

    def build(self) -> Extraction:
        ranked = sorted(self.entities.values(),
                        key=lambda e: (-e.count, self.order[e.key]))[:self.max_entities]
        kept = {e.key for e in ranked}
        relations = [r for r in self.relations.values()
                     if r.source in kept and r.target in kept]
        return Extraction(entities=sorted(ranked, key=lambda e: self.order[e.key]),
                          relations=relations[:self.max_entities * 3])


# Abbreviations whose dot does not end a sentence ("Dr. Lina Rahman",
# "د. لينا رحمن"). Case-folded, without the final dot.
NON_FINAL_ABBREVIATIONS = frozenset("dr mr mrs ms mx prof eng vs e.g i.e د".split())
_SENTENCE_BREAK = re.compile(r"(?<=[.!?؟。])\s+|\n\s*\n|\n(?=\s*[-*•]\s)")


def sentences(text: str) -> List[str]:
    """Rough sentence split: end punctuation followed by a space, and
    blank lines. A title or abbreviation's dot ("Dr.", "e.g.") is not an
    end."""
    out: List[str] = []
    start = 0
    text = text or ""
    for match in _SENTENCE_BREAK.finditer(text):
        before = text[start:match.start()]
        last = before.rsplit(None, 1)[-1] if before.strip() else ""
        if not match.group(0).count("\n") and last.endswith(".") \
                and last[:-1].lower().lstrip("([\"'“‘") in NON_FINAL_ABBREVIATIONS:
            continue
        out.append(before)
        start = match.end()
    out.append(text[start:])
    return [p.strip() for p in out if p and p.strip()]


def pairs(keys: Sequence[str], limit: int) -> List[Tuple[str, str]]:
    """Unordered pairs of distinct keys, from the first ``limit`` keys."""
    unique = list(dict.fromkeys(keys))[:limit]
    return [(a, b) for i, a in enumerate(unique) for b in unique[i + 1:]]
