from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

from pydantic import (BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints,
                      ValidationError, model_validator)

from controllers.RetrievalController import RetrievalOptions
from .access import RequestIdentity
from .retrieval import RetrieveRequest

# Retrieve options an evaluation config may not set: the question gives the
# query, the request gives top_k.
NOT_CONFIG_OPTIONS = ("query", "vector", "top_k")

DEFAULT_CONFIGS = [
    {"name": "vector", "options": {"mode": "vector"}},
    {"name": "keyword", "options": {"mode": "keyword"}},
    {"name": "hybrid", "options": {"mode": "hybrid"}},
]


# ------------------------- questions -------------------------

class QuestionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(20, ge=1, le=200, description="Questions to write (one LLM call each).")
    document_ids: Optional[List[int]] = Field(
        None, min_length=1, max_length=10_000, description="Only about these documents.")
    seed: Optional[int] = Field(None, description="Sample the same chunks again.")
    min_chars: int = Field(200, ge=0, le=100_000,
                           description="Skip chunks shorter than this (headings, fragments).")
    instructions: Optional[str] = Field(
        None, max_length=1000, description="Extra guidance for the LLM, e.g. \"Ask as a new "
                                           "employee would, in a few words.\"")


class RelevantItem(BaseModel):
    """What answers a question: a chunk, a document, a character range of a
    document's text (``char_start`` / ``char_end`` of chunk metadata), or a
    quote the returned text must contain."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: Optional[int] = Field(None, ge=1)
    document_id: Optional[int] = Field(None, ge=1)
    char_start: Optional[int] = Field(None, ge=0)
    char_end: Optional[int] = Field(None, ge=1)
    text: Optional[Annotated[str, StringConstraints(min_length=1, max_length=5000)]] = Field(
        None, description="A quote, optionally in document_id. Words are compared: case, "
                    "spacing, punctuation and Markdown are ignored.")

    @model_validator(mode="after")
    def _check(self):
        if self.chunk_id is None and self.document_id is None and self.text is None:
            raise ValueError("A relevant item needs a chunk_id, a document_id or a text.")
        if (self.char_start is None) != (self.char_end is None):
            raise ValueError("Give char_start and char_end together.")
        if self.char_start is not None:
            if self.document_id is None:
                raise ValueError("char_start / char_end need a document_id.")
            if self.char_end <= self.char_start:
                raise ValueError("char_end must be greater than char_start.")
            if self.text is not None:
                raise ValueError("Give a character range or a text, not both.")
        return self


class EvaluationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Optional[Annotated[str, StringConstraints(max_length=200)]] = None
    query: Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
    relevant: List[RelevantItem] = Field(min_length=1, max_length=100)
    source: Optional[Dict[str, Any]] = Field(
        None, description="Ignored: lets generated questions be sent back as they are.")


class QuestionsResponse(BaseModel):
    project_id: int
    questions: List[EvaluationQuestion]
    requested: int
    skipped: int = Field(description="Sampled chunks the LLM found nothing to ask about.")
    model: str
    input_tokens: int
    output_tokens: int
    took_ms: float
    warnings: List[str] = Field(default_factory=list)


# ------------------------- evaluation -------------------------

class EvaluationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    options: Dict[str, Any] = Field(
        default_factory=dict,
        description="Options of POST /projects/{id}/retrieve except query, vector and top_k: "
                    "mode, alpha, fusion, keyword_match, rerank, filters, neighbors, "
                    "diversity, return_parents, query_transform, graph, ...")


class EvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions: List[EvaluationQuestion] = Field(
        min_length=1, max_length=500,
        description="Each with the items that answer it (POST .../evaluation/questions writes "
                    "them, or bring your own).")
    configs: Optional[List[EvaluationConfig]] = Field(
        None, min_length=1, max_length=10,
        description="Retrieval option sets to compare (default: vector, keyword and hybrid).")
    top_k: int = Field(5, ge=1, le=100, description="Results per question; metrics are @top_k.")
    min_overlap: float = Field(
        0.5, gt=0.0, le=1.0,
        description="A result covers a character range when they share this share of the "
                    "shorter one (so re-chunked text still counts).")
    details: Literal["none", "misses", "all"] = Field(
        "misses", description="Per-question results: none, the questions with no relevant "
                              "result, or all.")

    _resolved: List[Tuple[str, Dict[str, Any], RetrievalOptions]] = PrivateAttr(
        default_factory=list)
    _users: List[Optional[RequestIdentity]] = PrivateAttr(default_factory=list)

    @model_validator(mode="after")
    def _check_configs(self):
        configs = self.configs or [EvaluationConfig(**c) for c in DEFAULT_CONFIGS]
        names = [c.name for c in configs]
        if len(set(names)) != len(names):
            raise ValueError("Config names must be unique.")
        allowed = set(RetrieveRequest.model_fields) - set(NOT_CONFIG_OPTIONS)
        resolved, users = [], []
        for config in configs:
            unknown = sorted(set(config.options) - allowed)
            if unknown:
                raise ValueError(f"Config '{config.name}': unknown option(s) {unknown} "
                                 f"(query, vector and top_k are set per question / request).")
            try:
                request = RetrieveRequest(query="evaluation", top_k=self.top_k, **config.options)
            except ValidationError as error:
                first = error.errors()[0]
                where = ".".join(str(part) for part in first.get("loc", ()))
                raise ValueError(f"Config '{config.name}': "
                                 f"{where + ': ' if where else ''}{first['msg']}") from None
            if request.query_transform is not None and request.query_transform.history:
                raise ValueError(f"Config '{config.name}': query_transform.history can not be "
                                 "set in an evaluation (each question is asked on its own).")
            resolved.append((config.name, config.options, request.to_options()))
            users.append(request.user)
        self._resolved = resolved
        self._users = users
        return self

    def resolved_configs(self) -> List[Tuple[str, Dict[str, Any], RetrievalOptions]]:
        """``(name, options as given, RetrievalOptions)`` per config."""
        return self._resolved

    def config_users(self) -> List[Optional[RequestIdentity]]:
        """The ``user`` each config searches as (None: every document), in
        the order of :meth:`resolved_configs`."""
        return self._users


class EvaluationMetrics(BaseModel):
    hit_rate: float = Field(description="Questions with a relevant result in the top_k.")
    mrr: float = Field(description="Mean reciprocal rank of the first relevant result.")
    ndcg: float = Field(description="Mean nDCG@top_k (binary relevance; each relevant item "
                                    "credited once).")
    recall: float = Field(description="Mean share of each question's relevant items found.")
    precision: float = Field(description="Mean share of the top_k results that are relevant.")
    latency_ms_avg: float = Field(description="Retrieval time per question (the query is "
                                              "embedded once, outside this).")
    latency_ms_p95: float


class DetailResult(BaseModel):
    rank: int
    score: float
    chunk_id: int
    document_id: int
    file_name: str
    citation: str
    relevant: bool


class QuestionDetail(BaseModel):
    id: str
    query: str
    hit: bool
    first_relevant_rank: Optional[int] = None
    recall: float
    results: List[DetailResult]


class ConfigReport(BaseModel):
    name: str
    options: Dict[str, Any]
    metrics: EvaluationMetrics
    llm_tokens: Optional[Dict[str, int]] = Field(
        None, description="With query_transform: the LLM tokens all questions used "
                          "({\"input\": ..., \"output\": ...}).")
    warnings: List[str] = Field(default_factory=list)
    details: Optional[List[QuestionDetail]] = None


class EvaluateResponse(BaseModel):
    project_id: int
    question_count: int
    top_k: int
    min_overlap: float
    configs: List[ConfigReport]
    best: Optional[str] = Field(None, description="The config with the highest nDCG (then "
                                                  "MRR, then the fastest).")
    took_ms: float
    warnings: List[str] = Field(default_factory=list)
