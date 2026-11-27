import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .ProcessController import IndexState, ProcessController, loaded_from_document
from .ProjectController import ProjectNotFoundError
from .VectorDBController import CollectionNotFoundError
from models.db_schemes import DataChunk, Project
from stores.chunking.ChunkerInterface import DocumentText

# Most records asked from the vector DB per collection and query.
MAX_CANDIDATES = 500
# Up to this many allowed documents are sent to the vector DB as a filter;
# beyond it, hits are filtered afterwards (from a larger candidate pool).
MAX_PUSHED_DOCUMENT_IDS = 1000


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

    @property
    def filters_documents(self) -> bool:
        return any(value is not None for value in (
            self.document_ids, self.file_extensions, self.created_after,
            self.created_before)) or bool(self.exclude_document_ids)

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


@dataclass
class RetrievalOptions:
    top_k: int = 5
    score_threshold: Optional[float] = None
    neighbors: int = 0
    diversity: float = 0.0
    max_per_document: Optional[int] = None
    dedupe: bool = True
    candidates: Optional[int] = None
    filters: RetrievalFilters = field(default_factory=RetrievalFilters)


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


def mmr_select(query_vector: Sequence[float], vectors: Sequence[Sequence[float]], k: int,
               lambda_mult: float, groups: Optional[Sequence[Any]] = None,
               max_per_group: Optional[int] = None) -> List[int]:
    """Maximal marginal relevance: indexes of ``k`` vectors, each chosen for
    being close to the query and far from the ones already chosen.
    ``lambda_mult`` 1 is pure relevance, 0 pure diversity. At most
    ``max_per_group`` indexes share a ``groups`` value."""
    if not len(vectors) or k <= 0:
        return []
    candidates = _unit_rows(vectors)
    relevance = candidates @ _unit_rows([query_vector])[0]
    closest_chosen = np.full(len(candidates), -np.inf, dtype=np.float32)
    available = np.ones(len(candidates), dtype=bool)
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
        closest_chosen = np.maximum(closest_chosen, candidates @ candidates[best])
    return chosen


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


# ------------------------- controller -------------------------

class RetrievalController(BaseController):
    """Semantic search over projects: the query is embedded with the
    collection's model, the vector DB returns candidate chunks, which are
    read back from Postgres (the source of truth for text and location),
    filtered, de-duplicated, optionally diversified (MMR), and returned
    with citations and surrounding context."""

    def __init__(self, process_controller: ProcessController):
        super().__init__()
        self.process_controller = process_controller
        self.project_model = process_controller.project_model
        self.document_model = process_controller.document_model
        self.chunk_model = process_controller.chunk_model
        self.vectordb_controller = process_controller.vectordb_controller
        self.logger = logging.getLogger("uvicorn.error")

    async def retrieve(self, project_ids: Sequence[int], query: Optional[str] = None,
                             vector: Optional[List[float]] = None,
                             options: Optional[RetrievalOptions] = None) -> dict:
        if (query is None) == (vector is None):
            raise ValueError("Give exactly one of query or vector.")
        return await run_in_threadpool(self.retrieve_sync, project_ids, query, vector,
                                       options or RetrievalOptions())

    # ------------------------- sync implementation -------------------------

    def _projects(self, project_ids: Sequence[int]) -> List[Project]:
        projects = []
        for project_id in dict.fromkeys(project_ids):
            project = self.project_model.get_project(project_id)
            if project is None:
                raise ProjectNotFoundError(project_id)
            projects.append(project)
        return projects

    def _check_indexes(self, projects: List[Project]) -> List[str]:
        """Raise if a project can not be searched; warnings for the rest."""
        warnings = []
        for project in projects:
            state = self.process_controller.index_state(project)
            if state.problem is not None:
                raise IndexNotReadyError(state)
            counts = state.documents
            if counts.get("stale"):
                warnings.append(
                    f"Project {project.project_id}: {counts['stale']} document(s) were indexed "
                    "into another collection or with another embedding model and may be "
                    f"missing from the results (POST /api/v1/projects/{project.project_id}/reindex).")
            busy = counts.get("pending", 0) + counts.get("processing", 0)
            if busy:
                warnings.append(f"Project {project.project_id}: {busy} document(s) are still "
                                "being indexed.")
        return warnings

    def _query_vector(self, query: Optional[str], vector: Optional[List[float]]) -> List[float]:
        embedder = self.vectordb_controller.embedding_client
        if query is not None:
            return embedder.embed_query(query)
        size = embedder.get_dimension()
        if len(vector) != size:
            raise ValueError(f"The query vector has {len(vector)} dimensions; the collections "
                             f"store {size}-d vectors of {embedder.provider_name} model "
                             f"'{embedder.model_name}'.")
        return list(vector)

    @staticmethod
    def _candidate_count(options: RetrievalOptions, post_filtered: bool) -> int:
        if options.candidates is not None:
            return max(options.candidates, options.top_k)
        if post_filtered:
            wanted = max(options.top_k * 4, 40)
        else:  # room for duplicates and vectors whose chunk is gone
            wanted = max(options.top_k * 2, options.top_k + 10)
        return min(wanted, MAX_CANDIDATES)

    def retrieve_sync(self, project_ids: Sequence[int], query: Optional[str],
                            vector: Optional[List[float]], options: RetrievalOptions) -> dict:
        started = time.perf_counter()
        projects = self._projects(project_ids)
        project_ids = [p.project_id for p in projects]
        filters = options.filters
        warnings = self._check_indexes(projects)
        stats = {"candidates": 0, "missing_chunk": 0, "filtered": 0,
                 "below_threshold": 0, "duplicate": 0}

        def response(results, documents):
            stats["took_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return {"query": query, "project_ids": project_ids, "results": results,
                    "documents": documents, "stats": stats, "warnings": warnings}

        allowed = None
        if filters.filters_documents:
            allowed = set(self.document_model.find_document_ids(
                project_ids,
                document_ids=filters.document_ids,
                exclude_document_ids=filters.exclude_document_ids,
                file_extensions=filters.file_extensions,
                created_after=filters.created_after,
                created_before=filters.created_before,
            ))
            if not allowed:
                return response([], [])
        push_documents = allowed is not None and len(allowed) <= MAX_PUSHED_DOCUMENT_IDS

        query_vector = self._query_vector(query, vector)
        diversify = options.diversity > 0
        post_filtered = diversify or options.max_per_document is not None or \
            filters.filters_pages or (allowed is not None and not push_documents)
        limit = self._candidate_count(options, post_filtered)

        # One search per collection (projects may share one).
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
                filters=search_filters, with_vectors=diversify)
            if found is None:
                raise CollectionNotFoundError(collection_name)
            hits.extend(found)
        hits.sort(key=lambda hit: hit["score"], reverse=True)
        stats["candidates"] = len(hits)

        chunk_ids = []
        for hit in hits:
            try:
                chunk_ids.append(int(hit["id"]))
            except (TypeError, ValueError):
                chunk_ids.append(None)  # a record not written by Pagelore
        chunks = {c.chunk_id: c for c in self.chunk_model.get_chunks(
            [i for i in chunk_ids if i is not None], project_ids=project_ids)}

        candidates: List[Candidate] = []
        seen_ids, seen_texts = set(), set()
        for hit, chunk_id in zip(hits, chunk_ids):
            chunk = chunks.get(chunk_id)
            if chunk is None or chunk_id in seen_ids:
                stats["missing_chunk"] += 1
                continue
            seen_ids.add(chunk_id)
            if (allowed is not None and chunk.document_id not in allowed) or \
                    (filters.filters_pages and not filters.page_matches(chunk.chunk_metadata)):
                stats["filtered"] += 1
                continue
            if options.score_threshold is not None and hit["score"] < options.score_threshold:
                stats["below_threshold"] += 1
                continue
            if options.dedupe:
                key = dedupe_key(chunk.chunk_text)
                if key in seen_texts:
                    stats["duplicate"] += 1
                    continue
                seen_texts.add(key)
            candidates.append(Candidate(chunk=chunk, score=hit["score"], vector=hit.get("vector")))

        if diversify and candidates and all(c.vector is not None for c in candidates):
            order = mmr_select(query_vector, [c.vector for c in candidates], options.top_k,
                               lambda_mult=1.0 - options.diversity,
                               groups=[c.chunk.document_id for c in candidates],
                               max_per_group=options.max_per_document)
            selected = [candidates[i] for i in order]
        else:
            if diversify and candidates:
                warnings.append("The vector DB did not return stored vectors, so the results "
                                "are ranked by score only (diversity ignored).")
            selected = top_by_score(candidates, options.top_k, options.max_per_document)

        documents = {d.document_id: d for d in self.document_model.get_documents(
            sorted({c.chunk.document_id for c in selected}))}
        contexts = self._contexts(selected, options.neighbors) if options.neighbors else {}

        results, summaries = [], {}
        for rank, candidate in enumerate(selected, start=1):
            chunk = candidate.chunk
            document = documents.get(chunk.document_id)
            file_name = document.file_name if document is not None else ""
            metadata = chunk.chunk_metadata or {}
            result = {
                "rank": rank,
                "score": candidate.score,
                "chunk_id": chunk.chunk_id,
                "project_id": chunk.project_id,
                "document_id": chunk.document_id,
                "file_name": file_name,
                "chunk_index": chunk.chunk_index,
                "text": chunk.chunk_text,
                "metadata": metadata,
                "citation": format_citation(file_name, metadata),
            }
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
                    "metadata": document.document_metadata or {},
                    "created_at": document.created_at,
                    "hits": 0,
                    "best_score": candidate.score,
                }
            if summary is not None:
                summary["hits"] += 1
                summary["best_score"] = max(summary["best_score"], candidate.score)

        return response(results, list(summaries.values()))

    def _contexts(self, selected: List[Candidate], neighbors: int) -> Dict[int, tuple]:
        """Per chunk: its text with ``neighbors`` chunks on each side, and the
        ``[first, last]`` chunk_index of that window."""
        windows = {(c.chunk.document_id, max(0, c.chunk.chunk_index - neighbors),
                    c.chunk.chunk_index + neighbors) for c in selected}
        found = self.chunk_model.get_chunk_windows(windows)
        by_chunk = {}
        for candidate in selected:
            chunk = candidate.chunk
            by_chunk[chunk.chunk_id] = [
                found[(chunk.document_id, index)]
                for index in range(max(0, chunk.chunk_index - neighbors),
                                   chunk.chunk_index + neighbors + 1)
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
