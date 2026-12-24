from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import (Text, and_, bindparam, cast, delete, func, insert, or_, select,
                        text)
from sqlalchemy.dialects.postgresql import REGCONFIG

from .BaseDataModel import BaseDataModel
from .KeywordIndexModel import BM25_B, BM25_K1, KeywordIndexModel
from .db_schemes import DataChunk, Document, ParentChunk, Project
from .text_search import normalized, normalized_sql
from .enums import DocumentStatusEnum


def search_text(context, chunk_text):
    """SQL for the text a chunk's full-text index is built from: its
    context (when it has one) and its text."""
    return func.concat_ws(" ", context, chunk_text)


def tsquery_any(lexemes: Sequence[str]) -> str:
    """A tsquery matching any of ``lexemes`` (already normalized), as text."""
    quoted = ("'" + lexeme.replace("\\", "\\\\").replace("'", "''") + "'"
              for lexeme in lexemes)
    return " | ".join(quoted)


# Ranks the chunks that match a tsquery with BM25: term frequencies come from
# the chunks' tsvectors, document frequencies from the matching chunks (every
# chunk holding a query term matches), N from the documents' chunk counts.
# Chunk length is its number of distinct lexemes, averaged over the matches.
# For projects without a compact keyword index (KeywordIndexModel).
KEYWORD_SEARCH_SQL = """
WITH matched AS (
    SELECT c.chunk_id, c.search_vector AS sv, length(c.search_vector) AS dl
    FROM chunks AS c
    JOIN documents AS d ON d.document_id = c.document_id
    WHERE c.project_id = ANY(:project_ids)
      AND d.status = 'indexed'
      AND c.search_vector @@ {tsquery}
      {conditions}
),
terms AS (
    SELECT m.chunk_id, m.dl, t.lexeme, coalesce(cardinality(t.positions), 1) AS tf
    FROM matched AS m
    CROSS JOIN LATERAL unnest(m.sv) AS t(lexeme, positions, weights)
    WHERE t.lexeme = ANY(:lexemes)
),
df AS (
    SELECT lexeme, count(*) AS n FROM terms GROUP BY lexeme
),
corpus AS (
    SELECT greatest(
               (SELECT coalesce(sum(d.chunk_count), 0) FROM documents AS d
                WHERE d.project_id = ANY(:project_ids) AND d.status = 'indexed'
                {document_conditions}),
               (SELECT count(*) FROM matched))::float8 AS n,
           greatest((SELECT avg(dl) FROM matched), 1)::float8 AS avgdl
)
SELECT t.chunk_id,
       sum(ln(1 + (corpus.n - df.n + 0.5) / (df.n + 0.5))
           * t.tf * (:k1 + 1) / (t.tf + :k1 * (1 - :b + :b * t.dl / corpus.avgdl))) AS score
FROM terms AS t
JOIN df USING (lexeme)
CROSS JOIN corpus
GROUP BY t.chunk_id
ORDER BY score DESC, t.chunk_id
LIMIT :limit
"""


class ChunkModel(BaseDataModel):
    """Chunks of documents, as embedded. ``chunk_id`` is also the vector's
    id in the vector DB. Synchronous; controllers call it from the
    threadpool."""

    INSERT_BATCH_SIZE = 1000

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client
        self.keyword_index = KeywordIndexModel.create_instance(db_client)

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    def insert_many_chunks(self, project_id: int, document_id: int, chunks: List[dict],
                                 text_search_language: Optional[str] = None,
                                 batch_size: int = INSERT_BATCH_SIZE) -> List[int]:
        """Insert ``[{"chunk_index", "chunk_text", "chunk_metadata"}]`` in one
        transaction, with their full-text index built in
        ``text_search_language`` (default: the project's); returns the new
        ``chunk_id``s in the same order."""
        chunk_ids, _ = self.insert_chunks_with_parents(
            project_id, document_id, chunks, None, text_search_language, batch_size)
        return chunk_ids

    def insert_chunks_with_parents(self, project_id: int, document_id: int, chunks: List[dict],
                                         parents: Optional[List[dict]] = None,
                                         text_search_language: Optional[str] = None,
                                         batch_size: int = INSERT_BATCH_SIZE
                                         ) -> Tuple[List[int], List[int]]:
        """Insert ``parents`` (``[{"parent_index", "parent_text",
        "parent_metadata"}]``) and ``chunks`` in one transaction; a chunk's
        ``"parent_index"`` links it to its parent, and its optional
        ``"chunk_context"`` is stored and keyword-indexed with its text, in
        ``text_search_language`` or else the project's (read under a lock, so
        a language being changed at the same time waits). Returns the new
        ``chunk_id``s and ``parent_id``s, in the order given."""
        parent_rows = [{
            "project_id": project_id,
            "document_id": document_id,
            "parent_index": parent["parent_index"],
            "parent_text": self.strip_nul(parent["parent_text"]),
            "parent_metadata": self.strip_nul(parent.get("parent_metadata")),
        } for parent in parents or []]
        parent_statement = insert(ParentChunk).returning(
            ParentChunk.parent_id, sort_by_parameter_order=True)

        def chunk_statement(language: str):
            return insert(DataChunk).values(
                project_id=bindparam("p_project_id"),
                document_id=bindparam("p_document_id"),
                parent_id=bindparam("p_parent_id", type_=DataChunk.__table__.c.parent_id.type),
                chunk_index=bindparam("p_chunk_index"),
                chunk_text=bindparam("p_chunk_text"),
                chunk_metadata=bindparam("p_chunk_metadata", type_=DataChunk.__table__.c.chunk_metadata.type),
                chunk_context=bindparam("p_chunk_context", type_=DataChunk.__table__.c.chunk_context.type),
                search_vector=func.to_tsvector(
                    cast(language, REGCONFIG),
                    normalized(search_text(bindparam("p_chunk_context", type_=Text()),
                                           bindparam("p_chunk_text", type_=Text())),
                               language)),
            ).returning(DataChunk.chunk_id, sort_by_parameter_order=True)

        chunk_ids: List[int] = []
        parent_ids: List[int] = []
        with self.db_client() as session:
            with session.begin():
                language = session.execute(
                    select(Project.text_search_language)
                    .where(Project.project_id == project_id).with_for_update(read=True)
                ).scalar_one_or_none()
                language = text_search_language or language or "simple"
                KeywordIndexModel.document_changed(session, document_id)
                statement = chunk_statement(language)
                for i in range(0, len(parent_rows), batch_size):
                    parent_ids.extend(session.execute(
                        parent_statement, parent_rows[i:i + batch_size]).scalars().all())
                by_index = {row["parent_index"]: parent_id
                            for row, parent_id in zip(parent_rows, parent_ids)}
                rows = [{
                    "p_project_id": project_id,
                    "p_document_id": document_id,
                    "p_parent_id": by_index.get(chunk.get("parent_index")),
                    "p_chunk_index": chunk["chunk_index"],
                    "p_chunk_text": self.strip_nul(chunk["chunk_text"]),
                    "p_chunk_metadata": self.strip_nul(chunk.get("chunk_metadata")),
                    "p_chunk_context": self.strip_nul(chunk.get("chunk_context")) or None,
                } for chunk in chunks]
                for i in range(0, len(rows), batch_size):
                    chunk_ids.extend(session.execute(
                        statement, rows[i:i + batch_size]).scalars().all())
        return chunk_ids, parent_ids

    def query_terms(self, query: str, text_search_language: str) -> List[str]:
        """The words of ``query`` as the full-text index stores them
        (stemmed, without stop words), sorted."""
        with self.db_client() as session:
            terms = session.execute(
                select(func.tsvector_to_array(func.to_tsvector(
                    cast(text_search_language, REGCONFIG),
                    normalized(query, text_search_language))))
            ).scalar_one()
        return list(terms or [])

    def keyword_search(self, project_ids: Sequence[int], query: str, text_search_language: str,
                             limit: int, match: str = "any",
                             document_ids: Optional[Sequence[int]] = None,
                             page_from: Optional[int] = None,
                             page_to: Optional[int] = None) -> Tuple[List[Tuple[int, float]],
                                                                     List[str]]:
        """Chunks of indexed documents matching ``query``, best first, as
        ``[(chunk_id, bm25 score)]``, and the query's terms.

        ``match`` "any": chunks holding at least one query term. "all": web
        search syntax (``websearch_to_tsquery``): every word, "quoted phrases",
        ``or``, ``-excluded``.

        Large projects are searched in their compact keyword index: the same
        ranking, but for weights rounded to 8 bits and the average chunk
        length being the project's, not the matches'."""
        if match not in ("any", "all"):
            raise ValueError(f"Unknown keyword match '{match}'; use any or all.")
        terms = self.query_terms(query, text_search_language)
        if not terms or not project_ids or (document_ids is not None and not document_ids):
            return [], terms

        params = {"project_ids": list(project_ids), "lexemes": terms, "limit": limit,
                  "k1": BM25_K1, "b": BM25_B, "language": text_search_language}
        if match == "any":
            tsquery = "CAST(:tsquery AS tsquery)"
            params["tsquery"] = tsquery_any(terms)
        else:
            query_sql, norm_params = normalized_sql(":query", text_search_language)
            tsquery = f"websearch_to_tsquery(CAST(:language AS regconfig), {query_sql})"
            params.update(query=query, **norm_params)

        conditions, document_conditions = [], ""
        # Chunks whose pages overlap the range (as RetrievalFilters.page_matches).
        if page_from is not None or page_to is not None:
            conditions.append("AND c.chunk_metadata ? 'page_start'")
        if page_from is not None:
            conditions.append("AND coalesce((c.chunk_metadata->>'page_end')::int, "
                              "(c.chunk_metadata->>'page_start')::int) >= :page_from")
            params["page_from"] = page_from
        if page_to is not None:
            conditions.append("AND (c.chunk_metadata->>'page_start')::int <= :page_to")
            params["page_to"] = page_to

        hits = self.keyword_index.search(project_ids, terms, limit, tsquery, params, match,
                                         conditions, document_ids)
        if hits is not None:
            return hits, terms

        if document_ids is not None:
            conditions.append("AND c.document_id = ANY(:document_ids)")
            document_conditions = "AND d.document_id = ANY(:document_ids)"
            params["document_ids"] = list(document_ids)
        sql = KEYWORD_SEARCH_SQL.format(tsquery=tsquery, conditions="\n      ".join(conditions),
                                        document_conditions=document_conditions)
        with self.db_client() as session:
            rows = session.execute(text(sql), params).all()
        return [(int(row.chunk_id), float(row.score)) for row in rows], terms

    def delete_chunks_by_document(self, document_id: int) -> int:
        """Delete a document's chunks and parent chunks; returns the number
        of chunks deleted."""
        with self.db_client() as session:
            with session.begin():
                KeywordIndexModel.document_changed(session, document_id)
                result = session.execute(
                    delete(DataChunk).where(DataChunk.document_id == document_id)
                )
                session.execute(
                    delete(ParentChunk).where(ParentChunk.document_id == document_id))
        return result.rowcount

    def get_contexts_by_document(self, document_id: int) -> Dict[str, str]:
        """The LLM-written contexts of a document's chunks, by chunk text
        (re-processing reuses them for unchanged chunks)."""
        with self.db_client() as session:
            rows = session.execute(
                select(DataChunk.chunk_text, DataChunk.chunk_context)
                .where(DataChunk.document_id == document_id,
                       DataChunk.chunk_context.is_not(None))
            ).all()
        return {row.chunk_text: row.chunk_context for row in rows}

    def get_sample_chunk_ids(self, project_id: int,
                             document_ids: Optional[Sequence[int]] = None,
                             min_chars: int = 0) -> List[Tuple[int, int]]:
        """``(chunk_id, document_id)`` of a project's chunks in indexed
        documents (optionally only ``document_ids``) with at least
        ``min_chars`` characters, in id order: the population evaluation
        questions are sampled from."""
        query = (select(DataChunk.chunk_id, DataChunk.document_id)
                 .join(Document, Document.document_id == DataChunk.document_id)
                 .where(DataChunk.project_id == project_id,
                        Document.status == DocumentStatusEnum.INDEXED.value)
                 .order_by(DataChunk.chunk_id))
        if document_ids:
            query = query.where(DataChunk.document_id.in_(list(document_ids)))
        if min_chars > 0:
            query = query.where(func.length(DataChunk.chunk_text) >= min_chars)
        with self.db_client() as session:
            return [(int(row.chunk_id), int(row.document_id))
                    for row in session.execute(query).all()]

    def get_chunk_ids_by_document(self, document_id: int) -> List[int]:
        with self.db_client() as session:
            return list(session.execute(
                select(DataChunk.chunk_id).where(DataChunk.document_id == document_id)
                .order_by(DataChunk.chunk_index)
            ).scalars().all())

    def list_chunks(self, document_id: int, page: int = 1,
                          page_size: int = 50) -> Tuple[List[DataChunk], int]:
        """One page of a document's chunks in reading order, and the total count."""
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(DataChunk)
                .where(DataChunk.document_id == document_id)
            ).scalar_one()
            chunks = session.execute(
                select(DataChunk)
                .where(DataChunk.document_id == document_id)
                .order_by(DataChunk.chunk_index)
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(chunks), total

    def get_chunks(self, chunk_ids: List[int], project_id: Optional[int] = None,
                         project_ids: Optional[Sequence[int]] = None,
                         indexed_only: bool = False) -> List[DataChunk]:
        """Chunks by id (e.g. search hits), in the order of ``chunk_ids``;
        ids that do not exist (or are in another project) are left out, and
        with ``indexed_only`` those of documents not indexed (being
        processed, or interrupted: their vectors may still be there)."""
        if not chunk_ids:
            return []
        query = select(DataChunk).where(DataChunk.chunk_id.in_(chunk_ids))
        if indexed_only:
            query = query.join(Document, Document.document_id == DataChunk.document_id) \
                .where(Document.status == DocumentStatusEnum.INDEXED.value)
        if project_id is not None:
            query = query.where(DataChunk.project_id == project_id)
        if project_ids is not None:
            query = query.where(DataChunk.project_id.in_(list(project_ids)))
        with self.db_client() as session:
            found = {c.chunk_id: c for c in session.execute(query).scalars().all()}
        return [found[i] for i in chunk_ids if i in found]

    def get_chunk_windows(self, windows: Iterable[Tuple[int, int, int]]
                                ) -> Dict[Tuple[int, int], DataChunk]:
        """Chunks in ``(document_id, first chunk_index, last chunk_index)``
        ranges, keyed by ``(document_id, chunk_index)``. One query."""
        conditions = [and_(DataChunk.document_id == document_id,
                           DataChunk.chunk_index.between(first, last))
                      for document_id, first, last in windows]
        if not conditions:
            return {}
        with self.db_client() as session:
            chunks = session.execute(select(DataChunk).where(or_(*conditions))).scalars().all()
        return {(c.document_id, c.chunk_index): c for c in chunks}

    # ------------------------- parent chunks (small-to-big) -------------------------

    def has_parents(self, project_ids: Sequence[int]) -> bool:
        """Whether any document of these projects has parent chunks."""
        if not project_ids:
            return False
        with self.db_client() as session:
            return bool(session.execute(
                select(select(ParentChunk.parent_id)
                       .where(ParentChunk.project_id.in_(list(project_ids)))
                       .exists())
            ).scalar())

    def get_parents(self, parent_ids: Iterable[int]) -> Dict[int, ParentChunk]:
        """Parent chunks by id."""
        parent_ids = sorted(set(parent_ids))
        if not parent_ids:
            return {}
        with self.db_client() as session:
            parents = session.execute(
                select(ParentChunk).where(ParentChunk.parent_id.in_(parent_ids))
            ).scalars().all()
        return {p.parent_id: p for p in parents}

    def list_parents(self, document_id: int, page: int = 1,
                           page_size: int = 50) -> Tuple[List[ParentChunk], int]:
        """One page of a document's parent chunks in reading order, and the total count."""
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(ParentChunk)
                .where(ParentChunk.document_id == document_id)
            ).scalar_one()
            parents = session.execute(
                select(ParentChunk)
                .where(ParentChunk.document_id == document_id)
                .order_by(ParentChunk.parent_index)
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(parents), total
