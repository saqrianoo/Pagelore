import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from pgvector import Vector
from pgvector.psycopg import register_vector
from ..VectorDBInterface import VectorDBInterface
from ..VectorDBEnums import DistanceMethodEnums
from typing import List, Optional


class PGVectorDBProvider(VectorDBInterface):
    """PostgreSQL + pgvector. Each collection is a table named
    ``<TABLE_PREFIX><collection_name>`` with columns (id, embedding, payload)."""

    TABLE_PREFIX = "vectordb_"
    # pgvector's HNSW index supports up to 2000 dimensions for `vector`.
    MAX_INDEXED_DIMENSIONS = 2000

    def __init__(self, distance_method: str, url: str):
        super().__init__(distance_method)

        if not url:
            raise ValueError("pgvector needs a Postgres connection URL (VECTOR_DB_URL).")

        self.client = None
        self.url = url

        if self.distance_method == DistanceMethodEnums.COSINE:
            self.operator, self.index_ops = "<=>", "vector_cosine_ops"
        else:
            self.operator, self.index_ops = "<#>", "vector_ip_ops"

    def connect(self):
        self.client = psycopg.connect(self.url, autocommit=True)
        self.client.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(self.client)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _table(self, collection_name: str) -> sql.Identifier:
        return sql.Identifier(f"{self.TABLE_PREFIX}{collection_name}")

    def is_collection_existed(self, collection_name: str) -> bool:
        row = self.client.execute(
            "SELECT to_regclass(%s) IS NOT NULL",
            (sql.Identifier(f"{self.TABLE_PREFIX}{collection_name}").as_string(self.client),),
        ).fetchone()
        return bool(row[0])

    def list_all_collections(self) -> List[str]:
        rows = self.client.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = current_schema() AND starts_with(table_name, %s)
            ORDER BY table_name
            """,
            (self.TABLE_PREFIX,),
        ).fetchall()
        return [r[0][len(self.TABLE_PREFIX):] for r in rows]

    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        if not self.is_collection_existed(collection_name):
            return None

        table = self._table(collection_name)
        count = self.client.execute(
            sql.SQL("SELECT count(*) FROM {}").format(table)
        ).fetchone()[0]
        # atttypmod holds the dimension of a vector(n) column.
        dimension = self.client.execute(
            """
            SELECT atttypmod FROM pg_attribute
            WHERE attrelid = to_regclass(%s) AND attname = 'embedding'
            """,
            (table.as_string(self.client),),
        ).fetchone()[0]

        return {
            "name": collection_name,
            "record_count": count,
            "details": {
                "table": f"{self.TABLE_PREFIX}{collection_name}",
                "embedding_size": dimension,
            },
        }

    def delete_collection(self, collection_name: str) -> bool:
        if self.is_collection_existed(collection_name):
            self.client.execute(
                sql.SQL("DROP TABLE {}").format(self._table(collection_name))
            )
            return True
        return False

    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        if do_reset:
            self.delete_collection(collection_name)

        if self.is_collection_existed(collection_name):
            return False

        table = self._table(collection_name)
        with self.client.transaction():
            self.client.execute(
                sql.SQL(
                    "CREATE TABLE {} (id TEXT PRIMARY KEY, embedding vector({}) NOT NULL, payload JSONB)"
                ).format(table, sql.Literal(int(embedding_size)))
            )

            if embedding_size <= self.MAX_INDEXED_DIMENSIONS:
                self.client.execute(
                    sql.SQL("CREATE INDEX ON {} USING hnsw (embedding {})").format(
                        table, sql.SQL(self.index_ops)
                    )
                )
            else:
                self.logger.warning(
                    f"Embedding size {embedding_size} > {self.MAX_INDEXED_DIMENSIONS}: "
                    "no HNSW index created, searches will be exact (sequential scan)."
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
        query = sql.SQL(
            """
            INSERT INTO {} (id, embedding, payload) VALUES (%s, %s, %s)
            ON CONFLICT (id) DO UPDATE
            SET embedding = EXCLUDED.embedding, payload = EXCLUDED.payload
            """
        ).format(self._table(collection_name))

        for i in range(0, len(records), batch_size):
            rows = [
                (ids[x], Vector(list(vectors[x])), Jsonb(records[x]))
                for x in range(i, min(i + batch_size, len(records)))
            ]
            try:
                with self.client.transaction(), self.client.cursor() as cur:
                    cur.executemany(query, rows)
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

        rows = self.client.execute(
            sql.SQL(
                "SELECT id, embedding {op} %s AS distance, payload FROM {table} "
                "ORDER BY embedding {op} %s LIMIT %s"
            ).format(op=sql.SQL(self.operator), table=self._table(collection_name)),
            (Vector(list(vector)), Vector(list(vector)), limit),
        ).fetchall()

        # pgvector: <=> is cosine distance (1 - cos_sim), <#> is negative dot product.
        if self.distance_method == DistanceMethodEnums.COSINE:
            return [self._result(r[0], 1.0 - r[1], r[2]) for r in rows]
        return [self._result(r[0], -r[1], r[2]) for r in rows]
