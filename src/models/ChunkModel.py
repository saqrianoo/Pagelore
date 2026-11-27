from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import and_, delete, func, insert, or_, select

from .BaseDataModel import BaseDataModel
from .db_schemes import DataChunk


class ChunkModel(BaseDataModel):
    """Chunks of documents, as embedded. ``chunk_id`` is also the vector's
    id in the vector DB. Synchronous; controllers call it from the
    threadpool."""

    INSERT_BATCH_SIZE = 1000

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    def insert_many_chunks(self, project_id: int, document_id: int, chunks: List[dict],
                                 batch_size: int = INSERT_BATCH_SIZE) -> List[int]:
        """Insert ``[{"chunk_index", "chunk_text", "chunk_metadata"}]`` in one
        transaction; returns the new ``chunk_id``s in the same order."""
        rows = [{
            "project_id": project_id,
            "document_id": document_id,
            "chunk_index": chunk["chunk_index"],
            "chunk_text": self.strip_nul(chunk["chunk_text"]),
            "chunk_metadata": self.strip_nul(chunk.get("chunk_metadata")),
        } for chunk in chunks]

        chunk_ids: List[int] = []
        with self.db_client() as session:
            with session.begin():
                for i in range(0, len(rows), batch_size):
                    chunk_ids.extend(session.execute(
                        insert(DataChunk).returning(DataChunk.chunk_id,
                                                    sort_by_parameter_order=True),
                        rows[i:i + batch_size],
                    ).scalars().all())
        return chunk_ids

    def delete_chunks_by_document(self, document_id: int) -> int:
        with self.db_client() as session:
            with session.begin():
                result = session.execute(
                    delete(DataChunk).where(DataChunk.document_id == document_id)
                )
        return result.rowcount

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
                         project_ids: Optional[Sequence[int]] = None) -> List[DataChunk]:
        """Chunks by id (e.g. search hits), in the order of ``chunk_ids``;
        ids that do not exist (or are in another project) are left out."""
        if not chunk_ids:
            return []
        query = select(DataChunk).where(DataChunk.chunk_id.in_(chunk_ids))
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
