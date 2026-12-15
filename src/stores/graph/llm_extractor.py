"""The ``llm`` extractor: the configured LLM reads each chunk and lists its
entities (name, type, what the chunk says about it) and the relations the
chunk states between them, as JSON (the GraphRAG / LightRAG / HippoRAG
OpenIE step). One call per chunk, ``concurrency`` at a time."""
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

# Threads that keep the request / job / trace context.
from utils.telemetry import ContextThreadPoolExecutor as ThreadPoolExecutor
from ..llm.LLMInterface import LLMInterface
from .extraction import Extraction, ExtractionBuilder

# Long chunks are cut (an entity list rarely needs more).
MAX_CHUNK_CHARS = 12000
MAX_CONTEXT_CHARS = 1000

SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "type": {"type": "string"},
                               "description": {"type": "string"}},
                "required": ["name", "type", "description"],
            },
        },
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"source": {"type": "string"}, "target": {"type": "string"},
                               "relation": {"type": "string"},
                               "description": {"type": "string"}},
                "required": ["source", "target", "relation", "description"],
            },
        },
    },
    "required": ["entities", "relations"],
}

SYSTEM_PROMPT = """You build a knowledge graph from documents, one passage at \
a time. From the passage, list:
- entities: the specific, named things it is about, each with a type from \
this list: {types}, or "other" when none fits; and a one-sentence description \
of what the passage says about it.
- relations: how two of these entities are related, as the passage states \
it: source and target (entity names exactly as you listed them), a short \
relation label (2 to 4 words, e.g. "acquired", "located in", "works for") \
and a one-sentence description.

Rules:
- Name each entity as the passage does, in full ("Bank of Egypt", not "the \
bank"); resolve pronouns to the entity they refer to.
- Skip generic words (the company, a report, people), numbers and dates on \
their own, and anything not in the passage.
- At most {max_entities} entities, the most important first.
- Write names, labels and descriptions in the language of the passage.
- If the passage has no entities (a table of contents, boilerplate), reply \
with empty lists."""

USER_PROMPT = """Document: {file_name}{context}
<passage>
{text}
</passage>"""


@dataclass
class ChunkText:
    """What the extractor reads of a chunk."""

    chunk_id: int
    text: str
    file_name: str = ""
    context: Optional[str] = None


def extraction_from_reply(data: dict, entity_types: Sequence[str],
                          max_entities: int) -> Extraction:
    """The reply's entities and relations, cleaned: unknown types become
    ``other``; a relation naming an entity not listed adds it."""
    allowed = set(entity_types)
    builder = ExtractionBuilder(max_entities)
    keys: Dict[str, str] = {}
    for item in data.get("entities") or []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        kind = str(item.get("type") or "").strip().lower().replace(" ", "_")
        key = builder.entity(item["name"], kind if kind in allowed else "other",
                             item.get("description") if isinstance(item.get("description"),
                                                                    str) else None)
        if key is not None:
            keys[item["name"].strip().casefold()] = key
    for item in data.get("relations") or []:
        if not isinstance(item, dict):
            continue
        source, target = item.get("source"), item.get("target")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        ends = []
        for name in (source, target):
            key = keys.get(name.strip().casefold()) or builder.entity(name, "other")
            ends.append(key)
        if None in ends:
            continue
        relation = item.get("relation") if isinstance(item.get("relation"), str) else None
        description = item.get("description") \
            if isinstance(item.get("description"), str) else None
        builder.relation(ends[0], ends[1], relation or "related to", description)
    return builder.build()


class LLMExtractor:
    name = "llm"

    def __init__(self, llm: LLMInterface, entity_types: Sequence[str], max_entities: int = 20,
                 concurrency: int = 4):
        self.llm = llm
        self.entity_types = list(entity_types)
        self.max_entities = max_entities
        self.concurrency = max(1, int(concurrency or 1))
        self.system = SYSTEM_PROMPT.format(
            types=", ".join(f'"{t}"' for t in self.entity_types), max_entities=max_entities)
        self.logger = logging.getLogger("pagelore.graph")

    def extract_one(self, chunk: ChunkText) -> Extraction:
        text = chunk.text[:MAX_CHUNK_CHARS]
        context = f"\nContext: {chunk.context[:MAX_CONTEXT_CHARS]}" if chunk.context else ""
        prompt = USER_PROMPT.format(file_name=chunk.file_name.replace("\n", " "),
                                    context=context, text=text)
        response = self.llm.generate_json(prompt, SCHEMA, system=self.system, cache_system=True)
        data = response.data if isinstance(response.data, dict) else {}
        extraction = extraction_from_reply(data, self.entity_types, self.max_entities)
        extraction.input_tokens = response.input_tokens or 0
        extraction.output_tokens = response.output_tokens or 0
        return extraction

    def extract_many(self, chunks: Sequence[ChunkText]
                     ) -> List[Tuple[ChunkText, Optional[Extraction], Optional[Exception]]]:
        """Each chunk with its extraction, or the error that stopped it (the
        others go on: one bad reply does not lose a batch)."""
        if not chunks:
            return []

        def run(chunk: ChunkText):
            try:
                return chunk, self.extract_one(chunk), None
            except Exception as error:  # reported per chunk
                return chunk, None, error

        with ThreadPoolExecutor(max_workers=min(self.concurrency, len(chunks)),
                                thread_name_prefix="graph-extract") as executor:
            return list(executor.map(run, chunks))
