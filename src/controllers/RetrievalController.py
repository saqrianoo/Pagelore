import logging
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .GraphController import GraphController, GraphRanking
from .LLMController import LLMNotConfiguredError
from .ProcessController import IndexState, ProcessController, loaded_from_document
from .ProjectController import ProjectNotFoundError
from .RerankController import RerankerNotConfiguredError
from .VectorDBController import CollectionNotFoundError
from models import GraphModel
from models.access import Viewer
from models.db_schemes import DataChunk, ParentChunk, Project
from stores.chunking.ChunkerInterface import DocumentText
from stores.graph.settings import GraphRetrievalOptions
from stores.llm.LLMInterface import LLMError, LLMInterface
from stores.llm.query_transform import (KEYWORD_ONLY_KINDS, VECTOR_ONLY_KINDS,
                                        QueryTransformer, QueryTransformOptions,
                                        TransformedQuery, TransformResult)
from stores.rerankers.RerankerInterface import RerankerInterface
from utils import metrics, tracing
from utils.dates import content_date
from utils.logs import log_query_text
from utils.telemetry import llm_purpose, stage

# One log line per search (the summary and stage timings).
search_logger = logging.getLogger("pagelore.retrieval")
# Errors from the caller's input or setup, logged at INFO, not WARNING.
CLIENT_ERRORS = (LookupError, ValueError, LLMNotConfiguredError, RerankerNotConfiguredError,
                 CollectionNotFoundError)

# Most records asked from the vector DB per collection and query.
MAX_CANDIDATES = 500
# Up to this many allowed documents are sent to the vector DB as a filter;
# beyond it, hits are filtered afterwards (from a larger candidate pool).
MAX_PUSHED_DOCUMENT_IDS = 1000

MODES = ("vector", "keyword", "hybrid")
FUSIONS = ("rrf", "relative_score")
KEYWORD_MATCHES = ("any", "all")
# Reciprocal rank fusion constant: 60 as in the original paper.
DEFAULT_RRF_K = 60
# Most candidates sent to the reranker for one query.
MAX_RERANK_CANDIDATES = 200


class IndexNotReadyError(Exception):
    """A project's collection can not be searched with the configured vector
    DB and embedding model (missing, made by another model, ...)."""

    def __init__(self, state: IndexState):
        self.state = state
        super().__init__(
            f"Project {state.project_id} can not be searched: {state.message} "
            f"(POST /api/v1/projects/{state.project_id}/reindex)"
        )


@dataclass
class RetrievalFilters:
    """Which chunks may be returned. Document conditions are resolved in
    Postgres; the page range is checked on each chunk's location."""

    document_ids: Optional[List[int]] = None
    exclude_document_ids: Optional[List[int]] = None
    file_extensions: Optional[List[str]] = None
    created_after: Optional[datetime] = None
    created_before: Optional[datetime] = None
    page_from: Optional[int] = None
    page_to: Optional[int] = None
    # A validated metadata filter (models.metadata_filter) on the user metadata.
    metadata: Optional[dict] = None
    sources: Optional[List[str]] = None
    external_ids: Optional[List[str]] = None
    # Documents whose external_id is a path below it.
    folder: Optional[str] = None

    @property
    def filters_documents(self) -> bool:
        return any(value is not None for value in (
            self.document_ids, self.file_extensions, self.created_after,
            self.created_before, self.sources, self.external_ids)) or \
            bool(self.exclude_document_ids) or bool(self.metadata) or bool(self.folder)

    @property
    def filters_pages(self) -> bool:
        return self.page_from is not None or self.page_to is not None

    def page_matches(self, metadata: Optional[dict]) -> bool:
        """The chunk's pages overlap the range (chunks without pages never do)."""
        metadata = metadata or {}
        start, end = metadata.get("page_start"), metadata.get("page_end")
        if start is None:
            return False
        end = start if end is None else end
        if self.page_from is not None and end < self.page_from:
            return False
        if self.page_to is not None and start > self.page_to:
            return False
        return True


@dataclass
class Candidate:
    chunk: DataChunk
    score: float
    vector: Optional[List[float]] = None
    # Hybrid: the chunk's score and 1-based rank in each list (None when the
    # list did not return it).
    vector_score: Optional[float] = None
    keyword_score: Optional[float] = None
    vector_rank: Optional[int] = None
    keyword_rank: Optional[int] = None
    # Reranked: ``score`` is the reranker's; these are the score and 1-based
    # rank the candidate had before.
    retrieval_score: Optional[float] = None
    retrieval_rank: Optional[int] = None
    # Small-to-big: the chunk's parent, returned in its place, and the
    # parent's matching chunks with their scores, best (this one) first.
    parent: Optional[ParentChunk] = None
    matches: List[Tuple[DataChunk, float]] = field(default_factory=list)
    # Several queries (query transformations): ``(query index, 1-based rank,
    # score)`` in each query's list that returned the chunk.
    query_ranks: List[Tuple[int, int, float]] = field(default_factory=list)
    # Graph fused: ``score`` is the fusion's; these are the scores and
    # 1-based ranks in the graph's list and the search's (None when the
    # list did not have it), and the entities tying the chunk to the query.
    graph_score: Optional[float] = None
    graph_rank: Optional[int] = None
    base_score: Optional[float] = None
    base_rank: Optional[int] = None
    graph_entities: List[int] = field(default_factory=list)

    @property
    def text(self) -> str:
        """What the result returns: the parent's text, else the chunk's."""
        return self.parent.parent_text if self.parent is not None else self.chunk.chunk_text

    @property
    def metadata(self) -> dict:
        if self.parent is not None:
            return self.parent.parent_metadata or {}
        return self.chunk.chunk_metadata or {}


@dataclass
class RetrievalOptions:
    top_k: int = 5
    # vector: embeddings; keyword: Postgres full-text (BM25); hybrid: both, fused.
    mode: str = "vector"
    score_threshold: Optional[float] = None
    neighbors: int = 0
    diversity: float = 0.0
    max_per_document: Optional[int] = None
    dedupe: bool = True
    # Small-to-big: return each matching chunk's parent (when its document
    # has parents), one result per parent.
    return_parents: bool = True
    candidates: Optional[int] = None
    filters: RetrievalFilters = field(default_factory=RetrievalFilters)
    # Hybrid: weight of the vector list (1 - alpha for the keyword list).
    alpha: float = 0.5
    fusion: str = "rrf"
    rrf_k: int = DEFAULT_RRF_K
    # Keyword: "any" query word, or "all" (web search syntax).
    keyword_match: str = "any"
    # Rerank the best candidates with the configured reranker; None = the
    # server default (RERANK_BY_DEFAULT).
    rerank: Optional[bool] = None
    # How many of the best candidates the reranker scores (default from top_k).
    rerank_candidates: Optional[int] = None
    # Drop reranked results scoring below this (on the reranker's scale).
    rerank_threshold: Optional[float] = None
    # The reranker reads each candidate with this many chunks around it.
    rerank_neighbors: int = 0
    # Search LLM-written queries too (rewrite, multi_query, hyde, ...) and
    # fuse their result lists.
    query_transform: Optional[QueryTransformOptions] = None
    # Fuse a knowledge graph ranking (Personalized PageRank) into the list.
    graph: Optional[GraphRetrievalOptions] = None

    def __post_init__(self):
        for name, allowed in (("mode", MODES), ("fusion", FUSIONS),
                              ("keyword_match", KEYWORD_MATCHES)):
            if getattr(self, name) not in allowed:
                raise ValueError(f"Unknown {name} '{getattr(self, name)}'; use one of "
                                 f"{', '.join(allowed)}.")
        if not 0.0 <= self.alpha <= 1.0:
            raise ValueError("alpha must be between 0 and 1.")
        if self.rerank_candidates is not None and \
                not self.top_k <= self.rerank_candidates <= MAX_RERANK_CANDIDATES:
            raise ValueError(f"rerank_candidates must be between top_k and "
                             f"{MAX_RERANK_CANDIDATES}.")
        kinds = self.query_transform.kinds if self.query_transform is not None else ()
        if self.mode == "keyword" and any(kind in VECTOR_ONLY_KINDS for kind in kinds):
            raise ValueError("The hyde query transform searches the vector index; use the "
                             "vector or hybrid mode.")
        if self.mode == "vector" and any(kind in KEYWORD_ONLY_KINDS for kind in kinds):
            raise ValueError("The expand query transform searches the keyword index; use the "
                             "keyword or hybrid mode.")

    @property
    def rerank_count(self) -> int:
        """Candidates the reranker scores."""
        if self.rerank_candidates is not None:
            return self.rerank_candidates
        return min(max(self.top_k * 4, 20), max(self.top_k, 100))

    @property
    def uses_vectors(self) -> bool:
        return self.mode in ("vector", "hybrid")

    @property
    def uses_keywords(self) -> bool:
        return self.mode in ("keyword", "hybrid")


# ------------------------- pure helpers -------------------------

def format_time(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_citation(file_name: str, metadata: Optional[dict]) -> str:
    """A short human-readable source: ``report.pdf, pages 3-4, Methods``."""
    metadata = metadata or {}
    parts = [file_name]
    start, end = metadata.get("page_start"), metadata.get("page_end")
    if start is not None:
        unit = metadata.get("page_unit") or "page"
        parts.append(f"{unit} {start}" if end in (None, start) else f"{unit}s {start}-{end}")
    if metadata.get("start_time") is not None:
        span = format_time(metadata["start_time"])
        if metadata.get("end_time") is not None:
            span += f"-{format_time(metadata['end_time'])}"
        parts.append(span)
    if metadata.get("row_start") is not None:
        row_start, row_end = metadata["row_start"], metadata.get("row_end")
        parts.append(f"row {row_start}" if row_end in (None, row_start)
                     else f"rows {row_start}-{row_end}")
    if metadata.get("headings"):
        parts.append(" > ".join(str(h) for h in metadata["headings"]))
    elif metadata.get("titles"):
        parts.append("; ".join(str(t) for t in metadata["titles"]))
    return ", ".join(parts)


def dedupe_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def rerank_text(file_name: Optional[str], text: str) -> str:
    """What the reranker reads: the text under its document's title (the
    file name without its extension), which a chunk alone often lacks."""
    title = os.path.splitext(file_name or "")[0].strip()
    return f"{title}\n\n{text}" if title else text


def _is_verbatim(chunk: DataChunk) -> bool:
    """The chunk text is exactly its span of the document text (not
    re-rendered, like table and JSON chunks), so overlaps can be cut."""
    metadata = chunk.chunk_metadata or {}
    start, end = metadata.get("char_start"), metadata.get("char_end")
    return isinstance(start, int) and isinstance(end, int) and \
        end - start == len(chunk.chunk_text)


def _span(chunk: DataChunk):
    return chunk.chunk_metadata["char_start"], chunk.chunk_metadata["char_end"]


def has_gap(chunks: Sequence[DataChunk]) -> bool:
    """Consecutive verbatim chunks with text between them (the whitespace
    a splitter trimmed), which only the document text can fill exactly."""
    ordered = sorted(chunks, key=lambda c: c.chunk_index)
    return any(_is_verbatim(a) and _is_verbatim(b) and _span(b)[0] > _span(a)[1]
               for a, b in zip(ordered, ordered[1:]))


def merge_chunks(chunks: Sequence[DataChunk], document_text: Optional[str] = None) -> str:
    """Consecutive chunks of one document as one text. With their character
    spans the overlap between chunks is kept once, and with
    ``document_text`` the text between them is filled in exactly; otherwise
    chunks are joined by a blank line."""
    ordered = sorted(chunks, key=lambda c: c.chunk_index)
    if document_text is not None and ordered and all(_is_verbatim(c) for c in ordered) and \
            all(document_text[slice(*_span(c))] == c.chunk_text for c in ordered):
        return document_text[min(_span(c)[0] for c in ordered):max(_span(c)[1] for c in ordered)]

    text, previous = "", None
    for chunk in ordered:
        if previous is None:
            text, previous = chunk.chunk_text, chunk
            continue
        if _is_verbatim(previous) and _is_verbatim(chunk):
            p_start, p_end = _span(previous)
            c_start, c_end = _span(chunk)
            if c_start >= p_start and c_end <= p_end:
                continue  # inside the previous chunk
            if p_start <= c_start < p_end:
                text += chunk.chunk_text[p_end - c_start:]
            elif c_start == p_end:
                text += chunk.chunk_text
            else:
                text += "\n\n" + chunk.chunk_text
        else:
            text += "\n\n" + chunk.chunk_text
        previous = chunk
    return text


def _unit_rows(vectors) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def mmr_order(relevance: Sequence[float], similarity_to: Callable[[int], np.ndarray], k: int,
              lambda_mult: float, groups: Optional[Sequence[Any]] = None,
              max_per_group: Optional[int] = None) -> List[int]:
    """Maximal marginal relevance: indexes of ``k`` candidates, each chosen
    for its ``relevance`` and for being unlike the ones already chosen
    (``similarity_to(i)``: the similarity of candidate ``i`` to every
    candidate). ``lambda_mult`` 1 is pure relevance, 0 pure diversity. At
    most ``max_per_group`` indexes share a ``groups`` value."""
    relevance = np.asarray(relevance, dtype=np.float32)
    if not len(relevance) or k <= 0:
        return []
    closest_chosen = np.full(len(relevance), -np.inf, dtype=np.float32)
    available = np.ones(len(relevance), dtype=bool)
    per_group: Dict[Any, int] = defaultdict(int)
    chosen: List[int] = []
    while len(chosen) < k and available.any():
        redundancy = np.where(np.isinf(closest_chosen), 0.0, closest_chosen)
        scores = lambda_mult * relevance - (1.0 - lambda_mult) * redundancy
        scores[~available] = -np.inf
        best = int(np.argmax(scores))
        available[best] = False
        if groups is not None and max_per_group is not None:
            if per_group[groups[best]] >= max_per_group:
                continue
            per_group[groups[best]] += 1
        chosen.append(best)
        closest_chosen = np.maximum(closest_chosen, similarity_to(best))
    return chosen


def cosine_similarity_to(vectors: Sequence[Sequence[float]]) -> Callable[[int], np.ndarray]:
    """``f(i)``: the cosine similarity of vector ``i`` to every vector."""
    rows = _unit_rows(vectors)
    return lambda i: rows @ rows[i]


def word_set(text: str) -> frozenset:
    return frozenset(re.findall(r"\w+", text.lower()))


def jaccard_similarity_to(texts: Sequence[str]) -> Callable[[int], np.ndarray]:
    """``f(i)``: the word overlap (Jaccard) of text ``i`` with every text."""
    words = [word_set(text) for text in texts]

    def similarity_to(i: int) -> np.ndarray:
        chosen = words[i]
        return np.array([len(chosen & other) / len(chosen | other) if chosen | other else 1.0
                         for other in words], dtype=np.float32)

    return similarity_to


def min_max_scale(scores: Sequence[float]) -> np.ndarray:
    """Scores scaled to 0..1 (all 1 when they are equal)."""
    scores = np.asarray(scores, dtype=np.float32)
    if not len(scores):
        return scores
    low, high = float(scores.min()), float(scores.max())
    return (scores - low) / (high - low) if high > low else np.ones_like(scores)


def mmr_select(query_vector: Sequence[float], vectors: Sequence[Sequence[float]], k: int,
               lambda_mult: float, groups: Optional[Sequence[Any]] = None,
               max_per_group: Optional[int] = None) -> List[int]:
    """MMR over embeddings: relevance and similarity are cosine similarities."""
    if not len(vectors) or k <= 0:
        return []
    relevance = _unit_rows(vectors) @ _unit_rows([query_vector])[0]
    return mmr_order(relevance, cosine_similarity_to(vectors), k, lambda_mult,
                     groups, max_per_group)


def mmr_select_lexical(scores: Sequence[float], texts: Sequence[str], k: int,
                       lambda_mult: float, groups: Optional[Sequence[Any]] = None,
                       max_per_group: Optional[int] = None) -> List[int]:
    """MMR without embeddings (keyword and hybrid results): relevance is the
    score relative to the best one, similarity the word overlap (Jaccard)."""
    if not len(texts) or k <= 0:
        return []
    scores = np.asarray(scores, dtype=np.float32)
    top = float(scores.max())
    relevance = scores / top if top > 0 else np.ones_like(scores)
    return mmr_order(relevance, jaccard_similarity_to(texts), k, lambda_mult, groups,
                     max_per_group)


def fuse_rrf(rankings: Sequence[Sequence[Any]], weights: Sequence[float],
             k: int = DEFAULT_RRF_K) -> Dict[Any, float]:
    """Weighted reciprocal rank fusion: each key scores
    ``sum(weight / (k + rank))`` over the rankings (best first) it is in."""
    fused: Dict[Any, float] = defaultdict(float)
    for ranking, weight in zip(rankings, weights):
        for rank, key in enumerate(ranking, start=1):
            fused[key] += weight / (k + rank)
    return dict(fused)


def fuse_relative(scored: Sequence[Sequence[Tuple[Any, float]]],
                  weights: Sequence[float]) -> Dict[Any, float]:
    """Relative score fusion: each list's scores are min-max scaled to 0..1
    (all 1 when they are equal), then summed with the weights."""
    fused: Dict[Any, float] = defaultdict(float)
    for items, weight in zip(scored, weights):
        if not items:
            continue
        values = [score for _, score in items]
        low, high = min(values), max(values)
        for key, score in items:
            fused[key] += weight * ((score - low) / (high - low) if high > low else 1.0)
    return dict(fused)


def top_by_score(candidates: Sequence[Candidate], k: int,
                 max_per_document: Optional[int] = None) -> List[Candidate]:
    """The first ``k`` candidates (already best first), at most
    ``max_per_document`` from one document."""
    chosen, per_document = [], defaultdict(int)
    for candidate in candidates:
        if len(chosen) == k:
            break
        document_id = candidate.chunk.document_id
        if max_per_document is not None and per_document[document_id] >= max_per_document:
            continue
        per_document[document_id] += 1
        chosen.append(candidate)
    return chosen


def collapse_to_parents(candidates: Sequence[Candidate],
                        parents: Dict[int, ParentChunk]) -> Tuple[List[Candidate], int]:
    """Small-to-big: candidates (best first) whose chunk has a parent become
    one candidate per parent, ranked and scored by its best chunk, with
    every matching chunk in ``matches``. Chunks without a parent stay as
    they are. Returns the candidates and how many were folded into a
    better one."""
    collapsed: List[Candidate] = []
    by_parent: Dict[int, Candidate] = {}
    merged = 0
    for candidate in candidates:
        parent = parents.get(candidate.chunk.parent_id) \
            if candidate.chunk.parent_id is not None else None
        if parent is None:
            collapsed.append(candidate)
            continue
        best = by_parent.get(parent.parent_id)
        if best is None:
            candidate.parent = parent
            candidate.matches = [(candidate.chunk, candidate.score)]
            by_parent[parent.parent_id] = candidate
            collapsed.append(candidate)
        else:
            best.matches.append((candidate.chunk, candidate.score))
            merged += 1
    return collapsed, merged


def fuse_queries(lists: Sequence[Sequence[Candidate]], k: int = DEFAULT_RRF_K) -> List[Candidate]:
    """One ranking from the ranked lists of several queries (best first in
    each), by reciprocal rank fusion with equal weights: a chunk found by
    several queries, or ranked high by one, comes first. Each candidate
    keeps its rank and score in every list (``query_ranks``)."""
    fused = fuse_rrf([[c.chunk.chunk_id for c in ranked] for ranked in lists],
                     [1.0] * len(lists), k)
    first: Dict[int, Candidate] = {}
    ranks: Dict[int, List[Tuple[int, int, float]]] = defaultdict(list)
    for index, ranked in enumerate(lists):
        for rank, candidate in enumerate(ranked, start=1):
            chunk_id = candidate.chunk.chunk_id
            ranks[chunk_id].append((index, rank, candidate.score))
            if chunk_id not in first or (first[chunk_id].vector is None and
                                         candidate.vector is not None):
                first[chunk_id] = candidate
    candidates = [Candidate(first[chunk_id].chunk, score, vector=first[chunk_id].vector,
                            query_ranks=ranks[chunk_id])
                  for chunk_id, score in fused.items()]
    # Ties: the better best rank, then the earlier query.
    candidates.sort(key=lambda c: (-c.score, min(rank for _, rank, _ in c.query_ranks),
                                   min(index for index, _, _ in c.query_ranks),
                                   c.chunk.chunk_id))
    return candidates


@dataclass
class Search:
    """One query to search: the original or a transformed one."""

    index: int
    query: TransformedQuery
    # Set when it is searched in the vector index.
    vector: Optional[List[float]] = None
    keyword: bool = False
    vector_hits: List[Tuple[int, float, Optional[List[float]]]] = field(default_factory=list)
    keyword_hits: List[Tuple[int, float]] = field(default_factory=list)

    @property
    def indexes(self) -> List[str]:
        return [name for name, used in (("vector", self.vector is not None),
                                         ("keyword", self.keyword)) if used]


# ------------------------- controller -------------------------

class RetrievalController(BaseController):
    """Search over projects. ``vector``: the query is embedded with the
    collection's model and the vector DB returns candidate chunks.
    ``keyword``: the Postgres full-text index ranks chunks with BM25.
    ``hybrid``: both lists, fused (reciprocal rank or relative score).
    Small-to-big: chunks with a parent are returned as their parent, one
    result per parent. Candidates are read back from Postgres (the source of truth for text and
    location), filtered, de-duplicated, optionally reranked with a
    cross-encoder and diversified (MMR), and returned with citations and
    surrounding context."""

    def __init__(self, process_controller: ProcessController,
                       reranker_client: Optional[RerankerInterface] = None,
                       rerank_by_default: bool = False,
                       llm_client: Optional[LLMInterface] = None):
        super().__init__()
        self.process_controller = process_controller
        self.reranker_client = reranker_client
        self.rerank_by_default = rerank_by_default
        self.llm_client = llm_client
        self.project_model = process_controller.project_model
        self.document_model = process_controller.document_model
        self.chunk_model = process_controller.chunk_model
        self.vectordb_controller = process_controller.vectordb_controller
        self.logger = logging.getLogger("pagelore.retrieval")

    async def retrieve(self, project_ids: Sequence[int], query: Optional[str] = None,
                             vector: Optional[List[float]] = None,
                             options: Optional[RetrievalOptions] = None,
                             viewer: Optional[Viewer] = None) -> dict:
        """``viewer`` (a restricted caller) searches only the documents it
        may see; None searches every document."""
        options = options or RetrievalOptions()
        if options.uses_keywords and not query:
            raise ValueError(f"The {options.mode} mode needs a text query.")
        if options.mode == "keyword" and vector is not None:
            raise ValueError("The keyword mode takes a text query, not a vector.")
        if options.mode == "vector" and (query is None) == (vector is None):
            raise ValueError("Give exactly one of query or vector.")
        if options.query_transform is not None:
            if not query:
                raise ValueError("Query transformations need a text query.")
            if self.llm_client is None:
                raise LLMNotConfiguredError()
        return await run_in_threadpool(self.retrieve_sync, project_ids, query, vector, options,
                                       viewer)

    # ------------------------- sync implementation -------------------------

    def _projects(self, project_ids: Sequence[int]) -> List[Project]:
        projects = []
        for project_id in dict.fromkeys(project_ids):
            project = self.project_model.get_project(project_id)
            if project is None:
                raise ProjectNotFoundError(project_id)
            projects.append(project)
        return projects

    def _check_indexes(self, projects: List[Project], uses_vectors: bool = True) -> List[str]:
        """Raise if a project's vectors can not be searched; warnings for the
        rest. The keyword index is in Postgres, always in step with the
        chunks, so the keyword mode only reports documents being indexed."""
        warnings = []
        for project in projects:
            if uses_vectors:
                state = self.process_controller.index_state(project)
                if state.problem is not None:
                    raise IndexNotReadyError(state)
                counts = state.documents
                if counts.get("stale"):
                    warnings.append(
                        f"Project {project.project_id}: {counts['stale']} document(s) were "
                        "indexed into another collection or with another embedding model and "
                        "may be missing from the results "
                        f"(POST /api/v1/projects/{project.project_id}/reindex).")
            else:
                counts = self.document_model.count_index_states(project.project_id, None)
            busy = counts.get("pending", 0) + counts.get("processing", 0)
            if busy:
                warnings.append(f"Project {project.project_id}: {busy} document(s) are still "
                                "being indexed.")
        return warnings

    def _query_vector(self, query: Optional[str], vector: Optional[List[float]]) -> List[float]:
        embedder = self.vectordb_controller.embedding_client
        if vector is None:
            return embedder.embed_query(query)
        size = embedder.get_dimension()
        if len(vector) != size:
            raise ValueError(f"The query vector has {len(vector)} dimensions; the collections "
                             f"store {size}-d vectors of {embedder.provider_name} model "
                             f"'{embedder.model_name}'.")
        return list(vector)

    def _reranker(self, options: RetrievalOptions, query: Optional[str],
                        warnings: List[str]) -> Optional[RerankerInterface]:
        """The reranker to use for this request, if any."""
        wanted = self.rerank_by_default if options.rerank is None else options.rerank
        if not wanted:
            return None
        if self.reranker_client is None:
            if options.rerank:
                raise RerankerNotConfiguredError()
            return None
        if not query:
            if options.rerank:
                raise ValueError("Reranking needs a text query, not only a vector.")
            warnings.append("Not reranked: the request has a query vector but no text query.")
            return None
        return self.reranker_client

    @staticmethod
    def _candidate_count(options: RetrievalOptions, post_filtered: bool,
                         reranked: bool = False) -> int:
        if options.candidates is not None:
            return max(options.candidates, options.top_k)
        if post_filtered:
            wanted = max(options.top_k * 4, 40)
        else:  # room for duplicates and vectors whose chunk is gone
            wanted = max(options.top_k * 2, options.top_k + 10)
        if reranked:  # the reranker's share, plus room for duplicates
            wanted = max(wanted, options.rerank_count + 10)
        return min(wanted, MAX_CANDIDATES)

    def _vector_hits(self, projects: List[Project], query_vector: List[float], limit: int,
                           allowed: Optional[set], with_vectors: bool, stats: dict
                           ) -> List[Tuple[int, float, Optional[List[float]]]]:
        """``[(chunk_id, score, vector)]`` from the vector DB, best first:
        one search per collection (projects may share one)."""
        push_documents = allowed is not None and len(allowed) <= MAX_PUSHED_DOCUMENT_IDS
        by_collection: Dict[str, List[int]] = defaultdict(list)
        for project in projects:
            by_collection[project.collection_name].append(project.project_id)
        hits = []
        for collection_name, collection_projects in by_collection.items():
            search_filters: Dict[str, Any] = {"project_id": collection_projects}
            if push_documents:
                search_filters["document_id"] = sorted(allowed)
            found = self.vectordb_controller.vectordb_client.search_by_vector(
                collection_name=collection_name, vector=query_vector, limit=limit,
                filters=search_filters, with_vectors=with_vectors)
            if found is None:
                raise CollectionNotFoundError(collection_name)
            hits.extend(found)
        hits.sort(key=lambda hit: hit["score"], reverse=True)
        stats["vector_candidates"] = stats.get("vector_candidates", 0) + len(hits)

        results = []
        for hit in hits:
            try:
                chunk_id = int(hit["id"])
            except (TypeError, ValueError):
                stats["missing_chunk"] += 1  # a record not written by Pagelore
                continue
            results.append((chunk_id, hit["score"], hit.get("vector")))
        return results

    def _keyword_hits(self, projects: List[Project], query: str, limit: int,
                            allowed: Optional[set], options: RetrievalOptions,
                            stats: dict, match: Optional[str] = None
                            ) -> Tuple[List[Tuple[int, float]], Dict[str, List[str]]]:
        """``[(chunk_id, bm25 score)]`` from the Postgres full-text index,
        best first: one search per text search language; and the words
        searched for, per language."""
        by_language: Dict[str, List[int]] = defaultdict(list)
        for project in projects:
            by_language[project.text_search_language].append(project.project_id)
        filters = options.filters
        hits, terms = [], {}
        for language, language_projects in by_language.items():
            found, terms[language] = self.chunk_model.keyword_search(
                language_projects, query, language, limit=limit,
                match=match or options.keyword_match,
                document_ids=sorted(allowed) if allowed is not None else None,
                page_from=filters.page_from, page_to=filters.page_to)
            hits.extend(found)
        hits.sort(key=lambda hit: hit[1], reverse=True)
        hits = hits[:limit]
        stats["keyword_candidates"] = stats.get("keyword_candidates", 0) + len(hits)
        stats["keyword_terms"] = sorted(set(stats.get("keyword_terms") or ()) |
                                        {t for words in terms.values() for t in words})
        return hits, terms

    def _transform(self, query: str, options: RetrievalOptions) -> TransformResult:
        """The queries to search, written by the LLM."""
        if self.llm_client is None:
            raise LLMNotConfiguredError()
        started = time.perf_counter()
        try:
            with llm_purpose("query_transform"):
                return QueryTransformer(self.llm_client).transform(
                    query, options.query_transform, options.mode)
        except LLMError as error:
            if not options.query_transform.fallback:
                raise
            self.logger.warning(f"Query transformation failed; searching the original "
                                f"query: {error}")
            return QueryTransformer.original_only(
                query, str(error), round((time.perf_counter() - started) * 1000, 1))

    def _searches(self, queries: List[TransformedQuery], vector: Optional[List[float]],
                  options: RetrievalOptions) -> List[Search]:
        """The searches to run, with their query vectors: queries are
        embedded as queries, hypothetical passages (hyde) as documents. A
        given ``vector`` is the original query's."""
        searches = [Search(index, query, keyword=options.uses_keywords and not query.vector_only)
                    for index, query in enumerate(queries)]
        if not options.uses_vectors:
            return searches
        embedder = self.vectordb_controller.embedding_client
        to_embed = [s for s in searches if not s.query.keyword_only and not
                    (s.query.kind == "original" and vector is not None)]
        for search in searches:
            if search.query.kind == "original" and vector is not None:
                search.vector = self._query_vector(None, vector)
        queries = [s for s in to_embed if not s.query.vector_only]
        passages = [s for s in to_embed if s.query.vector_only]
        for embed, group in ((embedder.embed_queries, queries),
                             (embedder.embed_documents, passages)):
            if group:
                for search, query_vector in zip(group, embed([s.query.text for s in group])):
                    search.vector = list(query_vector)
        return searches

    def retrieve_sync(self, project_ids: Sequence[int], query: Optional[str],
                      vector: Optional[List[float]], options: RetrievalOptions,
                      viewer: Optional[Viewer] = None) -> dict:
        """Search, timed: the metrics, a ``retrieval`` span with a child per
        stage, ``stats["timings_ms"]`` and one log line per search."""
        timings: Dict[str, float] = {}
        started = time.perf_counter()
        features = self._features(options)
        with tracing.span("retrieval", {
                "retrieval.mode": options.mode, "retrieval.top_k": options.top_k,
                "retrieval.project_count": len(project_ids)}) as current:
            try:
                result = self._retrieve(project_ids, query, vector, options, viewer, timings)
            except Exception as error:
                elapsed = time.perf_counter() - started
                metrics.RETRIEVAL_REQUESTS.labels(mode=options.mode, outcome="error").inc()
                metrics.RETRIEVAL_DURATION.labels(mode=options.mode).observe(elapsed)
                tracing.mark_error(current, error)
                level = logging.INFO if isinstance(error, CLIENT_ERRORS + (IndexNotReadyError,)) \
                    else logging.WARNING
                search_logger.log(level, f"Search failed: {type(error).__name__}: {error}",
                                extra={**self._log_fields(query, options, project_ids,
                                                          features),
                                       "error_type": type(error).__name__,
                                       "duration_ms": round(elapsed * 1000, 1),
                                       "timings_ms": dict(timings)})
                raise
            elapsed = time.perf_counter() - started
            stats = result["stats"]
            count = len(result["results"])
            # Known only now: the reranker may be on by default, and parents
            # are used only when the documents have them.
            if result["reranker"] is not None:
                features.append("rerank")
            if "parent_merged" in stats:
                features.append("parents")
            metrics.RETRIEVAL_REQUESTS.labels(
                mode=options.mode, outcome="results" if count else "empty").inc()
            metrics.RETRIEVAL_DURATION.labels(mode=options.mode).observe(
                elapsed, exemplar=tracing.exemplar())
            metrics.RETRIEVAL_RESULTS.labels(mode=options.mode).observe(count)
            metrics.RETRIEVAL_CANDIDATES.labels(mode=options.mode).observe(stats["candidates"])
            for feature in features:
                metrics.RETRIEVAL_FEATURES.labels(feature=feature).inc()
            tracing.set_attributes(current, {"retrieval.results": count,
                                             "retrieval.candidates": stats["candidates"],
                                             "retrieval.features": ",".join(features)})
            search_logger.info(
                f"Search ({options.mode}): {count} results from {stats['candidates']} "
                f"candidates in {stats['took_ms']} ms",
                extra={**self._log_fields(query, options, project_ids, features),
                       "results": count, "candidates": stats["candidates"],
                       "duration_ms": stats["took_ms"], "timings_ms": dict(timings),
                       "warnings": len(result["warnings"])})
            return result

    @staticmethod
    def _features(options: RetrievalOptions) -> List[str]:
        """The options a search asked for, for pagelore_retrieval_features_total
        (rerank and parents are added once known to be used)."""
        features = []
        if options.query_transform is not None:
            features.append("query_transform")
        if options.graph is not None:
            features.append("graph")
        if options.diversity > 0:
            features.append("diversity")
        if options.filters.filters_documents or options.filters.filters_pages:
            features.append("filters")
        if options.neighbors:
            features.append("neighbors")
        return features

    def _log_fields(self, query: Optional[str], options: RetrievalOptions,
                    project_ids: Sequence[int], features: List[str]) -> Dict[str, Any]:
        fields: Dict[str, Any] = {"mode": options.mode, "top_k": options.top_k,
                                  "project_ids": list(project_ids), "features": features,
                                  "query_chars": len(query or "")}
        if query and log_query_text():
            fields["query"] = query[:500]
        return fields

    def _retrieve(self, project_ids: Sequence[int], query: Optional[str],
                  vector: Optional[List[float]], options: RetrievalOptions,
                  viewer: Optional[Viewer], timings: Dict[str, float]) -> dict:
        started = time.perf_counter()

        def timed(name: str):
            return stage(metrics.RETRIEVAL_STAGE, name, timings, span_prefix="retrieval.")

        with timed("prepare"):
            projects = self._projects(project_ids)
            project_ids = [p.project_id for p in projects]
            warnings = self._check_indexes(projects, options.uses_vectors)
        filters = options.filters
        stats: Dict[str, Any] = {"candidates": 0, "missing_chunk": 0, "filtered": 0,
                                 "below_threshold": 0, "duplicate": 0}

        reranked_by = None
        transform: Optional[TransformResult] = None
        searches: List[Search] = []
        graph_info: Optional[dict] = None
        graph_entities: Dict[int, dict] = {}

        def response(results, documents):
            stats["took_ms"] = round((time.perf_counter() - started) * 1000, 1)
            stats["timings_ms"] = timings
            return {"query": query, "mode": options.mode, "project_ids": project_ids,
                    "reranker": reranked_by,
                    "query_transform": self._transform_info(options, transform, searches),
                    "graph": graph_info,
                    "results": results, "documents": documents, "stats": stats,
                    "warnings": warnings}

        # A restricted caller: only when some document is hidden from it does
        # the search need a document filter (the common all-public case
        # costs one indexed query).
        with timed("access"):
            principals = None
            if viewer is not None and self.document_model.has_hidden_documents(
                    project_ids, viewer.principals):
                principals = viewer.principals
            allowed = None
            if filters.filters_documents or principals is not None:
                allowed = set(self.document_model.find_document_ids(
                    project_ids,
                    document_ids=filters.document_ids,
                    exclude_document_ids=filters.exclude_document_ids,
                    file_extensions=filters.file_extensions,
                    created_after=filters.created_after,
                    created_before=filters.created_before,
                    metadata=filters.metadata,
                    sources=filters.sources,
                    external_ids=filters.external_ids,
                    folder=filters.folder,
                    principals=principals,
                ))
                if not allowed:
                    return response([], [])

        reranker = self._reranker(options, query, warnings)
        if options.query_transform is not None:
            if not query:
                raise ValueError("Query transformations need a text query.")
            with timed("transform"):
                transform = self._transform(query, options)
            warnings.extend(transform.warnings)
            queries = transform.queries
        else:
            queries = [TransformedQuery("original", query or "")]
        diversify = options.diversity > 0
        # Small-to-big: chunks of one parent become one result, so more
        # candidates are needed for top_k results.
        use_parents = options.return_parents and self.chunk_model.has_parents(project_ids)
        post_filtered = diversify or options.max_per_document is not None or \
            filters.filters_pages or options.mode == "hybrid" or use_parents or \
            len(queries) > 1 or options.graph is not None or \
            (allowed is not None and len(allowed) > MAX_PUSHED_DOCUMENT_IDS)
        limit = self._candidate_count(options, post_filtered, reranked=reranker is not None)

        with timed("embed"):
            searches = self._searches(queries, vector, options)
        multi = len(searches) > 1
        terms: Dict[str, set] = defaultdict(set)
        for search in searches:
            if search.vector is not None:
                with timed("vector_search"):
                    search.vector_hits = self._vector_hits(
                        projects, search.vector, limit, allowed,
                        with_vectors=diversify and options.mode == "vector", stats=stats)
            if search.keyword:
                # Expansion terms are alternatives: any of them may match.
                match = "any" if search.query.keyword_only else None
                with timed("keyword_search"):
                    search.keyword_hits, found_terms = self._keyword_hits(
                        projects, search.query.text, limit, allowed, options, stats, match)
                for language, words in found_terms.items():
                    terms[language].update(words)
            stats["candidates"] += len(search.vector_hits) + len(search.keyword_hits)
        if terms and not any(terms.values()):
            warnings.append("The query has no words the keyword index can match (only stop "
                            f"words in {', '.join(sorted(terms))}).")
        if multi:
            stats["searches"] = len(searches)

        with timed("fetch_chunks"):
            chunks = {c.chunk_id: c for c in self.chunk_model.get_chunks(
                list(dict.fromkeys(hit[0] for search in searches
                                   for hits in (search.vector_hits, search.keyword_hits)
                                   for hit in hits)),
                project_ids=project_ids, indexed_only=True)}

        def usable(chunk_id: int, seen: set) -> Optional[DataChunk]:
            """The hit's chunk, unless it is gone, repeated or filtered out."""
            chunk = chunks.get(chunk_id)
            if chunk is None or chunk_id in seen:
                stats["missing_chunk"] += 1
                return None
            seen.add(chunk_id)
            if (allowed is not None and chunk.document_id not in allowed) or \
                    (filters.filters_pages and not filters.page_matches(chunk.chunk_metadata)):
                stats["filtered"] += 1
                return None
            return chunk

        def ranked_list(search: Search) -> List[Candidate]:
            """The search's candidates, best first, above ``score_threshold``."""
            seen_vector, seen_keyword = set(), set()
            vector_list = [(cid, score, vec) for cid, score, vec in search.vector_hits
                           if usable(cid, seen_vector) is not None]
            keyword_list = [(cid, score) for cid, score in search.keyword_hits
                            if usable(cid, seen_keyword) is not None]
            if options.mode == "vector":
                ranked = [Candidate(chunks[cid], score, vector=vec)
                          for cid, score, vec in vector_list]
            elif options.mode == "keyword":
                ranked = [Candidate(chunks[cid], score) for cid, score in keyword_list]
            else:
                ranked = self._fuse(chunks, vector_list, keyword_list, options)
            if options.score_threshold is not None:
                kept = [c for c in ranked if c.score >= options.score_threshold]
                stats["below_threshold"] += len(ranked) - len(kept)
                ranked = kept
            return ranked

        with timed("rank"):
            lists = [ranked_list(search) for search in searches]
            ranked = fuse_queries(lists, options.rrf_k) if multi else lists[0]
        if options.graph is not None:
            with timed("graph"):
                ranking = self._graph_controller().rank(
                    project_ids, query, [c.chunk.chunk_id for c in ranked], options.graph,
                    principals, allowed, limit, warnings)
                if ranking is not None:
                    ranked, graph_info = self._fuse_graph(ranked, ranking, options, project_ids,
                                                          allowed)
                    graph_entities = ranking.entities
        if use_parents:
            with timed("parents"):
                ranked, stats["parent_merged"] = collapse_to_parents(
                    ranked, self.chunk_model.get_parents(
                        c.chunk.parent_id for c in ranked if c.chunk.parent_id is not None))

        candidates: List[Candidate] = []
        seen_texts = set()
        for candidate in ranked:
            if options.dedupe:
                key = dedupe_key(candidate.text)
                if key in seen_texts:
                    stats["duplicate"] += 1
                    continue
                seen_texts.add(key)
            candidates.append(candidate)

        if reranker is not None and candidates:
            rerank_query = transform.primary if transform is not None else query
            with timed("rerank"):
                candidates = self._rerank(reranker, rerank_query, candidates, options, stats)
            reranked_by = {"provider": reranker.provider_name, "model": reranker.model_name}

        with timed("select"):
            groups = [c.chunk.document_id for c in candidates]
            if diversify and candidates and (reranked_by is not None or multi or
                                             graph_info is not None):
                # Relevance from the reranker or the fused rank (several queries:
                # no single query vector); similarity from the stored vectors
                # when the vector DB returned them, else from the words.
                if options.mode == "vector" and all(c.vector is not None for c in candidates):
                    similarity_to = cosine_similarity_to([c.vector for c in candidates])
                else:
                    similarity_to = jaccard_similarity_to([c.text for c in candidates])
                order = mmr_order(min_max_scale([c.score for c in candidates]), similarity_to,
                                  options.top_k, lambda_mult=1.0 - options.diversity, groups=groups,
                                  max_per_group=options.max_per_document)
                selected = [candidates[i] for i in order]
            elif diversify and candidates and options.mode == "vector":
                if all(c.vector is not None for c in candidates):
                    order = mmr_select(searches[0].vector, [c.vector for c in candidates],
                                       options.top_k,
                                       lambda_mult=1.0 - options.diversity, groups=groups,
                                       max_per_group=options.max_per_document)
                    selected = [candidates[i] for i in order]
                else:
                    warnings.append("The vector DB did not return stored vectors, so the results "
                                    "are ranked by score only (diversity ignored).")
                    selected = top_by_score(candidates, options.top_k, options.max_per_document)
            elif diversify and candidates:
                order = mmr_select_lexical([c.score for c in candidates],
                                           [c.text for c in candidates], options.top_k,
                                           lambda_mult=1.0 - options.diversity, groups=groups,
                                           max_per_group=options.max_per_document)
                selected = [candidates[i] for i in order]
            else:
                selected = top_by_score(candidates, options.top_k, options.max_per_document)

        with timed("assemble"):
            documents = {d.document_id: d for d in self.document_model.get_documents(
                sorted({c.chunk.document_id for c in selected}))}
            replaced_by = self.document_model.replaced_by(list(documents.values()), principals)
            contexts = self._contexts(selected, options.neighbors) if options.neighbors else {}

            results, summaries = [], {}
            for rank, candidate in enumerate(selected, start=1):
                chunk = candidate.chunk
                document = documents.get(chunk.document_id)
                file_name = document.file_name if document is not None else ""
                metadata = candidate.metadata
                result = {
                    "rank": rank,
                    "score": candidate.score,
                    "chunk_id": chunk.chunk_id,
                    "project_id": chunk.project_id,
                    "document_id": chunk.document_id,
                    "file_name": file_name,
                    "chunk_index": chunk.chunk_index,
                    "text": candidate.text,
                    "metadata": metadata,
                    "citation": format_citation(file_name, metadata),
                }
                if candidate.parent is not None:
                    result.update(
                        parent_id=candidate.parent.parent_id,
                        parent_index=candidate.parent.parent_index,
                        matches=[{"chunk_id": match.chunk_id, "chunk_index": match.chunk_index,
                                  "score": score, "text": match.chunk_text,
                                  "metadata": match.chunk_metadata or {}}
                                 for match, score in candidate.matches])
                if candidate.retrieval_rank is not None:
                    result.update(retrieval_score=candidate.retrieval_score,
                                  retrieval_rank=candidate.retrieval_rank)
                if graph_info is not None:
                    result["graph"] = {
                        "score": candidate.graph_score, "rank": candidate.graph_rank,
                        "base_score": candidate.base_score, "base_rank": candidate.base_rank,
                        "entities": [graph_entities[e] for e in candidate.graph_entities
                                     if e in graph_entities]}
                if multi:
                    result["query_ranks"] = [{"query": index, "rank": rank, "score": score}
                                             for index, rank, score in candidate.query_ranks]
                elif options.mode == "hybrid":
                    result.update(vector_score=candidate.vector_score,
                                  vector_rank=candidate.vector_rank,
                                  keyword_score=candidate.keyword_score,
                                  keyword_rank=candidate.keyword_rank)
                if chunk.chunk_id in contexts:
                    result["context"], result["context_chunks"] = contexts[chunk.chunk_id]
                results.append(result)

                summary = summaries.get(chunk.document_id)
                if summary is None and document is not None:
                    summary = summaries[chunk.document_id] = {
                        "document_id": document.document_id,
                        "project_id": document.project_id,
                        "file_name": document.file_name,
                        "file_extension": document.file_extension,
                        "mime_type": document.mime_type,
                        "metadata": document.user_metadata or {},
                        "document_metadata": document.document_metadata or {},
                        "source": document.source,
                        "source_uri": document.source_uri,
                        "external_id": document.external_id,
                        "version": document.version,
                        "content_date": content_date(document),
                        "replaced_by": replaced_by.get(document.document_id, []),
                        "created_at": document.created_at,
                        "hits": 0,
                        "best_score": candidate.score,
                    }
                if summary is not None:
                    summary["hits"] += 1
                    summary["best_score"] = max(summary["best_score"], candidate.score)

        return response(results, list(summaries.values()))

    def _graph_controller(self) -> GraphController:
        return GraphController(GraphModel.create_instance(db_client=self.chunk_model.db_client),
                               self.process_controller)

    def _fuse_graph(self, ranked: List[Candidate], ranking: GraphRanking,
                    options: RetrievalOptions, project_ids: Sequence[int],
                    allowed: Optional[set]) -> Tuple[List[Candidate], dict]:
        """The search's list and the graph's, fused by weighted reciprocal
        rank. Chunks only the graph found are read (and checked against the
        filters) here."""
        filters = options.filters
        known = {c.chunk.chunk_id: c for c in ranked}
        new_ids = [chunk_id for chunk_id, _ in ranking.chunks if chunk_id not in known]
        fetched = {c.chunk_id: c for c in self.chunk_model.get_chunks(
            new_ids, project_ids=project_ids, indexed_only=True)} if new_ids else {}
        graph_list: List[Tuple[int, float]] = []
        for chunk_id, score in ranking.chunks:
            if chunk_id not in known:
                chunk = fetched.get(chunk_id)
                if chunk is None or (allowed is not None and chunk.document_id not in allowed) \
                        or (filters.filters_pages and
                            not filters.page_matches(chunk.chunk_metadata)):
                    continue
            graph_list.append((chunk_id, score))
        fused = fuse_rrf([list(known), [chunk_id for chunk_id, _ in graph_list]],
                         [1.0, options.graph.weight], options.rrf_k)
        base_ranks = {chunk_id: rank for rank, chunk_id in enumerate(known, start=1)}
        graph_ranks = {chunk_id: (rank, score)
                       for rank, (chunk_id, score) in enumerate(graph_list, start=1)}
        candidates = []
        for chunk_id, score in fused.items():
            candidate = known.get(chunk_id)
            if candidate is not None:
                candidate.base_score, candidate.base_rank = candidate.score, base_ranks[chunk_id]
            else:
                candidate = Candidate(fetched[chunk_id], 0.0)
            candidate.score = score
            if chunk_id in graph_ranks:
                candidate.graph_rank, candidate.graph_score = graph_ranks[chunk_id]
            candidate.graph_entities = ranking.chunk_entities.get(chunk_id, [])
            candidates.append(candidate)
        worst = len(known) + len(graph_list) + 1
        candidates.sort(key=lambda c: (-c.score, min(c.base_rank or worst, c.graph_rank or worst),
                                       c.chunk.chunk_id))
        info = {**ranking.info, "ranked": len(graph_list),
                "graph_only": sum(1 for c in candidates if c.base_rank is None)}
        return candidates, info

    @staticmethod
    def _transform_info(options: RetrievalOptions, transform: Optional[TransformResult],
                        searches: List[Search]) -> Optional[dict]:
        if transform is None:
            return None
        return {
            "kinds": list(options.query_transform.kinds),
            "primary_query": transform.primary,
            "queries": [{"index": s.index, "kind": s.query.kind, "text": s.query.text,
                         "indexes": s.indexes} for s in searches],
            "provider": transform.provider,
            "model": transform.model,
            "input_tokens": transform.input_tokens,
            "output_tokens": transform.output_tokens,
            "attempts": transform.attempts,
            "took_ms": transform.took_ms,
            "error": transform.error,
        }

    def _rerank(self, reranker: RerankerInterface, query: str, candidates: List[Candidate],
                options: RetrievalOptions, stats: dict) -> List[Candidate]:
        """The best ``rerank_count`` candidates, scored and ordered by the
        reranker (the rest are dropped), above ``rerank_threshold``. The
        reranker reads each text (with ``rerank_neighbors`` chunks on each
        side) under its document's title."""
        pool = candidates[:options.rerank_count]
        names = {d.document_id: d.file_name for d in self.document_model.get_documents(
            sorted({c.chunk.document_id for c in pool}))}
        contexts = self._contexts(pool, options.rerank_neighbors) \
            if options.rerank_neighbors else {}
        started = time.perf_counter()
        scores = reranker.score(query, [
            rerank_text(names.get(c.chunk.document_id),
                        contexts.get(c.chunk.chunk_id, (c.text,))[0]) for c in pool])
        stats["reranked"] = len(pool)
        stats["rerank_ms"] = round((time.perf_counter() - started) * 1000, 1)
        for rank, (candidate, score) in enumerate(zip(pool, scores), start=1):
            candidate.retrieval_score, candidate.retrieval_rank = candidate.score, rank
            candidate.score = score
        pool.sort(key=lambda c: (-c.score, c.retrieval_rank))
        if options.rerank_threshold is not None:
            kept = [c for c in pool if c.score >= options.rerank_threshold]
            stats["below_rerank_threshold"] = len(pool) - len(kept)
            pool = kept
        return pool

    @staticmethod
    def _fuse(chunks: Dict[int, DataChunk],
              vector_list: List[Tuple[int, float, Optional[List[float]]]],
              keyword_list: List[Tuple[int, float]],
              options: RetrievalOptions) -> List[Candidate]:
        """One ranking from the vector and keyword lists, best first."""
        weights = (options.alpha, 1.0 - options.alpha)
        vector_scores = [(cid, score) for cid, score, _ in vector_list]
        if options.fusion == "rrf":
            fused = fuse_rrf([[cid for cid, _ in vector_scores],
                              [cid for cid, _ in keyword_list]], weights, options.rrf_k)
        else:
            fused = fuse_relative([vector_scores, keyword_list], weights)

        by_vector = {cid: (rank, score) for rank, (cid, score) in enumerate(vector_scores, 1)}
        by_keyword = {cid: (rank, score) for rank, (cid, score) in enumerate(keyword_list, 1)}
        ranked = []
        for chunk_id, score in fused.items():
            v_rank, v_score = by_vector.get(chunk_id, (None, None))
            k_rank, k_score = by_keyword.get(chunk_id, (None, None))
            ranked.append(Candidate(chunks[chunk_id], score, vector_score=v_score,
                                    vector_rank=v_rank, keyword_score=k_score,
                                    keyword_rank=k_rank))
        # Ties (e.g. alpha 0 or 1): the better rank in either list first.
        ranked.sort(key=lambda c: (-c.score, min(c.vector_rank or MAX_CANDIDATES + 1,
                                                 c.keyword_rank or MAX_CANDIDATES + 1),
                                   c.chunk.chunk_id))
        return ranked

    @staticmethod
    def _window(candidate: Candidate, neighbors: int) -> Tuple[int, int]:
        """The chunk_index range of a result's context: ``neighbors`` chunks
        on each side of its chunk, or of its parent's chunks."""
        first = last = candidate.chunk.chunk_index
        metadata = (candidate.parent.parent_metadata or {}) if candidate.parent is not None else {}
        if isinstance(metadata.get("chunk_start"), int) and \
                isinstance(metadata.get("chunk_end"), int):
            first, last = metadata["chunk_start"], metadata["chunk_end"]
        return max(0, first - neighbors), last + neighbors

    def _contexts(self, selected: List[Candidate], neighbors: int) -> Dict[int, tuple]:
        """Per chunk: its text (or its parent's) with ``neighbors`` chunks on
        each side, and the ``[first, last]`` chunk_index of that window."""
        ranges = {c.chunk.chunk_id: self._window(c, neighbors) for c in selected}
        found = self.chunk_model.get_chunk_windows(
            {(c.chunk.document_id, *ranges[c.chunk.chunk_id]) for c in selected})
        by_chunk = {}
        for candidate in selected:
            chunk = candidate.chunk
            first, last = ranges[chunk.chunk_id]
            by_chunk[chunk.chunk_id] = [
                found[(chunk.document_id, index)] for index in range(first, last + 1)
                if (chunk.document_id, index) in found] or [chunk]

        # The stored document text, only for windows with gaps between chunks.
        texts: Dict[int, Optional[str]] = {}
        for candidate in selected:
            chunk = candidate.chunk
            if chunk.document_id not in texts and has_gap(by_chunk[chunk.chunk_id]):
                texts[chunk.document_id] = self._document_text(chunk.project_id,
                                                               chunk.document_id)
        return {chunk_id: (merge_chunks(window, texts.get(window[0].document_id)),
                           [window[0].chunk_index, window[-1].chunk_index])
                for chunk_id, window in by_chunk.items()}

    def _document_text(self, project_id: int, document_id: int) -> Optional[str]:
        """The text the document's chunk offsets point into."""
        document = self.document_model.get_document(project_id, document_id)
        if document is None or not document.sections:
            return None
        return DocumentText(loaded_from_document(document)).text
