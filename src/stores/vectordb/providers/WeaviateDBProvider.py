import weaviate
from weaviate.classes.config import Configure, Property, DataType, Tokenization, VectorDistances
from weaviate.classes.data import DataObject
from weaviate.classes.query import Filter, MetadataQuery
from urllib.parse import urlparse
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json
import re


class WeaviateDBProvider(VectorDBInterface):
    """Weaviate: self-hosted (``url``, defaults to localhost) or Weaviate Cloud
    (``url`` + ``api_key``).

    Weaviate collection names must start with an uppercase letter, so names
    are normalized (``my_docs`` -> ``My_docs``). Object ids must be UUIDs, so
    the original record id is kept in a ``record_id`` property. The
    filterable fields are filterable TEXT properties matched as whole values.
    """

    DELETE_BATCH_SIZE = 1000

    def __init__(self, distance_method: str, url: Optional[str] = None,
                       api_key: Optional[str] = None):
        super().__init__(distance_method)

        self.client = None
        self.url = url
        self.api_key = api_key

        self.weaviate_distance = {
            DistanceMethodEnums.COSINE: VectorDistances.COSINE,
            DistanceMethodEnums.DOT: VectorDistances.DOT,
        }[self.distance_method]

    def connect(self):
        if self.url and self.api_key:
            self.client = weaviate.connect_to_weaviate_cloud(
                cluster_url=self.url,
                auth_credentials=self.api_key,
            )
        elif self.url:
            parsed = urlparse(self.url)
            self.client = weaviate.connect_to_local(
                host=parsed.hostname or "localhost",
                port=parsed.port or 8080,
            )
        else:
            self.client = weaviate.connect_to_local()

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    @staticmethod
    def _class_name(collection_name: str) -> str:
        name = re.sub(r"[^0-9A-Za-z_]", "_", collection_name)
        return name[:1].upper() + name[1:]

    def _collection(self, collection_name: str):
        return self.client.collections.get(self._class_name(collection_name))

    def _filter(self, filters: Optional[Filters]):
        conditions = [
            Filter.by_property(field).contains_any(values)
            for field, values in self._normalize_filters(filters).items()
        ]
        if not conditions:
            return None
        return conditions[0] if len(conditions) == 1 else Filter.all_of(conditions)

    def _delete_where(self, collection_name: str, where):
        # delete_many removes at most QUERY_MAXIMUM_RESULTS (10k by default)
        # objects per call, so repeat until nothing more matches.
        collection = self._collection(collection_name)
        while True:
            result = collection.data.delete_many(where=where)
            if result.failed:
                raise RuntimeError(f"Weaviate failed to delete {result.failed} objects.")
            if result.matches == 0 or result.successful == 0:
                return

    def is_collection_existed(self, collection_name: str) -> bool:
        return self.client.collections.exists(self._class_name(collection_name))

    def list_all_collections(self) -> List[str]:
        return list(self.client.collections.list_all(simple=True).keys())

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        collection = self._collection(collection_name)
        count = collection.aggregate.over_all(total_count=True).total_count
        return {
            "name": self._class_name(collection_name),
            "record_count": count,
            "details": collection.config.get().to_dict(),
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.collections.delete(self._class_name(collection_name))
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        # Dimension is inferred from the first insert.
        self.client.collections.create(
            name=self._class_name(collection_name),
            properties=[
                Property(name="record_id", data_type=DataType.TEXT),
                Property(name="payload", data_type=DataType.TEXT,
                         index_searchable=False, index_filterable=False),
                *[
                    Property(name=field, data_type=DataType.TEXT,
                             tokenization=Tokenization.FIELD,
                             index_filterable=True, index_searchable=False)
                    for field in self.FILTERABLE_FIELDS
                ],
            ],
            vector_config=Configure.Vectors.self_provided(
                vector_index_config=Configure.VectorIndex.hnsw(
                    distance_metric=self.weaviate_distance,
                ),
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
        records = self._normalize_records(records)
        collection = self._collection(collection_name)

        for i in range(0, len(records), batch_size):
            objects = [
                DataObject(
                    uuid=self._to_uuid(ids[x]),
                    vector=list(vectors[x]),
                    properties={
                        "record_id": ids[x],
                        "payload": json.dumps(records[x], default=str, ensure_ascii=False),
                        **{f: v for f, v in self._filter_values(records[x]).items() if v is not None},
                    },
                )
                for x in range(i, min(i + batch_size, len(records)))
            ]
            try:
                result = collection.data.insert_many(objects)
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                return False

            if result.has_errors:
                self.logger.error(f"Error while inserting batch: {result.errors}")
                return False

        return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        uuids = [self._to_uuid(record_id) for record_id in record_ids]
        for batch in self._batches(uuids, self.DELETE_BATCH_SIZE):
            self._delete_where(collection_name, Filter.by_id().contains_any(batch))
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self._delete_where(collection_name, self._filter(filters))
        return True

    @staticmethod
    def _object_vector(obj):
        """The self-provided vector of a returned object (named "default")."""
        vector = obj.vector
        if isinstance(vector, dict):
            vector = vector.get("default") or next(iter(vector.values()), None)
        return vector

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

        res = self._collection(collection_name).query.near_vector(
            near_vector=list(vector),
            limit=limit,
            filters=query_filter,
            return_metadata=MetadataQuery(distance=True),
            include_vector=with_vectors,
        )

        # Weaviate returns distances: cosine = 1 - cos_sim, dot = -dot.
        to_score = (
            (lambda d: 1.0 - d) if self.distance_method == DistanceMethodEnums.COSINE
            else (lambda d: -d)
        )

        return [
            self._result(
                obj.properties.get("record_id", obj.uuid),
                to_score(obj.metadata.distance),
                json.loads(obj.properties.get("payload") or "{}"),
                self._object_vector(obj) if with_vectors else None,
                with_vectors,
            )
            for obj in res.objects
        ]
