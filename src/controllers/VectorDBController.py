from typing import List, Optional

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from stores.embeddings.EmbeddingInterface import EmbeddingError, EmbeddingInterface
from models import CollectionModel
from models.db_schemes import Collection
from stores.vectordb.VectorDBInterface import Filters, VectorDBInterface


class CollectionNotFoundError(LookupError):
    def __init__(self, collection_name: str):
        super().__init__(f"Collection '{collection_name}' does not exist.")


class UnregisteredCollectionError(Exception):
    """The collection exists in the vector DB but no embedding model was
    recorded for it (created before model binding, or outside the app)."""

    def __init__(self, collection_name: str):
        super().__init__(
            f"No embedding model is recorded for collection '{collection_name}', so its "
            "vectors can not be trusted to match the configured model. Recreate it "
            "(do_reset) and re-index its documents."
        )


class EmbeddingModelMismatchError(Exception):
    """The collection belongs to another model than the configured one."""

    def __init__(self, entry: Collection, embedder: EmbeddingInterface):
        super().__init__(
            f"Collection '{entry.collection_name}' was created for "
            f"{entry.embedding_provider} model '{entry.embedding_model}' "
            f"({entry.embedding_size}-d), but the app is configured with "
            f"{embedder.provider_name} model '{embedder.model_name}' "
            f"({embedder.get_dimension()}-d). Searching it with another model's vectors "
            "gives meaningless results: switch the EMBEDDING_* settings back, or "
            "recreate the collection and re-index its documents."
        )


class VectorSizeMismatchError(ValueError):
    pass


class VectorDBController(BaseController):
    """Async facade over the shared clients created in the app lifespan.

    Every collection is bound to one embedding model: the model (provider,
    name, vector size) is recorded in the metadata DB (CollectionModel) when the
    collection is created and checked on every insert and search. A
    collection created with an explicit ``embedding_size`` stores
    "external vectors" computed outside the app: it only accepts raw
    vectors of that size.

    Provider clients are synchronous, so each operation runs in Starlette's
    threadpool instead of blocking the event loop. The controller holds no
    state of its own, so it is cheap to create per request.
    """

    def __init__(self, vectordb_client: VectorDBInterface,
                       embedding_client: EmbeddingInterface,
                       collection_model: CollectionModel):
        super().__init__()
        self.vectordb_client = vectordb_client
        self.embedding_client = embedding_client
        self.collection_model = collection_model

    # ------------------------- collections -------------------------

    async def list_collections(self) -> List[str]:
        return await run_in_threadpool(self.vectordb_client.list_all_collections)

    async def collection_exists(self, collection_name: str) -> bool:
        return await run_in_threadpool(
            self.vectordb_client.is_collection_existed, collection_name
        )

    async def get_collection_info(self, collection_name: str) -> Optional[dict]:
        """The vector DB's info plus the recorded ``embedding`` model (None if
        unregistered), or None if the collection does not exist."""
        return await run_in_threadpool(self._get_collection_info, collection_name)

    async def create_collection(self, collection_name: str, do_reset: bool = False,
                                      embedding_size: Optional[int] = None
                                      ) -> Optional[Collection]:
        """Create a collection for the configured embedding model, or, with
        ``embedding_size``, for external vectors of that size. Returns its
        metadata record, or None if it already exists (and not ``do_reset``)."""
        if embedding_size is not None and embedding_size <= 0:
            raise ValueError("embedding_size must be a positive integer.")
        return await run_in_threadpool(
            self._create_collection, collection_name, do_reset, embedding_size
        )

    async def delete_collection(self, collection_name: str) -> bool:
        return await run_in_threadpool(self._delete_collection, collection_name)

    # ------------------------- records -------------------------

    async def insert_records(self, collection_name: str, records: List[dict],
                                   texts: Optional[List[Optional[str]]] = None,
                                   vectors: Optional[List[Optional[list]]] = None,
                                   record_ids: Optional[list] = None,
                                   batch_size: int = 50,
                                   embedding_texts: Optional[List[Optional[str]]] = None
                                   ) -> bool:
        """Upsert records. Each record gets its vector from ``vectors[i]``, or
        by embedding ``texts[i]`` with the collection's model (the text is
        then stored in ``payload["text"]``). ``embedding_texts[i]``, when
        given, is embedded instead of ``texts[i]`` (e.g. the text with a
        context header) while ``texts[i]`` is still what is stored. Ids come
        from ``record_ids``, else each record's ``chunk_id``, else a random UUID.

        Returns False if the vector DB rejected a batch."""
        return await run_in_threadpool(
            self._insert_records, collection_name, records, texts, vectors,
            record_ids, batch_size, embedding_texts,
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

    async def search(self, collection_name: str, text: Optional[str] = None,
                           vector: Optional[list] = None, limit: int = 5,
                           filters: Optional[Filters] = None) -> List[dict]:
        """Return ``[{"id", "score", "payload"}]``, best match first, among the
        records matching ``filters``. The query is ``text`` (embedded with the
        collection's model) or a raw ``vector`` (exactly one)."""
        if limit <= 0:
            raise ValueError("limit must be a positive integer.")
        if (text is None) == (vector is None):
            raise ValueError("Give exactly one of text or vector.")
        return await run_in_threadpool(
            self._search, collection_name, text, vector, limit, filters
        )

    # ------------------------- sync implementation -------------------------

    def _get_collection_info(self, collection_name: str) -> Optional[dict]:
        info = self.vectordb_client.get_collection_info(collection_name)
        if info is None:
            return None
        entry = self.collection_model.get_collection(collection_name)
        return {**info, "embedding": entry.to_dict() if entry else None}

    def _create_collection(self, collection_name: str, do_reset: bool,
                                 embedding_size: Optional[int]) -> Optional[Collection]:
        if embedding_size is None:
            provider = self.embedding_client.provider_name
            model = self.embedding_client.model_name
            size = self.embedding_client.get_dimension()
        else:
            provider, model, size = None, None, embedding_size

        created = self.vectordb_client.create_collection(
            collection_name=collection_name, embedding_size=size, do_reset=do_reset,
        )
        if not created:
            return None

        try:
            return self.collection_model.register_collection(
                collection_name=collection_name,
                embedding_provider=provider,
                embedding_model=model,
                embedding_size=size,
                distance_method=self.vectordb_client.distance_method.value,
            )
        except Exception:
            # A collection without its model record would be unusable; undo it.
            self.vectordb_client.delete_collection(collection_name)
            raise

    def _delete_collection(self, collection_name: str) -> bool:
        deleted = self.vectordb_client.delete_collection(collection_name)
        # Also clears a record left behind by a collection dropped outside the app.
        self.collection_model.delete_collection(collection_name)
        return deleted

    def _resolve(self, collection_name: str) -> Collection:
        """The metadata record of an existing collection."""
        entry = self.collection_model.get_collection(collection_name)
        if not self.vectordb_client.is_collection_existed(collection_name):
            if entry is not None:
                self.collection_model.delete_collection(collection_name)
            raise CollectionNotFoundError(collection_name)
        if entry is None:
            raise UnregisteredCollectionError(collection_name)
        return entry

    def _ensure_collection(self, collection_name: str) -> Collection:
        """The record of a collection of the configured embedding model,
        creating the collection if it does not exist."""
        try:
            entry = self._resolve(collection_name)
        except CollectionNotFoundError:
            entry = self._create_collection(collection_name, do_reset=False, embedding_size=None)
            if entry is None:  # created concurrently
                entry = self._resolve(collection_name)
        self._check_model(entry)
        return entry

    def _check_model(self, entry: Collection):
        """Text can only be embedded for a collection of the configured model."""
        if entry.external_vectors:
            raise ValueError(
                f"Collection '{entry.collection_name}' stores external "
                f"{entry.embedding_size}-d vectors and has no embedding model: "
                "send 'vector' instead of 'text'."
            )
        embedder = self.embedding_client
        if (entry.embedding_provider, entry.embedding_model, entry.embedding_size) != (
            embedder.provider_name, embedder.model_name, embedder.get_dimension()
        ):
            raise EmbeddingModelMismatchError(entry, embedder)

    @staticmethod
    def _check_vector_sizes(entry: Collection, vectors: List[list]):
        for i, vector in enumerate(vectors):
            if len(vector) != entry.embedding_size:
                raise VectorSizeMismatchError(
                    f"Vector {i} has {len(vector)} dimensions; collection "
                    f"'{entry.collection_name}' stores {entry.embedding_size}-d vectors."
                )

    def embed_texts(self, collection_name: str, texts: List[str]) -> List[list]:
        """The vectors of ``texts``, for the collection (whose embedding model
        must be the configured one)."""
        return self._embed(self._resolve(collection_name), texts)

    def _embed(self, entry, texts: List[str]) -> List[list]:
        self._check_model(entry)
        embedded = self.embedding_client.embed_documents(texts)
        if len(embedded) != len(texts):
            raise EmbeddingError(f"The embedding provider returned {len(embedded)} vectors "
                                 f"for {len(texts)} texts.")
        return embedded

    def _insert_records(self, collection_name: str, records: List[dict],
                              texts: Optional[List[Optional[str]]],
                              vectors: Optional[List[Optional[list]]],
                              record_ids: Optional[list], batch_size: int,
                              embedding_texts: Optional[List[Optional[str]]] = None) -> bool:
        n = len(records)
        texts = list(texts) if texts is not None else [None] * n
        vectors = list(vectors) if vectors is not None else [None] * n
        if len(texts) != n or len(vectors) != n:
            raise ValueError("records, texts and vectors must have the same length.")
        if embedding_texts is not None and len(embedding_texts) != n:
            raise ValueError("embedding_texts must have the same length as records.")
        for i in range(n):
            if (texts[i] is None) == (vectors[i] is None):
                raise ValueError(f"Record {i}: give exactly one of text or vector.")

        entry = self._resolve(collection_name)

        text_indexes = [i for i in range(n) if texts[i] is not None]
        if text_indexes:
            embedded = self._embed(entry, [
                embedding_texts[i] if embedding_texts is not None and embedding_texts[i]
                else texts[i]
                for i in text_indexes
            ])
            records = list(records)
            for i, vector in zip(text_indexes, embedded):
                vectors[i] = vector
                records[i] = {**(records[i] or {}), "text": texts[i]}

        self._check_vector_sizes(entry, vectors)

        return self.vectordb_client.insert_many(
            collection_name=collection_name,
            records=records,
            vectors=vectors,
            record_ids=record_ids,
            batch_size=batch_size,
        )

    def _search(self, collection_name: str, text: Optional[str], vector: Optional[list],
                      limit: int, filters: Optional[Filters]) -> List[dict]:
        # Reject bad filters before paying for an embedding request.
        self.vectordb_client._normalize_filters(filters)

        entry = self._resolve(collection_name)
        if text is not None:
            self._check_model(entry)
            vector = self.embedding_client.embed_query(text)
        self._check_vector_sizes(entry, [vector])

        results = self.vectordb_client.search_by_vector(
            collection_name=collection_name, vector=vector, limit=limit, filters=filters,
        )
        if results is None:  # dropped between the check and the search
            raise CollectionNotFoundError(collection_name)
        return results
