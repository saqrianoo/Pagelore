"""A project's graph settings (``projects.graph``) and the graph options of
a retrieval request."""
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

# llm: the configured LLM reads each chunk (entities, their types and
# descriptions, and the relations the chunk states). gliner: a local named
# entity model (the gliner extra) finds entities of the project's types in
# any language; entities in the same sentence are related. rules: no model;
# names written with capitals, acronyms, quoted terms and code identifiers,
# related when they share a sentence (scripts without letter case, e.g.
# Arabic, only get quoted terms and identifiers).
EXTRACTORS = ("llm", "gliner", "rules")

DEFAULT_ENTITY_TYPES = ("person", "organization", "location", "product", "event", "concept")
MAX_ENTITY_TYPES = 30
ENTITY_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
DEFAULT_MAX_ENTITIES = 20
MAX_ENTITIES_LIMIT = 100


def clean_entity_type(value: Any) -> str:
    """``Legal Case`` -> ``legal_case``; ValueError when not a valid type."""
    if not isinstance(value, str):
        raise ValueError("An entity type is a string.")
    text = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    if not ENTITY_TYPE_PATTERN.match(text):
        raise ValueError(f"Bad entity type '{value[:80]}': 1 to 64 letters, digits or _, "
                         "starting with a letter.")
    return text


@dataclass(frozen=True)
class GraphSettings:
    """``enabled``: the project has a graph (``POST .../graph/build``
    extracts it). ``entity_types`` guide the llm and gliner extractors (the
    rules one finds names, untyped). ``max_entities_per_chunk`` caps what
    one chunk adds. ``auto_build``: ingestion that adds or changes
    documents queues a build of the new chunks."""

    enabled: bool = False
    extractor: str = "llm"
    entity_types: Tuple[str, ...] = DEFAULT_ENTITY_TYPES
    max_entities_per_chunk: int = DEFAULT_MAX_ENTITIES
    auto_build: bool = False

    def __post_init__(self):
        if self.extractor not in EXTRACTORS:
            raise ValueError(f"Unknown graph extractor '{self.extractor}'; use one of "
                             f"{', '.join(EXTRACTORS)}.")
        if not 1 <= self.max_entities_per_chunk <= MAX_ENTITIES_LIMIT:
            raise ValueError(f"max_entities_per_chunk must be between 1 and "
                             f"{MAX_ENTITIES_LIMIT}.")
        types = tuple(dict.fromkeys(clean_entity_type(t) for t in self.entity_types))
        if not 1 <= len(types) <= MAX_ENTITY_TYPES:
            raise ValueError(f"Give 1 to {MAX_ENTITY_TYPES} entity types.")
        object.__setattr__(self, "entity_types", types)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "GraphSettings":
        """The stored or requested settings (None: the defaults, disabled).
        ValueError for unknown fields or bad values."""
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("graph is an object: {\"enabled\": true, ...}.")
        unknown = set(data) - {"enabled", "extractor", "entity_types", "max_entities_per_chunk",
                               "auto_build"}
        if unknown:
            raise ValueError(f"Unknown graph setting(s): {', '.join(sorted(unknown))}.")
        values: Dict[str, Any] = {}
        for flag in ("enabled", "auto_build"):
            if data.get(flag) is not None:
                if not isinstance(data[flag], bool):
                    raise ValueError(f"graph.{flag} is true or false.")
                values[flag] = data[flag]
        if data.get("extractor") is not None:
            values["extractor"] = data["extractor"]
        if data.get("entity_types") is not None:
            if not isinstance(data["entity_types"], (list, tuple)):
                raise ValueError("graph.entity_types is a list.")
            values["entity_types"] = tuple(data["entity_types"])
        if data.get("max_entities_per_chunk") is not None:
            if isinstance(data["max_entities_per_chunk"], bool) or \
                    not isinstance(data["max_entities_per_chunk"], int):
                raise ValueError("graph.max_entities_per_chunk is a whole number.")
            values["max_entities_per_chunk"] = data["max_entities_per_chunk"]
        return cls(**values)

    def to_dict(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "extractor": self.extractor,
                "entity_types": list(self.entity_types),
                "max_entities_per_chunk": self.max_entities_per_chunk,
                "auto_build": self.auto_build}


@dataclass
class GraphRetrievalOptions:
    """Fuse a graph ranking into a search: entities named in the query and
    the entities of the best ``seed_chunks`` search results seed a
    Personalized PageRank over the graph; the chunks it ranks are fused
    with the search's list by reciprocal rank (``weight`` against 1)."""

    weight: float = 1.0
    seed_chunks: int = 5
    damping: float = 0.5
    # How far the walk's subgraph reaches from the seeds (entity -> chunks
    # -> their entities is one hop).
    hops: int = 2
    entity_seeds: bool = True

    def __post_init__(self):
        if not 0.0 < self.weight <= 10.0:
            raise ValueError("graph.weight must be above 0 and at most 10.")
        if not 0 <= self.seed_chunks <= 50:
            raise ValueError("graph.seed_chunks must be between 0 and 50.")
        if not 0.05 <= self.damping <= 0.95:
            raise ValueError("graph.damping must be between 0.05 and 0.95.")
        if not 1 <= self.hops <= 3:
            raise ValueError("graph.hops must be between 1 and 3.")
        if self.seed_chunks == 0 and not self.entity_seeds:
            raise ValueError("The graph needs seeds: seed_chunks above 0 or entity_seeds.")
