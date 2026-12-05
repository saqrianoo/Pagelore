import json

import numpy as np
import pytest
from pydantic import ValidationError

from routes.schemas.data import GraphSettingsRequest
from routes.schemas.retrieval import GraphRetrievalModel, RetrieveRequest
from stores.graph import gliner_extractor
from stores.graph.extraction import (ExtractionBuilder, is_valid_key, longest_matches,
                                     name_runs, normalize_name, pairs, partial_name_spans,
                                     query_name_spans, sentences, variant_keys)
from stores.graph.gliner_extractor import (GlinerExtractor, GlinerModelError,
                                           GlinerNotInstalledError, windows)
from stores.graph.llm_extractor import ChunkText, LLMExtractor, extraction_from_reply
from stores.graph.ppr import personalized_pagerank
from stores.graph.rules import RulesExtractor
from stores.graph.settings import GraphRetrievalOptions, GraphSettings
from fakes import make_fake_llm


# --- names ------------------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    ("Bank of Egypt", "bank of egypt"),
    ("  The  Bank of Egypt's ", "bank of egypt"),
    ("NASA", "nasa"),
    ("Marie-Curie", "marie curie"),
    ("ＡＢＣ Corp", "abc corp"),       # NFKC
    ("The", "the"),                   # one word: the article stays
    ("Dr. Mona Fawzy", "mona fawzy"),  # titles go
    ("Prof. Dr. Ada Lovelace", "ada lovelace"),
    ("المهندسة نادية فؤاد", "نادية فؤاد"),
    ("د. أحمد زويل", "أحمد زويل"),
    ("Dr.", "dr"),                    # nothing left after it: the title stays
    ("Professor of Medicine", "professor of medicine"),  # a title before "of" stays
    ("", ""),
    ("...", ""),
])
def test_normalize_name(name, key):
    assert normalize_name(name) == key


@pytest.mark.parametrize("key, valid", [
    ("nasa", True), ("bank of egypt", True), ("a", False), ("the", False),
    ("2024", False), ("the 2024", False), ("covid 19", True),
])
def test_is_valid_key(key, valid):
    assert is_valid_key(key) is valid


def test_query_spans_prefer_the_longest_match():
    spans = query_name_spans("Who founded the Bank of America in 1904?")
    assert "bank of america" in spans and "america" in spans
    assert "the" not in spans and "1904" not in spans
    kept = longest_matches(spans, ["america", "bank of america", "unknown"])
    assert kept == ["bank of america"]
    # Both kept when they appear apart.
    spans = query_name_spans("America and the Bank of America")
    assert sorted(longest_matches(spans, ["america", "bank of america"])) == \
        ["america", "bank of america"]


def test_name_runs_and_variant_keys():
    assert name_runs("colossus") == []
    assert name_runs("2019 champions league final") == [
        "2019", "2019 champions", "2019 champions league", "champions",
        "champions league", "champions league final", "league", "league final", "final"]
    assert len(max(name_runs("a b c d e f g h"), key=len).split()) == 6
    # The shorter names worth a variant link: valid, three characters or more.
    assert variant_keys("2019 champions league final") == [
        "2019 champions", "2019 champions league", "champions", "champions league",
        "champions league final", "league", "league final", "final"]
    assert variant_keys("vera 2 trial") == ["vera", "vera 2", "2 trial", "trial"]
    assert variant_keys("محطة بنبان للطاقة الشمسية")[:2] == ["محطة", "محطة بنبان"]


def test_partial_name_spans():
    query = "What did the VERA-2 study find about Mona Fawzy and the computer?"
    spans = query_name_spans(query)
    partial = partial_name_spans(query, spans, taken=["mona fawzy"])
    # A capital or a digit, or two words or more.
    assert "vera 2" in partial and "vera" in partial and "2 study" in partial
    assert "study" not in partial and "computer" not in partial
    # Not inside an exact match, nor shorter than three characters.
    assert not any("mona" in key or "fawzy" in key for key in partial)
    assert all(len(key) >= 3 for key in partial)
    # Arabic has no capitals: two words or more.
    query = "ماذا بنت محطة بنبان؟"
    partial = partial_name_spans(query, query_name_spans(query), taken=[])
    assert "محطة بنبان" in partial and "بنبان" not in partial


def test_sentences_and_pairs():
    assert sentences("One. Two!\n\nThree\n- four") == ["One.", "Two!", "Three", "- four"]
    assert pairs(["a", "b", "a", "c"], 10) == [("a", "b"), ("a", "c"), ("b", "c")]
    assert pairs(["a", "b", "c"], 2) == [("a", "b")]


def test_sentences_do_not_end_at_a_title():
    text = "Novagen hired Dr. Lina Rahman. Mr. Omar Haddad met Prof. Sara Ali, e.g. here."
    assert sentences(text) == ["Novagen hired Dr. Lina Rahman.",
                               "Mr. Omar Haddad met Prof. Sara Ali, e.g. here."]
    assert sentences("عينت الشركة د. لينا رحمن. ثم سافرت.") == [
        "عينت الشركة د. لينا رحمن.", "ثم سافرت."]
    # A blank line still ends the sentence.
    assert sentences("Then Dr.\n\nNext.") == ["Then Dr.", "Next."]


def test_builder_merges_repeats_and_keeps_the_most_frequent():
    builder = ExtractionBuilder(max_entities=2)
    a = builder.entity("NASA", "organization", "A space agency.")
    builder.entity("nasa", None, "Launches rockets.")
    b = builder.entity("SpaceX")
    builder.entity("SpaceX")
    c = builder.entity("Boeing")
    assert builder.entity("the") is None
    builder.relation(a, b)
    builder.relation(b, a)            # co-occurrence: the same pair
    builder.relation(a, c)
    builder.relation(a, a)            # self loops dropped
    extraction = builder.build()
    assert [e.key for e in extraction.entities] == ["nasa", "spacex"]
    nasa = extraction.entities[0]
    assert nasa.count == 2 and nasa.entity_type == "organization"
    assert nasa.description == "A space agency. Launches rockets."
    assert len(extraction.relations) == 1           # boeing dropped
    assert extraction.relations[0].weight == 2.0


# --- rules extractor --------------------------------------------------------

def test_rules_extractor_finds_names_and_cooccurrence():
    text = ("Marie Curie worked at the University of Paris. She won the Nobel Prize. "
            "NASA and SpaceX launched the `crewDragon` capsule, called \"Endeavour\".")
    extraction = RulesExtractor().extract(text)
    keys = {e.key for e in extraction.entities}
    assert {"marie curie", "university of paris", "nobel prize", "nasa", "spacex",
            "crewdragon", "endeavour"} <= keys
    assert "she" not in keys and "the" not in keys
    related = {(r.source, r.target) for r in extraction.relations}
    assert ("marie curie", "university of paris") in related
    assert ("nasa", "spacex") in related
    # Not across sentences.
    assert ("marie curie", "nasa") not in related and ("nasa", "marie curie") not in related
    assert all(r.relation is None for r in extraction.relations)


def test_rules_extractor_skips_a_lone_capitalized_first_word():
    keys = {e.key for e in RulesExtractor().extract("However the report was late.").entities}
    assert keys == set()
    keys = {e.key for e in RulesExtractor().extract("IBM shipped late.").entities}
    assert keys == {"ibm"}


def test_rules_extractor_keeps_titled_names_whole():
    text = "The firm Novagen hired Dr. Lina Rahman in Cairo. Mr. Omar Haddad met Prof. Sara Ali."
    extraction = RulesExtractor().extract(text)
    keys = {e.key for e in extraction.entities}
    assert {"lina rahman", "omar haddad", "sara ali", "novagen", "cairo"} <= keys
    assert not keys & {"dr", "mr", "prof"}
    related = {frozenset((r.source, r.target)) for r in extraction.relations}
    assert frozenset(("novagen", "lina rahman")) in related
    # A title left alone on its line is not a name.
    assert RulesExtractor().extract("Signed by Dr\n\nLina Rahman").entities[0].key == "lina rahman"


def test_rules_extractor_limit():
    text = " ".join(f"Company{i} Alpha met Person{i} Beta." for i in range(30))
    assert len(RulesExtractor(max_entities=5).extract(text).entities) == 5


# --- llm extractor ----------------------------------------------------------

REPLY = {
    "entities": [
        {"name": "Marie Curie", "type": "Person", "description": "A physicist."},
        {"name": "University of Paris", "type": "university", "description": "Where she worked."},
        {"name": "the", "type": "other", "description": ""},
        {"type": "person"},
    ],
    "relations": [
        {"source": "Marie Curie", "target": "University of Paris", "relation": "worked at",
         "description": "She taught there."},
        {"source": "marie curie", "target": "Pierre Curie", "relation": "married",
         "description": "Her husband."},
        {"source": "Marie Curie", "target": "the", "relation": "x", "description": ""},
        "junk",
    ],
}


def test_extraction_from_reply_cleans_the_reply():
    extraction = extraction_from_reply(REPLY, ["person", "organization"], 20)
    by_key = {e.key: e for e in extraction.entities}
    assert set(by_key) == {"marie curie", "university of paris", "pierre curie"}
    assert by_key["marie curie"].entity_type == "person"
    assert by_key["university of paris"].entity_type == "other"     # unknown type
    assert by_key["pierre curie"].entity_type == "other"             # added by a relation
    labels = {(r.source, r.target, r.relation) for r in extraction.relations}
    assert labels == {("marie curie", "university of paris", "worked at"),
                      ("marie curie", "pierre curie", "married")}


def test_llm_extractor_with_a_fake_llm():
    llm = make_fake_llm([json.dumps(REPLY), RuntimeError("boom")])
    extractor = LLMExtractor(llm, ["person", "organization"], max_entities=10, concurrency=1)
    results = extractor.extract_many([
        ChunkText(1, "Marie Curie worked at the University of Paris.", "curie.txt", "Bio"),
        ChunkText(2, "Another passage.", "b.txt"),
    ])
    assert [r[0].chunk_id for r in results] == [1, 2]
    first, second = results
    assert first[1] is not None and first[2] is None
    assert first[1].input_tokens == 10 and first[1].output_tokens == 5
    assert {e.key for e in first[1].entities} >= {"marie curie"}
    assert second[1] is None and isinstance(second[2], RuntimeError)
    request = llm.requests[0]
    assert "curie.txt" in str(request) and "Context: Bio" in str(request)
    assert extractor.extract_many([]) == []


# --- gliner extractor -------------------------------------------------------

class FakeGliner:
    """Finds the names it is given, like GLiNER's ``inference``."""

    def __init__(self, names, fail=False):
        self.names, self.fail, self.calls = names, fail, []

    def inference(self, texts, labels, threshold=0.5, batch_size=8):
        self.calls.append((list(texts), list(labels)))
        if self.fail:
            raise RuntimeError("out of memory")
        found = []
        for text in texts:
            entities = []
            for name, label in self.names.items():
                start = text.find(name)
                if start >= 0 and label in labels:
                    entities.append({"start": start, "end": start + len(name), "text": name,
                                     "label": label, "score": 0.9})
            found.append(entities)
        return found


def test_windows_group_whole_sentences(monkeypatch):
    monkeypatch.setattr(gliner_extractor, "WINDOW_WORDS", 5)
    found = windows(3, "One two three. Four five. Six seven eight nine ten eleven twelve.")
    assert [w.text for w in found] == ["One two three. Four five.", "Six seven eight nine ten",
                                       "eleven twelve."]
    first = found[0]
    assert first.chunk == 3 and [first.text[a:b] for a, b in first.spans] == \
        ["One two three.", "Four five."]
    assert windows(0, "") == []


def test_gliner_extractor_types_and_relates_within_a_sentence():
    model = FakeGliner({"Marie Curie": "person", "Sorbonne": "organization",
                        "Warsaw": "location", "Hague v. Smith": "legal case"})
    extractor = GlinerExtractor(["person", "organization", "location", "legal_case"],
                                model_loader=lambda: model)
    (first, error), (second, _), (empty, _) = extractor.extract_many([
        "Marie Curie taught at the Sorbonne. She was born in Warsaw.",
        "Hague v. Smith was decided.", ""])
    assert error is None
    assert model.calls[0][1] == ["person", "organization", "location", "legal case"]
    types = {e.key: e.entity_type for e in first.entities}
    assert types == {"marie curie": "person", "sorbonne": "organization", "warsaw": "location"}
    related = {(r.source, r.target) for r in first.relations}
    assert related == {("marie curie", "sorbonne")}          # not across sentences
    assert [e.entity_type for e in second.entities] == ["legal_case"]
    assert empty.entities == [] and len(model.calls) == 1    # one call for the batch


def test_gliner_extractor_errors(monkeypatch):
    broken = GlinerExtractor(["person"], model_name="some/model",
                             model_loader=lambda: FakeGliner({}, fail=True))
    results = broken.extract_many(["Marie Curie.", "Pierre Curie."])
    assert [r[0] for r in results] == [None, None]
    assert all(isinstance(r[1], GlinerModelError) for r in results)
    assert "some/model" in str(results[0][1])
    with pytest.raises(GlinerModelError):
        broken.extract("Marie Curie.")
    monkeypatch.setattr(gliner_extractor, "gliner_installed", lambda: False)
    with pytest.raises(GlinerNotInstalledError):
        GlinerExtractor(["person"])


# --- PPR --------------------------------------------------------------------

def test_ppr_ranks_by_closeness_to_the_seed():
    # A chain 0 - 1 - 2 - 3 and an island 4.
    scores = personalized_pagerank(5, [0, 1, 2], [1, 2, 3], [1.0, 1.0, 1.0],
                                   [1, 0, 0, 0, 0], damping=0.5)
    assert scores.sum() == pytest.approx(1.0)
    assert scores[0] > scores[1] > scores[2] > scores[3] > 0
    assert scores[4] == 0


def test_ppr_weights_and_edge_cases():
    # 0 links to 1 strongly and 2 weakly.
    scores = personalized_pagerank(3, [0, 0], [1, 2], [5.0, 1.0], [1, 0, 0])
    assert scores[1] > scores[2]
    assert not personalized_pagerank(3, [0], [1], [1.0], [0, 0, 0]).any()
    assert personalized_pagerank(0, [], [], [], []).shape == (0,)
    # No edges: all the score stays on the seed.
    assert np.allclose(personalized_pagerank(2, [], [], [], [1, 0]), [1, 0])


# --- settings ---------------------------------------------------------------

def test_graph_settings():
    assert GraphSettings.from_dict(None).enabled is False
    assert GraphSettings.from_dict(None).auto_build is False
    settings = GraphSettings.from_dict({"extractor": "gliner", "auto_build": True})
    assert settings.to_dict()["auto_build"] is True and settings.extractor == "gliner"
    settings = GraphSettings.from_dict({"enabled": True, "extractor": "rules",
                                        "entity_types": ["Legal Case", "person"]})
    assert settings.to_dict()["entity_types"] == ["legal_case", "person"]
    for bad in ({"extractor": "magic"}, {"unknown": 1}, {"enabled": "yes"},
                {"entity_types": []}, {"entity_types": "person"},
                {"entity_types": ["1bad"]}, {"max_entities_per_chunk": 0},
                {"max_entities_per_chunk": True}, {"auto_build": 1}, [1]):
        with pytest.raises(ValueError):
            GraphSettings.from_dict(bad)


def test_graph_retrieval_options():
    assert GraphRetrievalOptions().hops == 2
    # The API default and the options default stay the same.
    assert GraphRetrievalOptions().seed_chunks == GraphRetrievalModel().seed_chunks == 1
    for bad in ({"weight": 0}, {"seed_chunks": 51}, {"damping": 1.0}, {"hops": 4},
                {"seed_chunks": 0, "entity_seeds": False}):
        with pytest.raises(ValueError):
            GraphRetrievalOptions(**bad)


def test_request_schemas():
    assert GraphSettingsRequest(enabled=True).to_options() == {"enabled": True}
    with pytest.raises(ValidationError):
        GraphSettingsRequest(extractor="magic")
    assert GraphSettingsRequest(extractor="gliner", auto_build=True).to_options() == \
        {"extractor": "gliner", "auto_build": True}
    # A bad entity type is a validation error (422), like the other fields.
    for bad in (["1bad"], [], [f"t{i}" for i in range(31)], [""]):
        with pytest.raises(ValidationError):
            GraphSettingsRequest(entity_types=bad)
    assert GraphSettingsRequest(entity_types=["Legal Case"]).to_options() == \
        {"entity_types": ["Legal Case"]}
    with pytest.raises(ValidationError):
        GraphRetrievalModel(seed_chunks=0, entity_seeds=False)
    with pytest.raises(ValidationError):
        GraphRetrievalModel(hops=5)
    with pytest.raises(ValidationError):
        GraphRetrievalModel(other=1)
    options = RetrieveRequest(query="q", graph={"weight": 2}).to_options()
    assert options.graph == GraphRetrievalOptions(weight=2.0)
    assert RetrieveRequest(query="q").to_options().graph is None
