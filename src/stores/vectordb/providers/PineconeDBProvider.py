from pinecone import Pinecone, ServerlessSpec
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json
import re


class PineconeDBProvider(VectorDBInterface):
    """Pinecone (managed, serverless). Each collection is a Pinecone index.

    Index names may only contain lowercase letters, digits and '-', so
    collection names are normalized (``My_Docs`` -> ``my-docs``). The payload
    is stored as a JSON string in metadata (Pinecone caps metadata at 40KB
    per record); the filterable fields are stored as their own metadata keys.
    """

    PAYLOAD_KEY = "payload"
    # Pinecone accepts at most 1000 ids per delete call.
    DELETE_BATCH_SIZE = 1000

    def __init__(self, distance_method: str, api_key: str,
                       cloud: str = "aws", region: str = "us-east-1"):
        super().__init__(distance_method)

        if not api_key:
            raise ValueError("Pinecone needs an api_key (VECTOR_DB_API_KEY).")

        self.client = None
        self.api_key = api_key
        self.cloud = cloud
        self.region = region

        self.pinecone_metric = {
            DistanceMethodEnums.COSINE: "cosine",
            DistanceMethodEnums.DOT: "dotproduct",
        }[self.distance_method]

    def connect(self):
        self.client = Pinecone(api_key=self.api_key)

    def disconnect(self):
        self.client = None

    @staticmethod
    def _index_name(collection_name: str) -> str:
        return re.sub(r"[^a-z0-9-]", "-", collection_name.lower())

    def _index(self, collection_name: str):
        return self.client.Index(name=self._index_name(collection_name))

    def _filter(self, filters: Optional[Filters]) -> Optional[dict]:
        # Top-level keys are ANDed by Pinecone.
        normalized = self._normalize_filters(filters)
        return {field: {"$in": values} for field, values in normalized.items()} or None

    def is_collection_existed(self, collection_name: str) -> bool:
        return self.client.has_index(self._index_name(collection_name))

    def list_all_collections(self) -> List[str]:
        return list(self.client.list_indexes().names())

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        name = self._index_name(collection_name)
        description = self.client.describe_index(name)
        stats = self._index(collection_name).describe_index_stats()
        return {
            "name": name,
            "record_count": stats.total_vector_count,
            "details": description.to_dict(),
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.delete_index(self._index_name(collection_name))
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        # Blocks until the index is ready.
        self.client.create_index(
            name=self._index_name(collection_name),
            dimension=embedding_size,
            metric=self.pinecone_metric,
            spec=ServerlessSpec(cloud=self.cloud, region=self.region),
        )
        return True

    def insert_one(self, collection_name: str, payload: dict, vector: list,
                         record_id: Optional[str] = None) -> bool:
        return self.insert_many(
            collection_name=collection_name,
            records=[payload],
            vectors=[vector],
            record_ids=[record_id if record_id is not None else self._new_record_id()],
        )

    def insert_many(self, collection_name: str, records: List[dict],
                          vectors: list, record_ids: Optional[list] = None,
                          batch_size: int = 50) -> bool:
        self._validate_batch(records, vectors)

        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Can not insert into non-existent collection: {collection_name}")
            return False

        ids = self._resolve_record_ids(records, record_ids)
        records = self._normalize_records(records)
        index = self._index(collection_name)

        for i in range(0, len(records), batch_size):
            batch = [
                {
                    "id": ids[x],
                    "values": list(vectors[x]),
                    "metadata": {
                        **{f: v for f, v in self._filter_values(records[x]).items() if v is not None},
                        self.PAYLOAD_KEY: json.dumps(records[x], default=str, ensure_ascii=False),
                    },
                }
                for x in range(i, min(i + batch_size, len(records)))
            ]
            try:
                index.upsert(vectors=batch)
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                return False

        return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        index = self._index(collection_name)
        for batch in self._batches([str(i) for i in record_ids], self.DELETE_BATCH_SIZE):
            index.delete(ids=batch)
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self._index(collection_name).delete(filter=self._filter(filters))
        return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        query_filter = self._filter(filters)

        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Collection {collection_name} does not exist.")
            return None

        if not vector:
            self.logger.error("Empty query vector.")
            return None

        res = self._index(collection_name).query(
            vector=list(vector),
            top_k=limit,
            filter=query_filter,
            include_metadata=True,
            include_values=with_vectors,
        )

        # Pinecone scores are already similarities (higher is better).
        return [
            self._result(
                match.id,
                match.score,
                json.loads((match.metadata or {}).get(self.PAYLOAD_KEY, "{}")),
                (match.values or None) if with_vectors else None,
                with_vectors,
            )
            for match in res.matches
        ]
