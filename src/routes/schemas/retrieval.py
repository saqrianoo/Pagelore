from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import (BaseModel, ConfigDict, Field, StringConstraints, field_validator,
                      model_validator)

from controllers.RetrievalController import (DEFAULT_RRF_K, MAX_CANDIDATES,
                                             MAX_RERANK_CANDIDATES, RetrievalFilters,
                                             RetrievalOptions)
from models.DocumentModel import created_range
from models.metadata_filter import validate_metadata_filter
from stores.llm.query_transform import (DEFAULT_HYPOTHETICAL_DOCUMENTS,
                                        DEFAULT_MAX_SUB_QUESTIONS, DEFAULT_VARIANTS,
                                        KEYWORD_ONLY_KINDS, MAX_HISTORY_MESSAGES,
                                        MAX_HYPOTHETICAL_DOCUMENTS, MAX_SUB_QUESTIONS,
                                        MAX_VARIANTS, VECTOR_ONLY_KINDS, QueryTransformOptions)
from stores.graph.settings import GraphRetrievalOptions
from .access import RequestIdentity
from .data import ReplacingDocument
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
    metadata: Optional[Dict[str, Any]] = Field(
        None, description="Documents whose metadata matches, e.g. {\"team\": \"legal\", "
                          "\"year\": {\"$gte\": 2024}, \"tags\": {\"$in\": [\"hr\"]}}. "
                          "Operators: $eq $ne $in $nin $gt $gte $lt $lte $exists, and $and "
                          "$or $not.")
    sources: Optional[List[Literal["upload", "text", "url", "s3"]]] = Field(
        None, min_length=1, description="Documents from these sources.")
    external_ids: Optional[List[Annotated[str, StringConstraints(min_length=1,
                                                                 max_length=2048)]]] = Field(
        None, min_length=1, max_length=1000, description="Documents with these external_ids "
                                                         "(e.g. URLs).")
    folder: Optional[str] = Field(
        None, max_length=2048, description="Documents below this folder, at any depth: a path "
                                           "their external_id starts with, e.g. "
                                           "s3://bucket/contracts.")

    @field_validator("metadata")
    @classmethod
    def _check_metadata(cls, value):
        return None if value is None else validate_metadata_filter(value)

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
        if self.page_from is not None and self.page_to is not None and \
                self.page_from > self.page_to:
            raise ValueError("page_from must not be greater than page_to.")
        self.created_after, self.created_before = created_range(self.created_after,
                                                                self.created_before)
        return self

    def to_filters(self) -> RetrievalFilters:
        return RetrievalFilters(**self.model_dump())


QueryTransformKind = Literal["rewrite", "multi_query", "hyde", "decompose", "step_back",
                             "expand"]


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                              max_length=20_000)]


class QueryTransformModel(BaseModel):
    """Search LLM-written queries along with (or instead of) the query: one
    LLM call writes them all, each is searched, and the result lists are
    fused with reciprocal rank fusion. Needs LLM_PROVIDER."""

    model_config = ConfigDict(extra="forbid")

    kinds: List[QueryTransformKind] = Field(
        min_length=1, max_length=6,
        description="rewrite: one standalone, search-ready query (resolves references to "
                    "the conversation `history`); it replaces the query unless "
                    "include_original. multi_query: `variants` other phrasings. hyde: "
                    "`hypothetical_documents` passages that could answer the query, searched "
                    "in the vector index only (vector / hybrid mode). decompose: up to "
                    "`max_sub_questions` simple sub-questions of a multi-part question. "
                    "step_back: a more general background question. expand: the key terms "
                    "with synonyms and related terms, searched in the keyword index only "
                    "(keyword / hybrid mode).")
    history: List[HistoryMessage] = Field(
        default_factory=list, max_length=MAX_HISTORY_MESSAGES,
        description="The conversation the query follows, oldest message first, so a "
                    "follow-up like \"and its price?\" can be searched (with rewrite).")
    variants: int = Field(DEFAULT_VARIANTS, ge=1, le=MAX_VARIANTS,
                          description="multi_query: how many other phrasings.")
    hypothetical_documents: int = Field(
        DEFAULT_HYPOTHETICAL_DOCUMENTS, ge=1, le=MAX_HYPOTHETICAL_DOCUMENTS,
        description="hyde: how many hypothetical passages.")
    max_sub_questions: int = Field(DEFAULT_MAX_SUB_QUESTIONS, ge=1, le=MAX_SUB_QUESTIONS,
                                   description="decompose: the most sub-questions.")
    include_original: Optional[bool] = Field(
        None, description="Also search the query as given. Default: yes, unless rewrite is "
                          "used (the rewrite replaces it).")
    fallback: bool = Field(
        False, description="If the LLM fails, search the query as given and add a warning, "
                           "instead of failing the request (502).")

    @field_validator("kinds")
    @classmethod
    def _unique_kinds(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("kinds must not repeat.")
        return value

    def to_options(self) -> QueryTransformOptions:
        return QueryTransformOptions(
            kinds=list(self.kinds), history=[m.model_dump() for m in self.history],
            variants=self.variants, hypothetical_documents=self.hypothetical_documents,
            max_sub_questions=self.max_sub_questions, include_original=self.include_original,
            fallback=self.fallback)


class GraphRetrievalModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weight: float = Field(
        1.0, gt=0.0, le=10.0,
        description="Weight of the graph's ranking in the reciprocal rank fusion with the "
                    "search's (which weighs 1).")
    seed_chunks: int = Field(
        1, ge=0, le=50, description="The search's best results that seed the graph walk "
                                    "(their entities lead to related chunks).")
    entity_seeds: bool = Field(
        True, description="Entities named in the query seed the walk too.")
    hops: int = Field(
        2, ge=1, le=3, description="How far the walk reaches: entity -> its chunks -> their "
                                   "entities is one hop.")
    damping: float = Field(
        0.5, ge=0.05, le=0.95,
        description="Personalized PageRank: the chance of following an edge rather than "
                    "jumping back to a seed (higher reaches further).")

    @model_validator(mode="after")
    def _check(self):
        if self.seed_chunks == 0 and not self.entity_seeds:
            raise ValueError("The graph needs seeds: seed_chunks above 0 or entity_seeds.")
        return self

    def to_options(self) -> GraphRetrievalOptions:
        return GraphRetrievalOptions(weight=self.weight, seed_chunks=self.seed_chunks,
                                     damping=self.damping, hops=self.hops,
                                     entity_seeds=self.entity_seeds)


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
    rerank: Optional[bool] = Field(
        None, description="Rescore the best candidates with the configured reranker "
                          "(cross-encoder) and order the results by its score. Needs a text "
                          "query. Default: the server's RERANK_BY_DEFAULT.")
    rerank_candidates: Optional[int] = Field(
        None, ge=1, le=MAX_RERANK_CANDIDATES,
        description="How many of the best candidates the reranker scores (default: 4 x "
                    "top_k, at least 20, at most 100); the rest are dropped.")
    rerank_threshold: Optional[float] = Field(
        None, description="Drop reranked results scoring below this, on the reranker's "
                          "scale (0-1 for most rerank APIs).")
    rerank_neighbors: int = Field(
        0, ge=0, le=10, description="The reranker reads each candidate with this many chunks "
                                    "before and after it (more accurate, slower). The results' "
                                    "text stays the same.")
    filters: Optional[RetrievalFiltersModel] = None
    user: Optional[RequestIdentity] = Field(
        None, description="Search as this user (and / or groups): only documents they may see "
                          "are searched. Omitted: every document (or, with a key bound to a "
                          "user, that user's).")
    neighbors: int = Field(
        0, ge=0, le=10, description="Add each result's surrounding text: this many chunks "
                                    "before and after it, merged into `context`.")
    diversity: float = Field(
        0.0, ge=0.0, le=1.0, description="0 ranks by score only; higher values trade relevance "
                                         "for variety (maximal marginal relevance).")
    max_per_document: Optional[int] = Field(
        None, ge=1, description="At most this many results from one document.")
    dedupe: bool = Field(True, description="Drop results whose text repeats a better one.")
    return_parents: bool = Field(
        True, description="Small-to-big: return the parent chunk of each matching chunk "
                          "(documents chunked with parent_chunk_size); chunks of one parent "
                          "become one result. false returns the matching chunks themselves.")
    candidates: Optional[int] = Field(
        None, ge=1, le=MAX_CANDIDATES,
        description="Records fetched from each list (vector DB / keyword index) before "
                    "filtering, de-duplicating and diversifying (default: chosen from top_k "
                    "and the options).")
    query_transform: Optional[QueryTransformModel] = Field(
        None, description="Rewrite the query with the configured LLM before searching "
                          "(rewrite, multi_query, hyde, decompose, step_back, expand).")
    graph: Optional[GraphRetrievalModel] = Field(
        None, description="Fuse a knowledge graph ranking into the results ({} for the "
                          "defaults): a Personalized PageRank over the project graph, seeded "
                          "with the entities named in the query and the best search results, "
                          "finds chunks tied to them (POST .../graph/build first).")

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
        if self.rerank_candidates is not None and self.rerank_candidates < self.top_k:
            raise ValueError("rerank_candidates must be at least top_k.")
        if self.rerank and self.query is None:
            raise ValueError("Reranking needs a text query, not only a vector.")
        if self.rerank is False and (self.rerank_candidates is not None or
                                     self.rerank_threshold is not None or
                                     self.rerank_neighbors):
            raise ValueError("rerank_candidates, rerank_threshold and rerank_neighbors need "
                             "reranking.")
        if self.query_transform is not None:
            kinds = self.query_transform.kinds
            if self.query is None:
                raise ValueError("Query transformations need a text query.")
            if self.mode == "keyword" and any(kind in VECTOR_ONLY_KINDS for kind in kinds):
                raise ValueError("The hyde query transform searches the vector index; use the "
                                 "vector or hybrid mode.")
            if self.mode == "vector" and any(kind in KEYWORD_ONLY_KINDS for kind in kinds):
                raise ValueError("The expand query transform searches the keyword index; use "
                                 "the keyword or hybrid mode.")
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
            return_parents=self.return_parents,
            candidates=self.candidates,
            rerank=self.rerank,
            rerank_candidates=self.rerank_candidates,
            rerank_threshold=self.rerank_threshold,
            rerank_neighbors=self.rerank_neighbors,
            filters=self.filters.to_filters() if self.filters else RetrievalFilters(),
            query_transform=self.query_transform.to_options()
            if self.query_transform is not None else None,
            graph=self.graph.to_options() if self.graph is not None else None,
        )


class MultiRetrieveRequest(RetrieveRequest):
    project_ids: List[int] = Field(
        min_length=1, max_length=20,
        description="Search these projects together; their scores are compared directly, "
                    "which is sound because every collection uses the configured model.")


# ------------------------- responses -------------------------

class ParentMatch(BaseModel):
    chunk_id: int
    chunk_index: int
    score: float = Field(description="The chunk's retrieval score (before reranking).")
    text: str
    metadata: Dict[str, Any]


class QueryRank(BaseModel):
    query: int = Field(description="The query's index in query_transform.queries.")
    rank: int
    score: float = Field(description="The score in that query's list (the mode's score).")


class GraphResultInfo(BaseModel):
    score: Optional[float] = Field(None, description="The Personalized PageRank score "
                                                     "(absent if the graph did not rank it).")
    rank: Optional[int] = Field(None, description="The rank in the graph's list.")
    base_score: Optional[float] = Field(
        None, description="The score in the search's list (absent if only the graph found it).")
    base_rank: Optional[int] = None
    entities: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="The entities that tie the chunk to the query (entity_id, name, type), "
                    "most relevant first.")


class RetrievalResult(BaseModel):
    rank: int
    score: float = Field(description="The reranker's score when reranked, else the retrieval "
                                     "score of the mode.")
    chunk_id: int = Field(description="The matching chunk (with a parent: the best one).")
    project_id: int
    document_id: int
    file_name: str
    chunk_index: int
    text: str = Field(description="The chunk's text, or its parent's (small-to-big).")
    metadata: Dict[str, Any] = Field(
        description="Where the text is: page_start/page_end/page_unit, titles, headings, "
                    "start_time/end_time, row_start/row_end, char_start/char_end, ... "
                    "(a parent's also chunk_start/chunk_end).")
    citation: str = Field(description="e.g. \"report.pdf, pages 3-4, Methods > Data\".")
    parent_id: Optional[int] = Field(
        None, description="Small-to-big: the parent chunk returned as `text`.")
    parent_index: Optional[int] = None
    matches: Optional[List[ParentMatch]] = Field(
        None, description="Small-to-big: the parent's chunks that matched, best first.")
    context: Optional[str] = Field(
        None, description="With `neighbors`: the chunk with its surrounding chunks.")
    context_chunks: Optional[List[int]] = Field(
        None, description="With `neighbors`: [first, last] chunk_index of `context`.")
    vector_score: Optional[float] = Field(
        None,
        description="Hybrid: the score in the vector list (absent if it was not in that list).")
    vector_rank: Optional[int] = Field(None, description="Hybrid: the rank in the vector list.")
    keyword_score: Optional[float] = Field(
        None, description="Hybrid: the BM25 score (absent if no query word matched).")
    keyword_rank: Optional[int] = Field(None, description="Hybrid: the rank in the keyword list.")
    retrieval_score: Optional[float] = Field(
        None, description="Reranked: the score before reranking (vector, BM25 or fused).")
    retrieval_rank: Optional[int] = Field(
        None, description="Reranked: the rank before reranking.")
    query_ranks: Optional[List[QueryRank]] = Field(
        None, description="Several queries (query_transform): the rank and score in each "
                          "query's list that returned this chunk; `score` is then their "
                          "reciprocal rank fusion.")
    graph: Optional[GraphResultInfo] = Field(
        None, description="With graph: how the graph and the search ranked it; `score` is "
                          "then their reciprocal rank fusion (before reranking).")


class RetrievedDocument(BaseModel):
    document_id: int
    project_id: int
    file_name: str
    file_extension: Optional[str] = None
    mime_type: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Your metadata.")
    document_metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Metadata extracted from the file (title, author, "
                                          "...), and the typed fields of an email, chat or "
                                          "ticket.")
    source: Optional[str] = None
    source_uri: Optional[str] = None
    external_id: Optional[str] = None
    version: Optional[int] = None
    content_date: Optional[datetime] = Field(
        None, description="When the content last changed, as far as known: your `last_date` or "
                          "`date` metadata, the last message of an email or chat, a ticket's "
                          "last update, the date in the file, or the web server's or S3's.")
    replaced_by: List[ReplacingDocument] = Field(
        default_factory=list, description="The current documents that replace it (by their "
                                          "`replaces` metadata).")
    created_at: Optional[datetime] = Field(None, description="When it was added to Pagelore.")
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
    parent_merged: Optional[int] = Field(
        None, description="Small-to-big: matching chunks folded into a better chunk's parent.")
    reranked: Optional[int] = Field(None, description="Candidates the reranker scored.")
    rerank_ms: Optional[float] = None
    below_rerank_threshold: Optional[int] = None
    searches: Optional[int] = Field(
        None, description="Several queries (query_transform): how many were searched. The "
                          "counts above add up all of them.")
    timings_ms: Dict[str, float] = Field(
        default_factory=dict,
        description="Milliseconds spent in each stage that ran: prepare, access, transform, "
                    "embed, vector_search, keyword_search, fetch_chunks, rank, graph, parents, "
                    "rerank, select, assemble.")
    took_ms: float


class RerankerInfo(BaseModel):
    provider: str
    model: str


class TransformedQueryInfo(BaseModel):
    index: int
    kind: str = Field(description="original, rewrite, multi_query, hyde, decompose, "
                                  "step_back or expand.")
    text: str
    indexes: List[str] = Field(description="Where it was searched: vector and / or keyword.")


class QueryTransformInfo(BaseModel):
    kinds: List[str]
    primary_query: str = Field(description="The query the results are reranked against: the "
                                           "rewrite, if any, else the query.")
    queries: List[TransformedQueryInfo] = Field(description="What was searched.")
    provider: Optional[str] = None
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    attempts: int = Field(0, description="LLM calls made (a reply that is not valid JSON is "
                                         "asked again once).")
    took_ms: float
    error: Optional[str] = Field(None, description="With fallback: why the LLM failed (only "
                                                   "the query as given was searched).")


class GraphInfo(BaseModel):
    seed_entities: List[Dict[str, Any]] = Field(
        description="Entities named in the query that seeded the walk.")
    seed_chunks: List[int] = Field(description="Search results that seeded the walk.")
    entities: int = Field(description="Entities in the walked subgraph.")
    chunks: int = Field(description="Chunks in the walked subgraph.")
    edges: int
    relations: int
    ranked: int = Field(description="Chunks the graph ranked (fused with the search's).")
    graph_only: int = Field(description="Of the fused candidates, those only the graph found.")
    took_ms: float


class RetrieveResponse(BaseModel):
    query: Optional[str] = None
    mode: str
    project_ids: List[int]
    reranker: Optional[RerankerInfo] = Field(None, description="Present when the results "
                                                               "were reranked.")
    query_transform: Optional[QueryTransformInfo] = Field(
        None, description="Present when the query was transformed.")
    graph: Optional[GraphInfo] = Field(
        None, description="Present when the graph ranking was fused in.")
    results: List[RetrievalResult]
    documents: List[RetrievedDocument]
    stats: RetrievalStats
    warnings: List[str] = Field(default_factory=list)
