from qdrant_client import models, QdrantClient
from ..VectorDBInterface import VectorDBInterface
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional


class QdrantDBProvider(VectorDBInterface):
    """Qdrant: embedded on-disk mode (``db_path``) or a server / Qdrant Cloud (``url``).

    Qdrant point ids must be unsigned ints or UUIDs, so other ids are mapped
    to a deterministic UUID. The original id is kept in the payload under
    ``RECORD_ID_KEY`` and returned as the result id (the key is stripped
    from the returned payload).
    """

    RECORD_ID_KEY = "_record_id"

    def __init__(self, distance_method: str, db_path: Optional[str] = None,
                       url: Optional[str] = None, api_key: Optional[str] = None):
        super().__init__(distance_method)

        if not db_path and not url:
            raise ValueError("Qdrant needs either db_path or url.")

        self.client = None
        self.db_path = db_path
        self.url = url
        self.api_key = api_key

        self.qdrant_distance = {
            DistanceMethodEnums.COSINE: models.Distance.COSINE,
            DistanceMethodEnums.DOT: models.Distance.DOT,
        }[self.distance_method]

    def connect(self):
        if self.url:
            self.client = QdrantClient(url=self.url, api_key=self.api_key)
        else:
            self.client = QdrantClient(path=self.db_path)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    @staticmethod
    def _point_id(record_id):
        # Qdrant only accepts unsigned integers or UUIDs as point ids.
        if isinstance(record_id, int):
            return record_id
        record_id = str(record_id)
        if record_id.isdigit():
            return int(record_id)
        return VectorDBInterface._to_uuid(record_id)

    def is_collection_existed(self, collection_name: str) -> bool:
        return self.client.collection_exists(collection_name=collection_name)

    def list_all_collections(self) -> List[str]:
        return [c.name for c in self.client.get_collections().collections]

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        info = self.client.get_collection(collection_name=collection_name)
        return {
            "name": collection_name,
            "record_count": info.points_count,
            "details": info.model_dump(mode="json"),
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            return self.client.delete_collection(collection_name=collection_name)
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name=collection_name)

        if self.is_collection_existed(collection_name):
            return False

        self.client.create_collection(
            collection_name=collection_name,
            vectors_config=models.VectorParams(
                size=embedding_size,
                distance=self.qdrant_distance,
            ),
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

        for i in range(0, len(records), batch_size):
            points = [
                models.PointStruct(
                    id=self._point_id(ids[x]),
                    vector=vectors[x],
                    payload={**records[x], self.RECORD_ID_KEY: ids[x]},
                )
                for x in range(i, min(i + batch_size, len(records)))
            ]

            try:
                self.client.upsert(collection_name=collection_name, points=points)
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

        results = self.client.query_points(
            collection_name=collection_name,
            query=vector,
            limit=limit,
            with_payload=True,
        )

        output = []
        for point in results.points:
            payload = dict(point.payload or {})
            # Points written before RECORD_ID_KEY existed fall back to the Qdrant id.
            record_id = payload.pop(self.RECORD_ID_KEY, point.id)
            output.append(self._result(record_id, point.score, payload))
        return output
