import logging
import re
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from psycopg import pq
from sqlalchemy import event, text

from .BaseDataModel import BaseDataModel

# BM25 parameters: term frequency saturation and length normalization.
BM25_K1 = 1.2
BM25_B = 0.75

# A segment covers the chunk ids that share ``chunk_id >> SEGMENT_BITS``; a
# posting is the rest of the id and an 8-bit weight.
SEGMENT_BITS = 17
SEGMENT_SIZE = 1 << SEGMENT_BITS
MAX_WEIGHT = 255
PACKED = np.dtype(">u4")

# Chunks merged per transaction (it keeps the project from being changed).
MERGE_BATCH_CHUNKS = 20_000
# With more chunks than this waiting, scanning them all is slower than the
# full-text index: search as projects without a compact index are.
MAX_WAITING_CHUNKS = 50_000
# A document filter of at most this many chunks: just read them.
SCAN_CHUNKS = 2_000
# A segment is rebuilt when this share of its chunks was deleted, or when its
# weights were computed with an average length this far from the project's.
MAX_DELETED = 0.1
MAX_LENGTH_DRIFT = 0.2
# Advisory lock class: one process at a time changes a project's index.
LOCK_CLASS = 0x6B7769  # "kwi"

# Adds chunks of one segment. tf and length as KEYWORD_SEARCH_SQL has them.
ADD_POSTINGS_SQL = """
INSERT INTO keyword_postings AS p (project_id, lexeme, segment, chunk_count, data)
SELECT :project_id, t.lexeme, :segment, count(*),
       string_agg(substring(int8send(
           ((c.chunk_id - CAST(:first_id AS bigint)) << 8)
           | greatest(1, round(:max_weight * t.tf / (t.tf + :k1 * (1 - :b
                 + :b * length(c.search_vector) / CAST(:avg_length AS float8)))))::bigint)
           FROM 5), ''::bytea)
FROM unnest(CAST(:chunk_ids AS bigint[])) AS ids(chunk_id)
JOIN chunks AS c ON c.chunk_id = ids.chunk_id
CROSS JOIN LATERAL (
    SELECT lexeme, coalesce(cardinality(positions), 1)::float8 AS tf
    FROM unnest(c.search_vector)
) AS t
GROUP BY t.lexeme
ON CONFLICT (project_id, lexeme, segment) DO UPDATE
SET chunk_count = p.chunk_count + excluded.chunk_count, data = p.data || excluded.data
"""

ADD_SEGMENT_SQL = """
INSERT INTO keyword_segments AS s
    (project_id, segment, chunk_count, total_length, avg_length, documents)
VALUES (:project_id, :segment, :chunk_count, :total_length, :avg_length, :documents)
ON CONFLICT (project_id, segment) DO UPDATE
SET chunk_count = s.chunk_count + excluded.chunk_count,
    total_length = s.total_length + excluded.total_length,
    documents = s.documents || excluded.documents
"""

# The words of the query in the chunks of some documents. OFFSET 0 keeps the
# planner from reading the full-text index, which is slow for common words.
SCAN_SQL = """
SELECT c.chunk_id, c.project_id, length(c.search_vector) AS dl, t.lexeme,
       coalesce(cardinality(t.positions), 1) AS tf
FROM (
    SELECT * FROM chunks WHERE document_id = ANY(:scan_documents) OFFSET 0
) AS c
CROSS JOIN LATERAL unnest(c.search_vector) AS t(lexeme, positions, weights)
WHERE c.search_vector @@ {tsquery}
  AND t.lexeme = ANY(:lexemes)
  {conditions}
"""

# Which of the best chunks may be returned: chunks deleted since they were
# merged are gone, and their document may be waiting to be merged again.
CHECK_SQL = """
SELECT c.chunk_id
FROM chunks AS c
JOIN documents AS d ON d.document_id = c.document_id
WHERE c.chunk_id = ANY(:chunk_ids)
  AND d.status = 'indexed'
  AND d.keyword_merged
  {conditions}
"""


class QueryExpression:
    """A tsquery (as Postgres prints it) evaluated on sets of chunks given as
    boolean arrays. A phrase can't be: it counts as all of its words, and
    ``exact`` is False; the chunks found then need a check."""

    TOKEN = re.compile(r"\s*('(?:[^'\\]|''|\\.)*'|<->|<\d+>|[&|!()])", re.S)

    def __init__(self, tsquery: str):
        self._tokens = [m.group(1) for m in self.TOKEN.finditer(tsquery)]
        self._position = 0
        self.lexemes: List[str] = []
        self.exact = True
        self._tree = self._or() if self._tokens else None
        if self._position != len(self._tokens):
            raise ValueError(f"Can not read the text search query: {tsquery}")

    def _next(self) -> Optional[str]:
        return self._tokens[self._position] if self._position < len(self._tokens) else None

    def _binary(self, operand: Callable, is_operator: Callable[[str], bool], name: str):
        parts = [operand()]
        while self._next() is not None and is_operator(self._next()):
            self._position += 1
            parts.append(operand())
        return parts[0] if len(parts) == 1 else (name, parts)

    def _or(self):
        return self._binary(self._and, lambda token: token == "|", "or")

    def _and(self):
        return self._binary(self._phrase, lambda token: token == "&", "and")

    def _phrase(self):
        tree = self._binary(self._not, lambda token: token.startswith("<"), "phrase")
        if tree[0] == "phrase":
            self.exact = False
        return tree

    def _not(self):
        token = self._next()
        if token is None:
            raise ValueError("The text search query ends early.")
        self._position += 1
        if token == "!":
            return ("not", [self._not()])
        if token == "(":
            tree = self._or()
            if self._next() != ")":
                raise ValueError("The text search query has an open parenthesis.")
            self._position += 1
            return tree
        lexeme = token[1:-1].replace("''", "'").replace("\\\\", "\\")
        self.lexemes.append(lexeme)
        return ("word", lexeme)

    def matches(self, chunks_with: Callable[[str], np.ndarray]) -> np.ndarray:
        """The chunks that may match (all of them do when ``exact``)."""
        return self._matches(self._tree, chunks_with)[0]

    def _matches(self, tree, chunks_with) -> Tuple[np.ndarray, bool]:
        kind, value = tree
        if kind == "word":
            return chunks_with(value), True
        found = [self._matches(part, chunks_with) for part in value]
        mask, exact = found[0]
        if kind == "not":
            # What does not match for sure is unknown: leave nothing out.
            return (~mask, True) if exact else (np.ones_like(mask), False)
        for other, other_exact in found[1:]:
            mask = mask | other if kind == "or" else mask & other
            exact = exact and other_exact
        return mask, exact and kind != "phrase"


class SegmentScores:
    """The scores of the chunks of some segments, and the best of them."""

    def __init__(self):
        self.scores: Dict[Tuple[int, int], np.ndarray] = {}

    def best(self, count: int) -> Tuple[np.ndarray, np.ndarray]:
        """The ``count`` best (chunk ids, scores); ties by chunk id."""
        ids, scores = [np.empty(0, "i8")], [np.empty(0, "f4")]
        for (_, segment), values in self.scores.items():
            if count < len(values):
                cut = np.partition(values, len(values) - count)[len(values) - count]
            else:
                cut = np.float32(0)
            if cut > 0:
                above = np.flatnonzero(values > cut)
                # Many chunks may share the last score: the first ones.
                ties = np.flatnonzero(values == cut)[:count - len(above)]
                found = np.concatenate([above, ties])
            else:
                found = np.flatnonzero(values > 0)
            ids.append(found.astype("i8") + (segment << SEGMENT_BITS))
            scores.append(values[found])
        ids, scores = np.concatenate(ids), np.concatenate(scores)
        order = np.lexsort((ids, -scores))[:count]
        return ids[order], scores[order]


def _binary_results(conn, cursor, statement, parameters, context, executemany) -> None:
    cursor.format = pq.Format.BINARY


def read_packed(session, statement: str, params: dict):
    """Rows of a query for packed columns: sent as they are, not as
    hexadecimal text (twice the size, and slower to read)."""
    connection = session.connection()
    event.listen(connection, "before_cursor_execute", _binary_results)
    try:
        return connection.execute(text(statement), params)
    finally:
        event.remove(connection, "before_cursor_execute", _binary_results)


def inverse_frequency(total: int, holding: int) -> float:
    """BM25's weight of a word that ``holding`` of ``total`` chunks hold."""
    total = max(total, holding)
    return float(np.log(1 + (total - holding + 0.5) / (holding + 0.5)))


class KeywordIndexModel(BaseDataModel):
    """The compact keyword index of large projects (``KeywordPosting``).

    Documents are merged into it in the background (``merge_waiting``, called
    by the job worker). A search scores the merged chunks from it and reads
    the chunks of the documents not merged yet, so new documents are found at
    once. Chunks deleted since they were merged stay in it until ``clean``
    rebuilds their segment: a search checks the chunks it returns."""

    def __init__(self, db_client: object, merge_chunks: Optional[int] = None):
        super().__init__(db_client=db_client)
        self.db_client = db_client
        self.merge_chunks = self.app_settings.KEYWORD_INDEX_MERGE_CHUNKS \
            if merge_chunks is None else merge_chunks
        self.logger = logging.getLogger("pagelore.keywords")

    @classmethod
    def create_instance(cls, db_client: object, merge_chunks: Optional[int] = None):
        instance = cls(db_client, merge_chunks)
        return instance

    @property
    def enabled(self) -> bool:
        return self.merge_chunks > 0

    # ------------------------- changes to chunks -------------------------

    @staticmethod
    def document_changed(session, document_id: int) -> None:
        """Call before adding or deleting a document's chunks, in the same
        transaction: it is searched directly until it is merged again. The
        update also makes a merge of the document at this moment wait, or
        leave it out."""
        session.execute(text("UPDATE documents SET keyword_merged = false "
                             "WHERE document_id = :document_id"), {"document_id": document_id})

    @staticmethod
    def drop(session, project_id: int) -> None:
        """Empty a project's index (its words changed), in the transaction
        that holds the project's row lock."""
        params = {"project_id": project_id}
        session.execute(text("DELETE FROM keyword_postings WHERE project_id = :project_id"),
                        params)
        session.execute(text("DELETE FROM keyword_segments WHERE project_id = :project_id"),
                        params)
        session.execute(text("UPDATE documents SET keyword_merged = false "
                             "WHERE project_id = :project_id AND keyword_merged"), params)

    # ------------------------- merging -------------------------

    def merge_waiting(self, should_stop: Callable[[], bool] = lambda: False) -> int:
        """Merge the waiting documents of every project that has at least
        ``merge_chunks`` chunks waiting; returns the chunks merged."""
        if not self.enabled:
            return 0
        with self.db_client() as session:
            project_ids = session.execute(text(
                "SELECT project_id FROM documents WHERE NOT keyword_merged "
                "AND status = 'indexed' GROUP BY project_id "
                "HAVING sum(chunk_count) >= :merge_chunks ORDER BY project_id"),
                {"merge_chunks": self.merge_chunks}).scalars().all()
        total = 0
        for project_id in project_ids:
            started, merged = time.monotonic(), 0
            while not should_stop():
                batch = self.merge_batch(project_id)
                merged += batch
                if batch < MERGE_BATCH_CHUNKS:
                    break
            if merged:
                self.logger.info(
                    f"Keyword index: merged {merged} chunks of project {project_id} in "
                    f"{time.monotonic() - started:.1f}s", extra={"project_id": project_id})
            total += merged
        return total

    @staticmethod
    def _lock(session, project_id: int) -> bool:
        """Whether this transaction may change the project's index: no other
        process does, and the project exists. Its text search language can't
        change meanwhile (that takes the row's FOR UPDATE lock)."""
        if not session.execute(text("SELECT pg_try_advisory_xact_lock(:lock, :project_id)"),
                               {"lock": LOCK_CLASS, "project_id": project_id}).scalar_one():
            return False
        return session.execute(text(
            "SELECT 1 FROM projects WHERE project_id = :project_id FOR KEY SHARE"),
            {"project_id": project_id}).scalar_one_or_none() is not None

    @staticmethod
    def _document_chunks(session, document_ids: Sequence[int]) -> np.ndarray:
        """``[chunk_id, document_id, length]`` rows, by chunk id."""
        rows = session.execute(text(
            "SELECT chunk_id, document_id, coalesce(length(search_vector), 0) FROM chunks "
            "WHERE document_id = ANY(:document_ids) ORDER BY chunk_id"),
            {"document_ids": list(document_ids)}).all()
        return np.array([tuple(row) for row in rows], "i8").reshape(-1, 3)

    def merge_batch(self, project_id: int, max_chunks: int = MERGE_BATCH_CHUNKS) -> int:
        """Merge waiting documents of a project, oldest first, about
        ``max_chunks`` chunks; returns how many were merged (0: none waits,
        or another process is at it)."""
        with self.db_client() as session:
            with session.begin():
                if not self._lock(session, project_id):
                    return 0
                waiting = session.execute(text(
                    "SELECT document_id, chunk_count FROM documents "
                    "WHERE project_id = :project_id AND NOT keyword_merged "
                    "AND status = 'indexed' ORDER BY document_id LIMIT :max_chunks"),
                    {"project_id": project_id, "max_chunks": max_chunks}).all()
                document_ids, size = [], 0
                for document_id, chunk_count in waiting:
                    if size >= max_chunks:
                        break
                    document_ids.append(document_id)
                    size += chunk_count
                if not document_ids:
                    return 0
                chunks = self._document_chunks(session, document_ids)
                self._add(session, project_id, chunks)
                self._mark_merged(session, document_ids, chunks)
        return len(chunks)

    def _mark_merged(self, session, document_ids: List[int], chunks: np.ndarray) -> None:
        """Documents whose chunks changed since they were read (or are
        changing now) stay waiting; chunks of theirs already merged are
        known by the segments, and not added twice."""
        locked = session.execute(text(
            "SELECT document_id FROM documents WHERE document_id = ANY(:document_ids) "
            "ORDER BY document_id FOR NO KEY UPDATE SKIP LOCKED"),
            {"document_ids": document_ids}).scalars().all()
        before, now = {}, {}
        for found, rows in ((before, chunks), (now, self._document_chunks(session, locked))):
            for chunk_id, document_id, _ in rows.tolist():
                found.setdefault(document_id, set()).add(chunk_id)
        unchanged = [d for d in locked if before.get(d) == now.get(d)]
        session.execute(text("UPDATE documents SET keyword_merged = true "
                             "WHERE document_id = ANY(:document_ids)"),
                        {"document_ids": unchanged})

    def _add(self, session, project_id: int, chunks: np.ndarray) -> None:
        """Add ``[chunk_id, document_id, length]`` rows to the segments."""
        if not len(chunks):
            return
        segments = {row.segment: row for row in session.execute(text(
            "SELECT segment, chunk_count, total_length, avg_length FROM keyword_segments "
            "WHERE project_id = :project_id"), {"project_id": project_id}).all()}
        count = sum(row.chunk_count for row in segments.values()) + len(chunks)
        length = sum(row.total_length for row in segments.values()) + int(chunks[:, 2].sum())
        # Sorting 20,000 chunks' words in memory instead of on disk.
        session.execute(text("SET LOCAL work_mem = '64MB'"))
        numbers = chunks[:, 0] >> SEGMENT_BITS
        for segment in np.unique(numbers).tolist():
            first_id = segment << SEGMENT_BITS
            added = chunks[numbers == segment]
            if segment in segments:
                packed = session.execute(text(
                    "SELECT documents FROM keyword_segments "
                    "WHERE project_id = :project_id AND segment = :segment"),
                    {"project_id": project_id, "segment": segment}).scalar_one()
                present = np.frombuffer(packed, PACKED).reshape(-1, 2)[:, 0]
                added = added[~np.isin(added[:, 0] - first_id, present)]
                avg_length = segments[segment].avg_length
            else:
                avg_length = max(1.0, length / count)
            if not len(added):
                continue
            params = {"project_id": project_id, "segment": segment, "avg_length": avg_length}
            session.execute(text(ADD_POSTINGS_SQL), {
                **params, "first_id": first_id, "chunk_ids": added[:, 0].tolist(),
                "k1": BM25_K1, "b": BM25_B, "max_weight": MAX_WEIGHT})
            documents = np.column_stack([added[:, 0] - first_id, added[:, 1]])
            session.execute(text(ADD_SEGMENT_SQL), {
                **params, "chunk_count": len(added), "total_length": int(added[:, 2].sum()),
                "documents": documents.astype(PACKED).tobytes()})

    # ------------------------- cleaning -------------------------

    def clean(self, should_stop: Callable[[], bool] = lambda: False) -> int:
        """Rebuild the segments with many deleted chunks, or whose weights
        were computed when chunks had another average length; returns how
        many were rebuilt."""
        if not self.enabled:
            return 0
        with self.db_client() as session:
            segments = session.execute(text(
                "SELECT project_id, segment, chunk_count, avg_length, "
                "sum(total_length) OVER project / greatest(1, sum(chunk_count) OVER project) "
                "AS project_length FROM keyword_segments "
                "WINDOW project AS (PARTITION BY project_id) ORDER BY project_id, segment"
            )).all()
            present = {}
            for project_id in sorted({row.project_id for row in segments}):
                for segment, count in session.execute(text(
                        f"SELECT c.chunk_id >> {SEGMENT_BITS}, count(*) FROM chunks AS c "
                        "JOIN documents AS d ON d.document_id = c.document_id "
                        "WHERE c.project_id = :project_id AND d.keyword_merged GROUP BY 1"),
                        {"project_id": project_id}).all():
                    present[project_id, segment] = count
        rebuilt = 0
        for row in segments:
            deleted = row.chunk_count - present.get((row.project_id, row.segment), 0)
            drift = abs(row.avg_length / max(1.0, float(row.project_length)) - 1)
            if (deleted > MAX_DELETED * row.chunk_count or drift > MAX_LENGTH_DRIFT) \
                    and not should_stop():
                rebuilt += self.rebuild_segment(row.project_id, row.segment)
        if rebuilt:
            self.logger.info(f"Keyword index: rebuilt {rebuilt} segment(s)")
        return rebuilt

    def rebuild_segment(self, project_id: int, segment: int) -> bool:
        """Make a segment again from the chunks it covers that still exist."""
        params = {"project_id": project_id, "segment": segment}
        where = "WHERE project_id = :project_id AND segment = :segment"
        with self.db_client() as session:
            with session.begin():
                if not self._lock(session, project_id):
                    return False
                packed = session.execute(text(
                    f"SELECT documents FROM keyword_segments {where}"),
                    params).scalar_one_or_none()
                if packed is None:
                    return False
                covered = np.frombuffer(packed, PACKED).reshape(-1, 2)[:, 0].astype("i8")
                rows = session.execute(text(
                    "SELECT c.chunk_id, c.document_id, coalesce(length(c.search_vector), 0) "
                    "FROM chunks AS c JOIN documents AS d ON d.document_id = c.document_id "
                    "WHERE c.chunk_id = ANY(:chunk_ids) AND d.keyword_merged "
                    "ORDER BY c.chunk_id"),
                    {"chunk_ids": (covered + (segment << SEGMENT_BITS)).tolist()}).all()
                session.execute(text(f"DELETE FROM keyword_postings {where}"), params)
                session.execute(text(f"DELETE FROM keyword_segments {where}"), params)
                self._add(session, project_id,
                          np.array([tuple(row) for row in rows], "i8").reshape(-1, 3))
        return True

    # ------------------------- searching -------------------------

    def search(self, project_ids: Sequence[int], terms: Sequence[str], limit: int,
               tsquery: str, params: dict, match: str = "any",
               conditions: Sequence[str] = (), document_ids: Optional[Sequence[int]] = None
               ) -> Optional[List[Tuple[int, float]]]:
        """``[(chunk_id, bm25 score)]`` as ``ChunkModel.keyword_search``
        returns them, or None when these projects have no compact index (or
        one too far behind).

        ``tsquery`` is SQL using ``params``; ``conditions`` are SQL
        conditions on the chunk ``c`` ("AND ...") besides the document
        filter."""
        if not self.enabled:
            return None
        project_ids, terms = list(project_ids), list(terms)
        with self.db_client() as session:
            # One snapshot: a document merged meanwhile is found once.
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            lengths = {row.project_id: float(row.avg_length) for row in session.execute(text(
                "SELECT project_id, sum(total_length) / greatest(1, sum(chunk_count)) "
                "AS avg_length FROM keyword_segments WHERE project_id = ANY(:project_ids) "
                "GROUP BY project_id"), {"project_ids": project_ids}).all()}
            if not lengths:
                return None
            scan = self._few_documents(session, project_ids, document_ids)
            merged = scan is None
            if merged:
                scan = self._waiting(session, project_ids, document_ids)
                if sum(scan.values()) > MAX_WAITING_CHUNKS:
                    return None

            index = _MergedChunks()
            if merged:
                expression = None
                if match == "all":
                    expression = QueryExpression(session.execute(
                        text(f"SELECT CAST({tsquery} AS text)"), params).scalar_one())
                index.read(session, project_ids, terms, expression, document_ids)
            scanned = _ScannedChunks(self._scan(session, scan, terms, tsquery, params,
                                                conditions), lengths)
            total = index.total + sum(scan.values())
            weights = {term: inverse_frequency(
                total, index.holding.get(term, 0) + scanned.holding.get(term, 0))
                for term in terms}

            checks = list(conditions)
            if index.needs_check:
                checks.append(f"AND c.search_vector @@ {tsquery}")
            hits = scanned.score(weights)
            hits.extend(self._checked(session, index.score(weights), limit, params, checks))
        hits.sort(key=lambda hit: (-hit[1], hit[0]))
        return hits[:limit]

    @staticmethod
    def _few_documents(session, project_ids: List[int],
                       document_ids: Optional[Sequence[int]]) -> Optional[Dict[int, int]]:
        """The documents of a filter (document_id: chunks) when they have few
        chunks, so reading those is fastest; else None."""
        if document_ids is None or len(document_ids) > SCAN_CHUNKS:
            return None
        found = {row.document_id: row.chunk_count for row in session.execute(text(
            "SELECT document_id, chunk_count FROM documents "
            "WHERE document_id = ANY(:document_ids) AND project_id = ANY(:project_ids) "
            "AND status = 'indexed'"),
            {"document_ids": list(document_ids), "project_ids": project_ids}).all()}
        return found if sum(found.values()) <= SCAN_CHUNKS else None

    @staticmethod
    def _waiting(session, project_ids: List[int],
                 document_ids: Optional[Sequence[int]]) -> Dict[int, int]:
        """The indexed documents not merged yet: document_id: chunks."""
        waiting = {row.document_id: row.chunk_count for row in session.execute(text(
            "SELECT document_id, chunk_count FROM documents "
            "WHERE project_id = ANY(:project_ids) AND NOT keyword_merged "
            "AND status = 'indexed'"), {"project_ids": project_ids}).all()}
        if document_ids is None:
            return waiting
        return {d: waiting[d] for d in waiting.keys() & set(document_ids)}

    @staticmethod
    def _scan(session, documents: Dict[int, int], terms: List[str], tsquery: str,
              params: dict, conditions: Sequence[str]) -> list:
        if not documents:
            return []
        return session.execute(
            text(SCAN_SQL.format(tsquery=tsquery, conditions="\n  ".join(conditions))),
            {**params, "scan_documents": list(documents), "lexemes": terms}).all()

    @staticmethod
    def _checked(session, scores: SegmentScores, limit: int, params: dict,
                 conditions: Sequence[str]) -> List[Tuple[int, float]]:
        """The best ``limit`` chunks that exist and meet ``conditions``."""
        statement = text(CHECK_SQL.format(conditions="\n  ".join(conditions)))
        hits: List[Tuple[int, float]] = []
        # A few more than needed, as some may be gone; then ever more.
        done, count = 0, limit + limit // 10 + 10
        while len(hits) < limit:
            ids, values = scores.best(count)
            if len(ids) <= done:
                break
            batch = ids[done:].tolist()
            valid = set(session.execute(statement, {**params, "chunk_ids": batch}).scalars())
            hits.extend((chunk_id, float(value)) for chunk_id, value
                        in zip(batch, values[done:]) if chunk_id in valid)
            if len(ids) < count:
                break
            done, count = len(ids), count * 8
        return hits[:limit]


class _MergedChunks:
    """The query's words in the compact index."""

    def __init__(self):
        # Chunks that may be found, and how many of them hold each word.
        self.total = 0
        self.holding: Dict[str, int] = {}
        # The chunks found must be checked against the query (a phrase).
        self.needs_check = False
        self._postings: Dict[Tuple[int, int], List[Tuple[str, np.ndarray]]] = {}

    def read(self, session, project_ids: List[int], terms: List[str],
             expression: Optional[QueryExpression], document_ids: Optional[Sequence[int]]):
        allowed = self._allowed(session, project_ids, document_ids)
        if document_ids is None:
            self.total = session.execute(text(
                "SELECT coalesce(sum(chunk_count), 0) FROM keyword_segments "
                "WHERE project_id = ANY(:project_ids)"), {"project_ids": project_ids}
            ).scalar_one()
        else:
            self.total = sum(int(mask.sum()) for mask in allowed.values())
        self.needs_check = expression is not None and not expression.exact
        words = sorted(set(terms) | set(expression.lexemes if expression else ()))
        for project_id, segment, lexeme, data in read_packed(
                session, "SELECT project_id, segment, lexeme, data FROM keyword_postings "
                "WHERE project_id = ANY(:project_ids) AND lexeme = ANY(:words)",
                {"project_ids": project_ids, "words": words}):
            packed = np.frombuffer(data, PACKED).astype("u4")
            self._postings.setdefault((project_id, segment), []).append((lexeme, packed))
        scored = set(terms)
        for key, postings in self._postings.items():
            mask = allowed.get(key)
            if expression is not None:
                matching = self._matching(postings, expression)
                mask = matching if mask is None else matching & mask
            kept = []
            for lexeme, packed in postings:
                if lexeme not in scored:
                    continue
                if mask is not None:
                    packed = packed[mask[packed >> 8]]
                self.holding[lexeme] = self.holding.get(lexeme, 0) + len(packed)
                kept.append((lexeme, packed))
            self._postings[key] = kept

    @staticmethod
    def _allowed(session, project_ids: List[int], document_ids: Optional[Sequence[int]]
                 ) -> Dict[Tuple[int, int], np.ndarray]:
        """Per segment, which chunks are of the documents of the filter."""
        if document_ids is None:
            return {}
        documents = np.fromiter(document_ids, "i8", len(document_ids))
        allowed = {}
        for project_id, segment, packed in read_packed(
                session, "SELECT project_id, segment, documents FROM keyword_segments "
                "WHERE project_id = ANY(:project_ids)", {"project_ids": project_ids}):
            pairs = np.frombuffer(packed, PACKED).reshape(-1, 2).astype("i8")
            mask = np.zeros(SEGMENT_SIZE, bool)
            mask[pairs[np.isin(pairs[:, 1], documents), 0]] = True
            allowed[project_id, segment] = mask
        return allowed

    @staticmethod
    def _matching(postings: List[Tuple[str, np.ndarray]],
                  expression: QueryExpression) -> np.ndarray:
        holding = {}
        for lexeme, packed in postings:
            holding[lexeme] = mask = np.zeros(SEGMENT_SIZE, bool)
            mask[packed >> 8] = True
        none = np.zeros(SEGMENT_SIZE, bool)
        return expression.matches(lambda lexeme: holding.get(lexeme, none))

    def score(self, weights: Dict[str, float]) -> SegmentScores:
        result = SegmentScores()
        steps = np.arange(MAX_WEIGHT + 1, dtype="f4") * np.float32((BM25_K1 + 1) / MAX_WEIGHT)
        by_weight = {term: steps * np.float32(weight) for term, weight in weights.items()}
        for key, postings in self._postings.items():
            scores = np.zeros(SEGMENT_SIZE, "f4")
            for lexeme, packed in postings:
                scores[packed >> 8] += by_weight[lexeme][packed & 0xFF]
            result.scores[key] = scores
        return result


class _ScannedChunks:
    """The query's words in chunks read directly (``SCAN_SQL`` rows)."""

    def __init__(self, rows: list, lengths: Dict[int, float]):
        self._rows = rows
        self.holding: Dict[str, int] = {}
        chunk_lengths = {}
        for chunk_id, _, length, lexeme, _ in rows:
            self.holding[lexeme] = self.holding.get(lexeme, 0) + 1
            chunk_lengths[chunk_id] = length
        # Projects without a compact index: the average of the chunks found.
        self._length = max(1.0, sum(chunk_lengths.values()) / max(1, len(chunk_lengths)))
        self._lengths = lengths

    def score(self, weights: Dict[str, float]) -> List[Tuple[int, float]]:
        scores: Dict[int, float] = {}
        for chunk_id, project_id, length, lexeme, tf in self._rows:
            average = max(1.0, self._lengths.get(project_id, self._length))
            norm = BM25_K1 * (1 - BM25_B + BM25_B * length / average)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + \
                weights[lexeme] * tf * (BM25_K1 + 1) / (tf + norm)
        return list(scores.items())
