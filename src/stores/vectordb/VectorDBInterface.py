from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Sequence, Union
import functools
import logging
import time
import uuid

from utils import metrics, tracing
from .VectorDBEnums import DistanceMethodEnums

_logger = logging.getLogger("pagelore.vectordb")

# The operations timed (pagelore_vectordb_*) and traced, in every provider.
TIMED_OPERATIONS = ("is_collection_existed", "list_all_collections", "get_collection_info",
                    "delete_collection", "create_collection", "insert_one", "insert_many",
                    "search_by_vector", "delete_by_ids", "delete_by_filter")


def backend_name(cls) -> str:
    """QdrantDBProvider -> qdrant, PGVectorDBProvider -> pgvector."""
    name = cls.__name__
    for suffix in ("DBProvider", "Provider"):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
            break
    return name.lower() or cls.__name__.lower()


def _timed(operation: str, function):
    @functools.wraps(function)
    def timed(self, *args, **kwargs):
        backend = backend_name(type(self))
        started = time.perf_counter()
        error = None
        with tracing.span(f"vectordb.{operation}", {"db.system": backend,
                                                    "db.operation": operation}) as current:
            try:
                return function(self, *args, **kwargs)
            except Exception as raised:
                error = raised
                tracing.mark_error(current, raised)
                raise
            finally:
                elapsed = time.perf_counter() - started
                metrics.VECTORDB_REQUESTS.labels(backend=backend, operation=operation,
                                                 outcome=metrics.outcome_of(error)).inc()
                metrics.VECTORDB_DURATION.labels(backend=backend,
                                                 operation=operation).observe(elapsed)
                _logger.debug("Vector DB %s %s in %.1fms%s", backend, operation,
                              elapsed * 1000, f": {type(error).__name__}" if error else "",
                              extra={"backend": backend, "operation": operation,
                                     "duration_ms": round(elapsed * 1000, 1)})
    timed._pagelore_timed = True
    return timed

# {"project_id": "p1", "document_id": ["d1", "d2"]}: fields are ANDed, a list
# matches any of its values.
Filters = Dict[str, Union[str, int, Sequence[Union[str, int]]]]


class VectorDBInterface(ABC):
    """Common contract every vector DB provider implements.

    Conventions shared by all providers:
    - Record ids are handled as strings (``"42"``, a UUID, ...). Providers
      that need another id type convert internally.
    - ``payload`` is an arbitrary JSON-serializable dict.
    - The ``FILTERABLE_FIELDS`` of a payload (``project_id``, ``document_id``)
      are also stored in their own indexed field, so searches and deletes can
      filter on them. They are stored and returned as strings. Every other
      payload key is stored as-is and is not filterable.
    - ``search_by_vector`` returns a list of ``{"id", "score", "payload"}``
      dicts, best match first, where a higher ``score`` means more similar
      (cosine similarity or dot product, depending on the distance method).
      With ``with_vectors`` each dict also has the stored ``"vector"`` (a
      list of floats, None if the backend did not return it).

    Adding a field to ``FILTERABLE_FIELDS`` changes the stored schema:
    existing collections must be recreated and re-indexed.
    """

    def __init_subclass__(cls, **kwargs):
        """Each provider's operations are timed and traced, without the
        providers doing anything."""
        super().__init_subclass__(**kwargs)
        for operation in TIMED_OPERATIONS:
            function = cls.__dict__.get(operation)
            if callable(function) and not getattr(function, "_pagelore_timed", False):
                setattr(cls, operation, _timed(operation, function))

    FILTERABLE_FIELDS = ("project_id", "document_id")
    # Longest value accepted for a filterable field (Milvus needs a max length).
    MAX_FILTER_VALUE_LENGTH = 512

    def __init__(self, distance_method: str):
        try:
            self.distance_method = DistanceMethodEnums(str(distance_method).lower())
        except ValueError:
            supported = [d.value for d in DistanceMethodEnums]
            raise ValueError(
                f"Unsupported distance method '{distance_method}'. Supported: {supported}"
            )

        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    def connect(self):
        pass

    @abstractmethod
    def disconnect(self):
        pass

    @abstractmethod
    def is_collection_existed(self, collection_name: str) -> bool:
        pass

    @abstractmethod
    def list_all_collections(self) -> List[str]:
        pass

    @abstractmethod
    def get_collection_info(self, collection_name: str) -> Optional[dict]:
        """Return ``{"name", "record_count", "details"}`` or None if missing."""
        pass

    @abstractmethod
    def delete_collection(self, collection_name: str) -> bool:
        pass

    @abstractmethod
    def create_collection(self, collection_name: str,
                                embedding_size: int,
                                do_reset: bool = False) -> bool:
        """Create the collection. Returns False if it already existed."""
        pass

    @abstractmethod
    def insert_one(self, collection_name: str, payload: dict, vector: list,
                         record_id: Optional[str] = None) -> bool:
        pass

    @abstractmethod
    def insert_many(self, collection_name: str, records: List[dict],
                          vectors: list, record_ids: Optional[list] = None,
                          batch_size: int = 50) -> bool:
        """Upsert records. Ids come from ``record_ids``, else each record's
        ``chunk_id``, else a random UUID. Each record's ``FILTERABLE_FIELDS``
        are indexed for filtering."""
        pass

    @abstractmethod
    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5,
                               filters: Optional[Filters] = None,
                               with_vectors: bool = False) -> Optional[List[dict]]:
        """Return the ``limit`` best matches among the records that match
        ``filters`` (all records when None), or None if the collection is
        missing. ``with_vectors`` adds each match's stored vector."""
        pass

    @abstractmethod
    def delete_by_ids(self, collection_name: str, record_ids: List[str]) -> bool:
        """Delete records by id; unknown ids are ignored. Returns False if the
        collection does not exist."""
        pass

    @abstractmethod
    def delete_by_filter(self, collection_name: str, filters: Filters) -> bool:
        """Delete every record that matches ``filters``, which must not be
        empty (use ``delete_collection`` to drop everything). Returns False if
        the collection does not exist."""
        pass

    # ------------------------- shared helpers -------------------------

    @classmethod
    def _normalize_filters(cls, filters: Optional[Filters]) -> Dict[str, List[str]]:
        """Validate filters and return ``{field: [values as str]}``.
        Fields whose value is None are ignored."""
        normalized = {}
        for field, value in (filters or {}).items():
            if field not in cls.FILTERABLE_FIELDS:
                raise ValueError(
                    f"Can not filter on '{field}'. Filterable fields: {list(cls.FILTERABLE_FIELDS)}"
                )
            if value is None:
                continue

            values = [value] if isinstance(value, (str, int)) else list(value)
            values = list(dict.fromkeys(str(v) for v in values))  # dedupe, keep order
            if not values:
                raise ValueError(f"Filter '{field}' needs at least one value.")
            normalized[field] = values
        return normalized

    @classmethod
    def _require_filters(cls, filters: Optional[Filters]) -> Dict[str, List[str]]:
        normalized = cls._normalize_filters(filters)
        if not normalized:
            raise ValueError("delete_by_filter needs at least one filter.")
        return normalized

    @classmethod
    def _normalize_records(cls, records: List[dict]) -> List[dict]:
        """Copy the records with their filterable fields converted to strings."""
        normalized = []
        for record in records:
            record = dict(record)
            for field in cls.FILTERABLE_FIELDS:
                value = record.get(field)
                if value is None:
                    continue
                value = str(value)
                if len(value) > cls.MAX_FILTER_VALUE_LENGTH:
                    raise ValueError(
                        f"'{field}' is longer than {cls.MAX_FILTER_VALUE_LENGTH} characters."
                    )
                record[field] = value
            normalized.append(record)
        return normalized

    @classmethod
    def _filter_values(cls, record: dict) -> Dict[str, Optional[str]]:
        """The filterable fields of a normalized record (None when absent)."""
        return {field: record.get(field) for field in cls.FILTERABLE_FIELDS}

    @staticmethod
    def _batches(items: list, size: int):
        for i in range(0, len(items), size):
            yield items[i:i + size]

    @staticmethod
    def _new_record_id() -> str:
        return str(uuid.uuid4())

    @classmethod
    def _resolve_record_ids(cls, records: List[dict],
                                 record_ids: Optional[list] = None) -> List[str]:
        """Per record: the given id, else its ``chunk_id``, else a random UUID.
        ``record_ids`` may contain None for records without an explicit id."""
        if record_ids is None:
            record_ids = [None] * len(records)
        elif len(record_ids) != len(records):
            raise ValueError("record_ids and records must have the same length.")

        resolved = []
        for record_id, record in zip(record_ids, records):
            if record_id is None:
                record_id = record.get("chunk_id")
            resolved.append(str(record_id) if record_id is not None else cls._new_record_id())
        return resolved

    @staticmethod
    def _validate_batch(records: List[dict], vectors: list):
        if not records or not vectors:
            raise ValueError("Records and vectors must not be empty.")
        if len(records) != len(vectors):
            raise ValueError("Records and vectors must have the same length.")

    @staticmethod
    def _to_uuid(record_id) -> str:
        """Deterministic UUID for providers that only accept UUID ids."""
        record_id = str(record_id)
        try:
            return str(uuid.UUID(record_id))
        except ValueError:
            return str(uuid.uuid5(uuid.NAMESPACE_URL, record_id))

    @staticmethod
    def _result(record_id, score, payload, vector=None, with_vector: bool = False) -> dict:
        result = {
            "id": str(record_id),
            "score": float(score),
            "payload": payload if payload is not None else {},
        }
        if with_vector:
            result["vector"] = [float(v) for v in vector] if vector is not None else None
        return result
