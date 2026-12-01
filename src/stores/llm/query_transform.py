"""Query transformations: before searching, the LLM turns the user's query
into the queries most likely to find what answers it. One LLM call writes
every requested kind; each query is then searched and the result lists are
fused (reciprocal rank fusion) in RetrievalController.

Kinds:

- ``rewrite``: one standalone, search-ready query (resolves "it" / "that"
  from the conversation history, fixes spelling, drops filler). It replaces
  the original query, unless ``include_original``.
- ``multi_query``: ``variants`` other phrasings, to match documents that use
  other words for the same thing.
- ``hyde``: ``hypothetical_documents`` passages that could answer the query
  (Hypothetical Document Embeddings); they are embedded as documents and
  searched in the vector index only.
- ``decompose``: up to ``max_sub_questions`` simple sub-questions of a
  question that asks several things (none when it is already simple).
- ``step_back``: a more general question about the background of the query.
- ``expand``: the query's key terms with synonyms, abbreviations and related
  terms, searched in the keyword index only (any of the terms).
"""
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .LLMInterface import LLMInterface, Message

KINDS = ("rewrite", "multi_query", "hyde", "decompose", "step_back", "expand")
# Kinds searched in one index only.
VECTOR_ONLY_KINDS = ("hyde",)
KEYWORD_ONLY_KINDS = ("expand",)

DEFAULT_VARIANTS = 3
MAX_VARIANTS = 10
DEFAULT_HYPOTHETICAL_DOCUMENTS = 1
MAX_HYPOTHETICAL_DOCUMENTS = 5
DEFAULT_MAX_SUB_QUESTIONS = 4
MAX_SUB_QUESTIONS = 10
MAX_HISTORY_MESSAGES = 20
# Longer history messages are cut (from the start: the end is what the
# query follows).
MAX_HISTORY_CHARS = 2000
MAX_QUERY_CHARS = 1000
MAX_PASSAGE_CHARS = 3000
MAX_KEYWORDS = 20

SYSTEM_PROMPT = """You prepare search queries for a retrieval system that \
searches a collection of documents{indexes}. You do not answer the user's \
question: you write the queries that will find the passages answering it.

Rules:
- Write in the language of the user's question.
- Keep every name, number, date, code and constraint of the question.
- Each query must be understandable on its own, without the conversation.
- Never invent facts in queries; only the hypothetical passages may contain \
plausible made-up details."""

INDEXES = {
    "vector": " by semantic similarity (embeddings)",
    "keyword": " by keywords (full-text search)",
    "hybrid": " by semantic similarity (embeddings) and by keywords (full-text search)",
}

TASKS = {
    "rewrite": '- "rewritten": the question rewritten as one standalone search query: '
               "replace pronouns and references (\"it\", \"that one\", \"the second\") with "
               "what they refer to in the conversation, fix spelling, and drop greetings and "
               "filler words.",
    "multi_query": '- "variants": {variants} different search queries asking for the same '
                   "information as the question, each with other words, synonyms or another "
                   "angle; not mere reorderings of the question.",
    "hyde": '- "hypothetical_documents": {hypothetical_documents} short passage(s) of 3 to 6 '
            "sentences, written as they would appear in a document that answers the "
            "question (in the style of a manual, report or article, not of a chat reply). "
            "Plausible details are fine: the passages are only used to find similar text.",
    "decompose": '- "sub_questions": if the question asks for several things or needs facts '
                 "about several entities, up to {max_sub_questions} simple sub-questions, each "
                 "asking for one of them; an empty list when the question is already simple.",
    "step_back": '- "step_back": one more general question about the concept, entity or '
                 "background the question depends on (for \"Which team did X play for in "
                 "2010?\": \"What is the career history of X?\").",
    "expand": '- "keywords": 5 to 15 search terms for a keyword index: the key terms of the '
              "question, their synonyms, abbreviations and spelled-out forms, and closely "
              "related terms; single words or short phrases.",
}

USER_PROMPT = """{history}<question>
{query}
</question>

Fill each field of the JSON reply:
{tasks}"""

HISTORY = """The question follows this conversation (oldest message first):
<conversation>
{messages}
</conversation>

"""

_FIELDS = {"rewrite": "rewritten", "multi_query": "variants", "hyde": "hypothetical_documents",
           "decompose": "sub_questions", "step_back": "step_back", "expand": "keywords"}
_STRING_FIELDS = ("rewritten", "step_back")
_NUMBERING = re.compile(r"^\s*(?:[-*•]|\(?\d{1,2}[.):])\s+")


@dataclass
class QueryTransformOptions:
    kinds: List[str]
    # The conversation the query follows: [{"role": "user" | "assistant",
    # "content": ...}], oldest first.
    history: List[Dict[str, str]] = field(default_factory=list)
    variants: int = DEFAULT_VARIANTS
    hypothetical_documents: int = DEFAULT_HYPOTHETICAL_DOCUMENTS
    max_sub_questions: int = DEFAULT_MAX_SUB_QUESTIONS
    # Also search the query as given. None: yes, unless it is rewritten.
    include_original: Optional[bool] = None
    # When the LLM fails, search the original query alone (with a warning)
    # instead of raising.
    fallback: bool = False

    def __post_init__(self):
        kinds = list(dict.fromkeys(self.kinds or ()))
        unknown = [kind for kind in kinds if kind not in KINDS]
        if unknown:
            raise ValueError(f"Unknown query transform(s) {unknown}; use any of "
                             f"{', '.join(KINDS)}.")
        if not kinds:
            raise ValueError("A query transform needs at least one kind.")
        self.kinds = [kind for kind in KINDS if kind in kinds]
        for name, low, high in (("variants", 1, MAX_VARIANTS),
                                ("hypothetical_documents", 1, MAX_HYPOTHETICAL_DOCUMENTS),
                                ("max_sub_questions", 1, MAX_SUB_QUESTIONS)):
            if not low <= getattr(self, name) <= high:
                raise ValueError(f"{name} must be between {low} and {high}.")
        if len(self.history) > MAX_HISTORY_MESSAGES:
            raise ValueError(f"history may hold at most {MAX_HISTORY_MESSAGES} messages.")
        for message in self.history:
            if message.get("role") not in ("user", "assistant") or \
                    not str(message.get("content") or "").strip():
                raise ValueError("Each history message needs a role (user or assistant) "
                                 "and some content.")

    @property
    def searches_original(self) -> bool:
        if self.include_original is not None:
            return self.include_original
        return "rewrite" not in self.kinds


@dataclass
class TransformedQuery:
    kind: str  # original, rewrite, multi_query, hyde, decompose, step_back, expand
    text: str

    @property
    def vector_only(self) -> bool:
        return self.kind in VECTOR_ONLY_KINDS

    @property
    def keyword_only(self) -> bool:
        return self.kind in KEYWORD_ONLY_KINDS


@dataclass
class TransformResult:
    # What to search, the original query (when searched) first.
    queries: List[TransformedQuery]
    # The query the results are reranked against: the rewrite, if any.
    primary: str
    provider: Optional[str] = None
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    attempts: int = 0
    took_ms: float = 0.0
    warnings: List[str] = field(default_factory=list)
    # Set when the LLM failed and ``fallback`` searched the original query.
    error: Optional[str] = None


def clean_query(text: Any, max_chars: int = MAX_QUERY_CHARS) -> str:
    """One line, without list numbering or wrapping quotes, cut at a word
    boundary within ``max_chars``."""
    if not isinstance(text, str):
        return ""
    text = _NUMBERING.sub("", " ".join(text.split()))
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        text = text[1:-1].strip()
    if len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars)
        text = text[:cut if cut > max_chars // 2 else max_chars].rstrip(" ,;:")
    return text


def _strings(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def build_schema(options: QueryTransformOptions) -> dict:
    """The JSON reply asked for: one field per kind. Counts are asked in the
    prompt and enforced afterwards (strict structured-output modes reject
    minItems / maxItems)."""
    properties = {}
    for kind in options.kinds:
        name = _FIELDS[kind]
        properties[name] = {"type": "string"} if name in _STRING_FIELDS else \
            {"type": "array", "items": {"type": "string"}}
    return {"type": "object", "properties": properties, "required": list(properties)}


def _history_text(history: Sequence[Dict[str, str]]) -> str:
    if not history:
        return ""
    lines = []
    for message in history:
        content = " ".join(str(message["content"]).split())
        if len(content) > MAX_HISTORY_CHARS:
            content = "[...] " + content[-MAX_HISTORY_CHARS:]
        lines.append(f"{message['role']}: {content}")
    return HISTORY.format(messages="\n".join(lines))


def build_prompt(query: str, options: QueryTransformOptions, mode: str) -> Dict[str, str]:
    tasks = "\n".join(TASKS[kind].format(variants=options.variants,
                                         hypothetical_documents=options.hypothetical_documents,
                                         max_sub_questions=options.max_sub_questions)
                      for kind in options.kinds)
    return {
        "system": SYSTEM_PROMPT.format(indexes=INDEXES.get(mode, "")),
        "user": USER_PROMPT.format(history=_history_text(options.history), query=query.strip(),
                                   tasks=tasks),
    }


def queries_from_reply(query: str, data: Dict[str, Any],
                       options: QueryTransformOptions) -> TransformResult:
    """The queries to search from the LLM's reply: cleaned, cut to the
    requested counts, and without repeats (a hypothetical passage is only
    compared with other passages: it is searched differently)."""
    result = TransformResult(queries=[], primary=query)
    seen = set()

    def add(kind: str, text: str):
        text = clean_query(text, MAX_PASSAGE_CHARS if kind == "hyde" else MAX_QUERY_CHARS)
        key = (kind == "hyde", kind == "expand", _key(text))
        if not key[2] or key in seen:
            return False
        seen.add(key)
        result.queries.append(TransformedQuery(kind, text))
        return True

    rewritten = clean_query(data.get("rewritten")) if "rewrite" in options.kinds else ""
    if "rewrite" in options.kinds and not rewritten:
        result.warnings.append("The LLM returned no rewritten query; the original query was "
                               "searched instead.")
    if rewritten:
        result.primary = rewritten
    if options.searches_original or ("rewrite" in options.kinds and not rewritten):
        add("original", query)
    if rewritten:
        add("rewrite", rewritten)
    if "step_back" in options.kinds:
        add("step_back", data.get("step_back"))
    limits = {"multi_query": options.variants, "decompose": options.max_sub_questions,
              "hyde": options.hypothetical_documents}
    for kind in ("multi_query", "decompose", "hyde"):
        if kind in options.kinds:
            added = 0
            for text in _strings(data.get(_FIELDS[kind])):
                if added >= limits[kind]:
                    break
                added += add(kind, text)
            if kind != "decompose" and not added:
                result.warnings.append(f"The LLM returned no usable {kind} queries.")
    if "expand" in options.kinds:
        terms: Dict[str, str] = {}
        for term in (clean_query(t, 100) for t in _strings(data.get("keywords"))):
            if term:
                terms.setdefault(term.lower(), term)
        terms = list(terms.values())[:MAX_KEYWORDS]
        if terms:
            # The query's own words first, so the expansion only adds to them.
            add("expand", " ".join([query] + terms))
        else:
            result.warnings.append("The LLM returned no usable expand keywords.")
    if not result.queries:
        result.warnings.append("The LLM returned no usable queries; the original query was "
                               "searched instead.")
        add("original", query)
    return result


class QueryTransformer:
    """Writes the queries of every requested kind in one LLM call."""

    def __init__(self, llm: LLMInterface):
        self.llm = llm

    def transform(self, query: str, options: QueryTransformOptions,
                  mode: str = "vector") -> TransformResult:
        started = time.perf_counter()
        prompt = build_prompt(query, options, mode)
        response = self.llm.generate_json([Message("user", prompt["user"])],
                                          build_schema(options), system=prompt["system"])
        data = response.data if isinstance(response.data, dict) else {}
        result = queries_from_reply(query, data, options)
        result.provider = self.llm.provider_name
        result.model = response.model or self.llm.model_name
        result.input_tokens = response.input_tokens or 0
        result.output_tokens = response.output_tokens or 0
        result.attempts = response.attempts
        result.took_ms = round((time.perf_counter() - started) * 1000, 1)
        return result

    @staticmethod
    def original_only(query: str, error: str, took_ms: float = 0.0) -> TransformResult:
        """The fallback when the LLM failed: the query as given."""
        return TransformResult(queries=[TransformedQuery("original", query)], primary=query,
                               took_ms=took_ms, error=error,
                               warnings=[f"Query transformation failed, so only the original "
                                         f"query was searched: {error}"])
