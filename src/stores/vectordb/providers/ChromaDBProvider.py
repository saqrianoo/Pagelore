import chromadb
from urllib.parse import urlparse
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json


class ChromaDBProvider(VectorDBInterface):
    """ChromaDB: embedded persistent mode (``db_path``) or a Chroma server (``url``).

    Chroma metadata must be flat, so the payload is stored as a JSON string;
    the filterable fields are stored next to it as their own metadata keys.
    """

    # Chroma caps the number of records per delete/get call.
    DELETE_BATCH_SIZE = 1000

    PAYLOAD_KEY = "payload"

    def __init__(self, distance_method: str, db_path: Optional[str] = None,
                       url: Optional[str] = None, api_key: Optional[str] = None):
        super().__init__(distance_method)

        if not db_path and not url:
            raise ValueError("Chroma needs either db_path or url.")

        self.client = None
        self.db_path = db_path
        self.url = url
        self.api_key = api_key

        self.chroma_space = {
            DistanceMethodEnums.COSINE: "cosine",
            DistanceMethodEnums.DOT: "ip",
        }[self.distance_method]

    def connect(self):
        if self.url:
            parsed = urlparse(self.url)
            ssl = parsed.scheme == "https"
            self.client = chromadb.HttpClient(
                host=parsed.hostname,
                port=parsed.port or (443 if ssl else 8000),
                ssl=ssl,
                headers={"x-chroma-token": self.api_key} if self.api_key else None,
            )
        else:
            self.client = chromadb.PersistentClient(path=self.db_path)

    def disconnect(self):
        self.client = None

    def _get(self, collection_name: str):
        # embedding_function=None: vectors are always supplied by the caller.
        return self.client.get_collection(name=collection_name, embedding_function=None)

    def _where(self, filters: Optional[Filters]) -> Optional[dict]:
        clauses = [
            {field: {"$in": values}}
            for field, values in self._normalize_filters(filters).items()
        ]
        if not clauses:
            return None
        return clauses[0] if len(clauses) == 1 else {"$and": clauses}

    def _metadata(self, record: dict) -> dict:
        metadata = {
            field: value for field, value in self._filter_values(record).items()
            if value is not None
        }
        metadata[self.PAYLOAD_KEY] = json.dumps(record, default=str, ensure_ascii=False)
        return metadata

    def is_collection_existed(self, collection_name: str) -> bool:
        return collection_name in self.list_all_collections()

    def list_all_collections(self) -> List[str]:
        return [c.name for c in self.client.list_collections()]

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        collection = self._get(collection_name)
        return {
            "name": collection_name,
            "record_count": collection.count(),
            "details": {
                "id": str(collection.id),
                "metadata": collection.metadata,
                "configuration": collection.configuration_json,
            },
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.delete_collection(name=collection_name)
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        # Chroma infers the dimension from the first insert.
        self.client.create_collection(
            name=collection_name,
            embedding_function=None,
            configuration={"hnsw": {"space": self.chroma_space}},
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
        collection = self._get(collection_name)

        for i in range(0, len(records), batch_size):
            end = i + batch_size
            try:
                collection.upsert(
                    ids=ids[i:end],
                    embeddings=[list(v) for v in vectors[i:end]],
                    metadatas=[self._metadata(r) for r in records[i:end]],
                )
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                return False

        return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        collection = self._get(collection_name)
        for batch in self._batches([str(i) for i in record_ids], self.DELETE_BATCH_SIZE):
            collection.delete(ids=batch)
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self._get(collection_name).delete(where=self._where(filters))
        return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        where = self._where(filters)

        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Collection {collection_name} does not exist.")
            return None

        if not vector:
            self.logger.error("Empty query vector.")
            return None

        res = self._get(collection_name).query(
            query_embeddings=[list(vector)],
            n_results=limit,
            where=where,
            include=["metadatas", "distances"] + (["embeddings"] if with_vectors else []),
        )
        embeddings = res["embeddings"][0] if with_vectors else [None] * len(res["ids"][0])

        # Chroma returns distances: cosine = 1 - cos_sim, ip = 1 - dot.
        return [
            self._result(
                record_id,
                1.0 - distance,
                json.loads((metadata or {}).get(self.PAYLOAD_KEY, "{}")),
                embedding,
                with_vectors,
            )
            for record_id, distance, metadata, embedding in zip(
                res["ids"][0], res["distances"][0], res["metadatas"][0], embeddings
            )
        ]
