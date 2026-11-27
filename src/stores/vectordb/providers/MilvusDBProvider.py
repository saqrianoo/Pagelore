from pymilvus import MilvusClient, DataType
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json


class MilvusDBProvider(VectorDBInterface):
    """Milvus: Milvus Lite (a local ``*.db`` file) or a Milvus server / Zilliz
    Cloud (``http(s)://...`` uri + optional token).

    The filterable fields are VARCHAR columns with an inverted index; a
    record without one stores an empty string.
    """

    MAX_ID_LENGTH = 512

    def __init__(self, distance_method: str, uri: str, token: Optional[str] = None):
        super().__init__(distance_method)

        if not uri:
            raise ValueError("Milvus needs a uri (a local .db file path or a server URL).")

        self.client = None
        self.uri = uri
        self.token = token

        self.milvus_metric = {
            DistanceMethodEnums.COSINE: "COSINE",
            DistanceMethodEnums.DOT: "IP",
        }[self.distance_method]

    def connect(self):
        kwargs = {"uri": self.uri}
        if self.token:
            kwargs["token"] = self.token
        self.client = MilvusClient(**kwargs)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    @staticmethod
    def _in_expr(field: str, values: List[str]) -> str:
        # JSON string literals are valid Milvus string literals (quotes and
        # backslashes escaped). Milvus Lite does not support filter templating.
        return f"{field} in {json.dumps(values, ensure_ascii=False)}"

    def _filter_expr(self, filters: Optional[Filters]) -> str:
        return " and ".join(
            self._in_expr(field, values)
            for field, values in self._normalize_filters(filters).items()
        )

    def is_collection_existed(self, collection_name: str) -> bool:
        return self.client.has_collection(collection_name=collection_name)

    def list_all_collections(self) -> List[str]:
        return list(self.client.list_collections())

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        stats = self.client.get_collection_stats(collection_name=collection_name)
        details = self.client.describe_collection(collection_name=collection_name)
        return {
            "name": collection_name,
            "record_count": int(stats.get("row_count", 0)),
            "details": details,
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.drop_collection(collection_name=collection_name)
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(field_name="id", datatype=DataType.VARCHAR,
                         is_primary=True, max_length=self.MAX_ID_LENGTH)
        schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR,
                         dim=embedding_size)
        schema.add_field(field_name="payload", datatype=DataType.JSON)
        for field in self.FILTERABLE_FIELDS:
            schema.add_field(field_name=field, datatype=DataType.VARCHAR,
                             max_length=self.MAX_FILTER_VALUE_LENGTH)

        index_params = self.client.prepare_index_params()
        index_params.add_index(field_name="vector", index_type="AUTOINDEX",
                               metric_type=self.milvus_metric)
        for field in self.FILTERABLE_FIELDS:
            index_params.add_index(field_name=field, index_type="INVERTED")

        self.client.create_collection(
            collection_name=collection_name,
            schema=schema,
            index_params=index_params,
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

        for i in range(0, len(records), batch_size):
            rows = [
                {
                    "id": ids[x],
                    "vector": list(vectors[x]),
                    "payload": records[x],
                    **{field: value or "" for field, value in self._filter_values(records[x]).items()},
                }
                for x in range(i, min(i + batch_size, len(records)))
            ]
            try:
                self.client.upsert(collection_name=collection_name, data=rows)
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                return False

        return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        if record_ids:
            self.client.delete(collection_name=collection_name,
                               ids=[str(record_id) for record_id in record_ids])
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self.client.delete(collection_name=collection_name, filter=self._filter_expr(filters))
        return True

    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        expr = self._filter_expr(filters)

        if not self.is_collection_existed(collection_name):
            self.logger.error(f"Collection {collection_name} does not exist.")
            return None

        if not vector:
            self.logger.error("Empty query vector.")
            return None

        res = self.client.search(
            collection_name=collection_name,
            data=[list(vector)],
            anns_field="vector",
            filter=expr,
            limit=limit,
            output_fields=["payload"] + (["vector"] if with_vectors else []),
        )

        # For COSINE and IP metrics Milvus' "distance" is already a similarity.
        return [
            self._result(hit["id"], hit["distance"], hit["entity"].get("payload"),
                         hit["entity"].get("vector"), with_vectors)
            for hit in res[0]
        ]
