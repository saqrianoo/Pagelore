from elasticsearch import Elasticsearch, helpers
from ..VectorDBInterface import VectorDBInterface
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional


class ElasticsearchDBProvider(VectorDBInterface):
    """Elasticsearch (8.x / 9.x) using ``dense_vector`` fields and kNN search.

    Index names must be lowercase, so collection names are lowercased.
    """

    def __init__(self, distance_method: str, url: str, api_key: Optional[str] = None):
        super().__init__(distance_method)

        if not url:
            raise ValueError("Elasticsearch needs a url (VECTOR_DB_URL).")

        self.client = None
        self.url = url
        self.api_key = api_key

        # max_inner_product (unlike dot_product) does not require unit-length vectors.
        self.es_similarity = {
            DistanceMethodEnums.COSINE: "cosine",
            DistanceMethodEnums.DOT: "max_inner_product",
        }[self.distance_method]

    def connect(self):
        if self.api_key:
            self.client = Elasticsearch(self.url, api_key=self.api_key)
        else:
            self.client = Elasticsearch(self.url)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    @staticmethod
    def _index_name(collection_name: str) -> str:
        return collection_name.lower()

    def _to_similarity(self, es_score: float) -> float:
        # Undo Elasticsearch's score transforms to get the raw similarity.
        if self.distance_method == DistanceMethodEnums.COSINE:
            return 2.0 * es_score - 1.0          # _score = (1 + cos) / 2
        if es_score < 1.0:
            return 1.0 - 1.0 / es_score          # dot < 0: _score = 1 / (1 - dot)
        return es_score - 1.0                    # dot >= 0: _score = dot + 1

    def is_collection_existed(self, collection_name: str) -> bool:
        return bool(self.client.indices.exists(index=self._index_name(collection_name)))

    def list_all_collections(self) -> List[str]:
        indices = self.client.cat.indices(format="json", h="index")
        return sorted(i["index"] for i in indices if not i["index"].startswith("."))

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        index = self._index_name(collection_name)
        count = self.client.count(index=index)["count"]
        mapping = self.client.indices.get_mapping(index=index).body
        return {
            "name": index,
            "record_count": count,
            "details": mapping.get(index, {}),
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.indices.delete(index=self._index_name(collection_name))
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        self.client.indices.create(
            index=self._index_name(collection_name),
            mappings={
                "properties": {
                    "vector": {
                        "type": "dense_vector",
                        "dims": int(embedding_size),
                        "index": True,
                        "similarity": self.es_similarity,
                    },
                    # Stored as-is, not indexed: any payload shape is accepted.
                    "payload": {"type": "object", "enabled": False},
                }
            },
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
        index = self._index_name(collection_name)

        actions = (
            {
                "_op_type": "index",
                "_index": index,
                "_id": ids[x],
                "_source": {"vector": list(vectors[x]), "payload": records[x]},
            }
            for x in range(len(records))
        )

        try:
            # refresh="wait_for" makes the records searchable before returning.
            helpers.bulk(self.client, actions, chunk_size=batch_size, refresh="wait_for")
        except Exception as e:
            self.logger.error(f"Error while inserting batch: {e}")
            return False

        return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5) -> Optional[List[dict]]:
        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Collection {collection_name} does not exist.")
            return None

        if not vector:
            self.logger.error("Empty query vector.")
            return None

        res = self.client.search(
            index=self._index_name(collection_name),
            knn={
                "field": "vector",
                "query_vector": list(vector),
                "k": limit,
                "num_candidates": max(100, limit * 10),
            },
            source=["payload"],
            size=limit,
        )

        return [
            self._result(hit["_id"], self._to_similarity(hit["_score"]),
                         hit["_source"].get("payload"))
            for hit in res["hits"]["hits"]
        ]
