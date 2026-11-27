from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from controllers.RetrievalController import (DEFAULT_RRF_K, MAX_CANDIDATES, RetrievalFilters,
                                             RetrievalOptions)
from .vectordb import Text, Vector, _exactly_one

IdList = List[int]


# ------------------------- requests -------------------------

class RetrievalFiltersModel(BaseModel):
    """Conditions are ANDed; list values match any of their items."""

    model_config = ConfigDict(extra="forbid")

    document_ids: Optional[List[int]] = Field(
        None, min_length=1, max_length=10_000, description="Only these documents.")
    exclude_document_ids: Optional[List[int]] = Field(
        None, max_length=10_000, description="Never these documents.")
    file_extensions: Optional[List[str]] = Field(
        None, min_length=1, max_length=100, description="e.g. [\"pdf\", \"docx\"] (case and "
                                                        "leading dot ignored).")
    created_after: Optional[datetime] = Field(
        None, description="Documents uploaded at or after this time.")
    created_before: Optional[datetime] = Field(
        None, description="Documents uploaded before this time.")
    page_from: Optional[int] = Field(
        None, ge=1, description="Chunks whose pages (or slides / sheets) overlap this range; "
                                "chunks without page numbers are left out.")
    page_to: Optional[int] = Field(None, ge=1)

    @field_validator("file_extensions")
    @classmethod
    def _normalize_extensions(cls, value):
        if value is None:
            return value
        cleaned = sorted({v.strip().lstrip(".").lower() for v in value if v.strip().lstrip(".")})
        if not cleaned:
            raise ValueError("file_extensions must name at least one extension.")
        return cleaned

    @model_validator(mode="after")
    def _check_ranges(self):
        if self.page_from is not None and self.page_to is not None and self.page_from > self.page_to:
            raise ValueError("page_from must not be greater than page_to.")
        if self.created_after is not None and self.created_before is not None and \
                self.created_after >= self.created_before:
            raise ValueError("created_after must be earlier than created_before.")
        return self

    def to_filters(self) -> RetrievalFilters:
        return RetrievalFilters(**self.model_dump())


class RetrieveRequest(BaseModel):
    query: Optional[Text] = Field(
        None, description="The search text: embedded with the collection's embedding model "
                          "and/or matched against the keyword index, depending on `mode`.")
    vector: Optional[Vector] = Field(
        None, description="A query vector computed with the same embedding model, instead of "
                          "embedding `query` (vector mode), or alongside it (hybrid mode).")
    mode: Literal["vector", "keyword", "hybrid"] = Field(
        "vector", description="vector: semantic similarity of embeddings. keyword: Postgres "
                              "full-text search ranked with BM25 (exact words, names, codes). "
                              "hybrid: both lists fused into one ranking.")
    top_k: int = Field(5, ge=1, le=100, description="Results to return.")
    score_threshold: Optional[float] = Field(
        None, description="Drop results scoring below this. The scale depends on the mode: "
                          "vector: the backend's similarity (cosine for most: higher is closer); "
                          "keyword: BM25 (unbounded); hybrid: the fused score.")
    alpha: float = Field(
        0.5, ge=0.0, le=1.0, description="Hybrid: the vector list's weight; the keyword list "
                                         "gets 1 - alpha (1 = vectors only, 0 = keywords only).")
    fusion: Literal["rrf", "relative_score"] = Field(
        "rrf", description="Hybrid: rrf adds weight / (rrf_k + rank) from each list (ranks "
                           "only, robust); relative_score adds the weighted scores, each list "
                           "min-max scaled to 0-1.")
    rrf_k: int = Field(DEFAULT_RRF_K, ge=1, le=1000,
                       description="Hybrid with rrf: higher values flatten the rank curve.")
    keyword_match: Literal["any", "all"] = Field(
        "any", description="Keyword / hybrid: any = chunks with any query word, best BM25 "
                           "first; all = web search syntax: every word must appear, "
                           "\"quoted phrases\", -excluded words and OR.")
    filters: Optional[RetrievalFiltersModel] = None
    neighbors: int = Field(
        0, ge=0, le=10, description="Add each result's surrounding text: this many chunks "
                                    "before and after it, merged into `context`.")
    diversity: float = Field(
        0.0, ge=0.0, le=1.0, description="0 ranks by score only; higher values trade relevance "
                                         "for variety (maximal marginal relevance).")
    max_per_document: Optional[int] = Field(
        None, ge=1, description="At most this many results from one document.")
    dedupe: bool = Field(True, description="Drop results whose text repeats a better one.")
    candidates: Optional[int] = Field(
        None, ge=1, le=MAX_CANDIDATES,
        description="Records fetched from each list (vector DB / keyword index) before "
                    "filtering, de-duplicating and diversifying (default: chosen from top_k "
                    "and the options).")

    @model_validator(mode="after")
    def _check(self):
        if self.mode == "vector":
            _exactly_one(self, "query", "vector")
        elif self.query is None:
            raise ValueError(f"The {self.mode} mode needs a text query.")
        elif self.mode == "keyword" and self.vector is not None:
            raise ValueError("The keyword mode takes a text query, not a vector.")
        if self.candidates is not None and self.candidates < self.top_k:
            raise ValueError("candidates must be at least top_k.")
        return self

    def to_options(self) -> RetrievalOptions:
        return RetrievalOptions(
            top_k=self.top_k,
            mode=self.mode,
            score_threshold=self.score_threshold,
            alpha=self.alpha,
            fusion=self.fusion,
            rrf_k=self.rrf_k,
            keyword_match=self.keyword_match,
            neighbors=self.neighbors,
            diversity=self.diversity,
            max_per_document=self.max_per_document,
            dedupe=self.dedupe,
            candidates=self.candidates,
            filters=self.filters.to_filters() if self.filters else RetrievalFilters(),
        )


class MultiRetrieveRequest(RetrieveRequest):
    project_ids: List[int] = Field(
        min_length=1, max_length=20,
        description="Search these projects together; their scores are compared directly, "
                    "which is sound because every collection uses the configured model.")


# ------------------------- responses -------------------------

class RetrievalResult(BaseModel):
    rank: int
    score: float
    chunk_id: int
    project_id: int
    document_id: int
    file_name: str
    chunk_index: int
    text: str
    metadata: Dict[str, Any] = Field(
        description="Where the chunk is: page_start/page_end/page_unit, titles, headings, "
                    "start_time/end_time, row_start/row_end, char_start/char_end, ...")
    citation: str = Field(description="e.g. \"report.pdf, pages 3-4, Methods > Data\".")
    context: Optional[str] = Field(
        None, description="With `neighbors`: the chunk with its surrounding chunks.")
    context_chunks: Optional[List[int]] = Field(
        None, description="With `neighbors`: [first, last] chunk_index of `context`.")
    vector_score: Optional[float] = Field(
        None, description="Hybrid: the score in the vector list (absent if it was not in that list).")
    vector_rank: Optional[int] = Field(None, description="Hybrid: the rank in the vector list.")
    keyword_score: Optional[float] = Field(
        None, description="Hybrid: the BM25 score (absent if no query word matched).")
    keyword_rank: Optional[int] = Field(None, description="Hybrid: the rank in the keyword list.")


class RetrievedDocument(BaseModel):
    document_id: int
    project_id: int
    file_name: str
    file_extension: Optional[str] = None
    mime_type: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[datetime] = None
    hits: int = Field(description="Results from this document.")
    best_score: float


class RetrievalStats(BaseModel):
    candidates: int = Field(description="Records the vector DB and / or the keyword index "
                                        "returned.")
    vector_candidates: Optional[int] = Field(None, description="Records the vector DB returned.")
    keyword_candidates: Optional[int] = Field(
        None, description="Chunks the keyword index matched.")
    keyword_terms: Optional[List[str]] = Field(
        None, description="The normalized (stemmed, stop words removed) query words the "
                          "keyword index searched for.")
    missing_chunk: int = Field(description="Records without a chunk row (deleted meanwhile, "
                                           "or not written by Pagelore).")
    filtered: int = Field(description="Dropped by the document / page filters.")
    below_threshold: int
    duplicate: int
    took_ms: float


class RetrieveResponse(BaseModel):
    query: Optional[str] = None
    mode: str
    project_ids: List[int]
    results: List[RetrievalResult]
    documents: List[RetrievedDocument]
    stats: RetrievalStats
    warnings: List[str] = Field(default_factory=list)
