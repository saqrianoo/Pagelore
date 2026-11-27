import lancedb
import pyarrow as pa
from ..VectorDBInterface import VectorDBInterface, Filters
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional
import json


class LanceDBProvider(VectorDBInterface):
    """LanceDB: embedded on-disk (``uri`` is a folder path) or LanceDB Cloud
    (``uri`` = ``db://...`` + ``api_key``). Payloads are stored as JSON strings;
    the filterable fields are stored next to them as nullable string columns."""

    # Keeps generated ``id IN (...)`` delete expressions to a reasonable size.
    DELETE_BATCH_SIZE = 1000

    def __init__(self, distance_method: str, uri: str, api_key: Optional[str] = None):
        super().__init__(distance_method)

        if not uri:
            raise ValueError("LanceDB needs a uri (a folder path or db://...).")

        self.client = None
        self.uri = uri
        self.api_key = api_key

        self.lance_distance = {
            DistanceMethodEnums.COSINE: "cosine",
            DistanceMethodEnums.DOT: "dot",
        }[self.distance_method]

    def connect(self):
        if self.api_key:
            self.client = lancedb.connect(self.uri, api_key=self.api_key)
        else:
            self.client = lancedb.connect(self.uri)

    def disconnect(self):
        self.client = None

    @staticmethod
    def _in_clause(column: str, values: List[str]) -> str:
        quoted = ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)
        return f"{column} IN ({quoted})"

    def _where(self, filters: Optional[Filters]) -> Optional[str]:
        clauses = [
            self._in_clause(field, values)
            for field, values in self._normalize_filters(filters).items()
        ]
        return " AND ".join(clauses) if clauses else None

    def is_collection_existed(self, collection_name: str) -> bool:
        return collection_name in self.list_all_collections()

    def list_all_collections(self) -> List[str]:
        names, page_token = [], None
        while True:
            listing = self.client.list_tables(page_token=page_token)
            names.extend(listing.tables)
            page_token = listing.page_token
            if not page_token:
                return names

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        table = self.client.open_table(collection_name)
        return {
            "name": collection_name,
            "record_count": table.count_rows(),
            "details": {
                "schema": str(table.schema),
                "version": table.version,
            },
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.drop_table(collection_name)
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        schema = pa.schema([
            pa.field("id", pa.string(), nullable=False),
            pa.field("vector", pa.list_(pa.float32(), int(embedding_size))),
            pa.field("payload", pa.string()),
            *[pa.field(field, pa.string(), nullable=True) for field in self.FILTERABLE_FIELDS],
        ])
        self.client.create_table(collection_name, schema=schema)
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
        table = self.client.open_table(collection_name)

        for i in range(0, len(records), batch_size):
            rows = [
                {
                    "id": ids[x],
                    "vector": [float(v) for v in vectors[x]],
                    "payload": json.dumps(records[x], default=str, ensure_ascii=False),
                    **self._filter_values(records[x]),
                }
                for x in range(i, min(i + batch_size, len(records)))
            ]
            try:
                (
                    table.merge_insert("id")
                    .when_matched_update_all()
                    .when_not_matched_insert_all()
                    .execute(rows)
                )
            except Exception as e:
                self.logger.error(f"Error while inserting batch: {e}")
                return False

        return True

    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        if not self.is_collection_existed(collection_name):
            return False

        table = self.client.open_table(collection_name)
        for batch in self._batches([str(i) for i in record_ids], self.DELETE_BATCH_SIZE):
            table.delete(self._in_clause("id", batch))
        return True

    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        self._require_filters(filters)
        if not self.is_collection_existed(collection_name):
            return False

        self.client.open_table(collection_name).delete(self._where(filters))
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

        query = (
            self.client.open_table(collection_name)
            .search([float(v) for v in vector])
            .distance_type(self.lance_distance)
            .select(["id", "payload"] + (["vector"] if with_vectors else []))
            .limit(limit)
        )
        if where:
            # Pre-filter: search only the matching rows, so the top-k never shrinks.
            query = query.where(where, prefilter=True)
        rows = query.to_list()

        # LanceDB returns distances: cosine = 1 - cos_sim, dot = 1 - dot.
        return [
            self._result(row["id"], 1.0 - row["_distance"], json.loads(row["payload"] or "{}"),
                         row.get("vector"), with_vectors)
            for row in rows
        ]
