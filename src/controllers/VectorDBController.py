from typing import List, Optional

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from stores.vectordb.VectorDBInterface import Filters, VectorDBInterface


class VectorDBController(BaseController):
    """Async facade over the shared vector DB client created in the app lifespan.

    Provider clients are synchronous, so every call runs in Starlette's
    threadpool instead of blocking the event loop. The controller holds no
    state of its own, so it is cheap to create per request.
    """

    def __init__(self, vectordb_client: VectorDBInterface):
        super().__init__()
        self.vectordb_client = vectordb_client

    # ------------------------- collections -------------------------

    async def list_collections(self) -> List[str]:
        return await run_in_threadpool(self.vectordb_client.list_all_collections)

    async def collection_exists(self, collection_name: str) -> bool:
        return await run_in_threadpool(
            self.vectordb_client.is_collection_existed, collection_name
        )

    async def get_collection_info(self, collection_name: str) -> Optional[dict]:
        return await run_in_threadpool(
            self.vectordb_client.get_collection_info, collection_name
        )

    async def create_collection(self, collection_name: str, embedding_size: int,
                                      do_reset: bool = False) -> bool:
        if embedding_size <= 0:
            raise ValueError("embedding_size must be a positive integer.")

        return await run_in_threadpool(
            self.vectordb_client.create_collection,
            collection_name=collection_name,
            embedding_size=embedding_size,
            do_reset=do_reset,
        )

    async def delete_collection(self, collection_name: str) -> bool:
        return await run_in_threadpool(
            self.vectordb_client.delete_collection, collection_name
        )

    # ------------------------- records -------------------------

    async def insert_record(self, collection_name: str, payload: dict, vector: list,
                                  record_id: Optional[str] = None) -> bool:
        return await run_in_threadpool(
            self.vectordb_client.insert_one,
            collection_name=collection_name,
            payload=payload,
            vector=vector,
            record_id=record_id,
        )

    async def insert_records(self, collection_name: str, records: List[dict],
                                   vectors: list, record_ids: Optional[list] = None,
                                   batch_size: int = 50) -> bool:
        """Upsert records with their vectors. Ids come from ``record_ids``,
        else each record's ``chunk_id``, else a random UUID."""
        return await run_in_threadpool(
            self.vectordb_client.insert_many,
            collection_name=collection_name,
            records=records,
            vectors=vectors,
            record_ids=record_ids,
            batch_size=batch_size,
        )

    async def delete_records(self, collection_name: str,
                                   record_ids: Optional[list] = None,
                                   filters: Optional[Filters] = None) -> bool:
        """Delete by ids or by filters (exactly one). Returns False if the
        collection does not exist."""
        if (record_ids is None) == (not filters):
            raise ValueError("Give exactly one of record_ids or filters.")

        if record_ids is not None:
            return await run_in_threadpool(
                self.vectordb_client.delete_by_ids,
                collection_name=collection_name,
                record_ids=[str(record_id) for record_id in record_ids],
            )
        return await run_in_threadpool(
            self.vectordb_client.delete_by_filter,
            collection_name=collection_name,
            filters=filters,
        )

    async def search(self, collection_name: str, vector: list,
                           limit: int = 5,
                           filters: Optional[Filters] = None) -> Optional[List[dict]]:
        """Return ``[{"id", "score", "payload"}]`` best match first among the
        records matching ``filters``, or None if the collection does not exist."""
        if limit <= 0:
            raise ValueError("limit must be a positive integer.")

        return await run_in_threadpool(
            self.vectordb_client.search_by_vector,
            collection_name=collection_name,
            vector=vector,
            limit=limit,
            filters=filters,
        )
