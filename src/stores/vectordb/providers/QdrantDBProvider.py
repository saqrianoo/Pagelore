from qdrant_client import models, QdrantClient
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from functools import wraps
from threading import RLock
from typing import List, Optional


class _OneCallAtATime:
    """Runs the calls of an embedded Qdrant client one after the other.

    Embedded Qdrant has no lock of its own, and a cosine search normalizes the
    stored vectors in place. When searches overlap, each one corrects the same
    rounding error, so the error grows with every round until the results are
    wrong. A search during an insert can also fail with a ValueError.
    """

    def __init__(self, client: QdrantClient):
        self._wrapped = client
        self._lock = RLock()

    def __getattr__(self, name):
        attribute = getattr(self._wrapped, name)
        if not callable(attribute):
            return attribute

        @wraps(attribute)
        def call(*args, **kwargs):
            with self._lock:
                return attribute(*args, **kwargs)
        return call


class QdrantDBProvider(VectorDBInterface):
    """Qdrant: embedded on-disk mode (``db_path``) or a server / Qdrant Cloud (``url``).

    Qdrant point ids must be unsigned ints or UUIDs, so other ids are mapped
    to a deterministic UUID. The original id is kept in the payload under
    ``RECORD_ID_KEY`` and returned as the result id (the key is stripped
    from the returned payload).
    """

    RECORD_ID_KEY = "_record_id"
    QUANTIZATION_BITS = {bits: models.TurboQuantBitSize(f"bits{bits}") for bits in (1, 2, 4, 8)}
    # Compressed search keeps this many times more candidates, then ranks them
    # again with the original vectors.
    OVERSAMPLING = 2.0

    def __init__(self, distance_method: str, db_path: Optional[str] = None,
                       url: Optional[str] = None, api_key: Optional[str] = None,
                       hnsw_ef: Optional[int] = None,
                       quantization_bits: Optional[int] = None):
        super().__init__(distance_method)

        if not db_path and not url:
            raise ValueError("Qdrant needs either db_path or url.")
        if hnsw_ef is not None and hnsw_ef <= 0:
            raise ValueError("QDRANT_HNSW_EF must be a positive integer.")
        if quantization_bits is not None and quantization_bits not in self.QUANTIZATION_BITS:
            raise ValueError("QDRANT_QUANTIZATION_BITS must be 1, 2, 4 or 8.")

        self.client = None
        self.db_path = db_path
        self.url = url
        self.api_key = api_key
        self.quantization_bits = quantization_bits
        self.search_params = None
        if hnsw_ef or quantization_bits:
            # Collections made without compression ignore the quantization part.
            self.search_params = models.SearchParams(
                hnsw_ef=hnsw_ef,
                quantization=models.QuantizationSearchParams(
                    rescore=True, oversampling=self.OVERSAMPLING,
                ) if quantization_bits else None,
            )

        self.qdrant_distance = {
            DistanceMethodEnums.COSINE: models.Distance.COSINE,
            DistanceMethodEnums.DOT: models.Distance.DOT,
        }[self.distance_method]

    def connect(self):
        if self.url:
            self.client = QdrantClient(url=self.url, api_key=self.api_key)
        else:
            self.client = _OneCallAtATime(QdrantClient(path=self.db_path))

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

    def _qdrant_filter(self, filters: Optional[Filters]) -> Optional[models.Filter]:
        conditions = [
            models.FieldCondition(key=field, match=models.MatchAny(any=values))
            for field, values in self._normalize_filters(filters).items()
        ]
        return models.Filter(must=conditions) if conditions else None

    def _compression(self) -> dict:
        """Compressed vectors in memory, the originals on disk for rescoring."""
        if not self.quantization_bits:
            return {}
        return {
            "on_disk": True,
            "quantization_config": models.TurboQuantization(
                turbo=models.TurboQuantQuantizationConfig(
                    bits=self.QUANTIZATION_BITS[self.quantization_bits], always_ram=True,
                ),
            ),
        }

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
                **self._compression(),
            ),
        )

        # Local mode filters without indexes (and warns if asked to create one).
        if self.url:
            for field in self.FILTERABLE_FIELDS:
                self.client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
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
        # Filterable fields are filtered on directly in the payload.
        records = self._normalize_records(records)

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

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        if record_ids:
            self.client.delete(
                collection_name=collection_name,
                points_selector=models.PointIdsList(
                    points=[self._point_id(record_id) for record_id in record_ids]
                ),
            )
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self.client.delete(
            collection_name=collection_name,
            points_selector=models.FilterSelector(filter=self._qdrant_filter(filters)),
        )
        return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        query_filter = self._qdrant_filter(filters)

        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Collection {collection_name} does not exist.")
            return None

        if not vector:
            self.logger.error("Empty query vector.")
            return None

        results = self.client.query_points(
            collection_name=collection_name,
            query=vector,
            query_filter=query_filter,
            search_params=self.search_params,
            limit=limit,
            with_payload=True,
            with_vectors=with_vectors,
        )

        output = []
        for point in results.points:
            payload = dict(point.payload or {})
            # Points written before RECORD_ID_KEY existed fall back to the Qdrant id.
            record_id = payload.pop(self.RECORD_ID_KEY, point.id)
            output.append(self._result(record_id, point.score, payload,
                                       point.vector if with_vectors else None, with_vectors))
        return output
