from abc import ABC, abstractmethod
from typing import List, Optional
import logging
import uuid

from .VectorDBEnums import DistanceMethodEnums


class VectorDBInterface(ABC):
    """Common contract every vector DB provider implements.

    Conventions shared by all providers:
    - Record ids are handled as strings (``"42"``, a UUID, ...). Providers
      that need another id type convert internally.
    - ``payload`` is an arbitrary JSON-serializable dict.
    - ``search_by_vector`` returns a list of ``{"id", "score", "payload"}``
      dicts, best match first, where a higher ``score`` means more similar
      (cosine similarity or dot product, depending on the distance method).
    """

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
        ``chunk_id``, else a random UUID."""
        pass

    @abstractmethod
    def search_by_vector(self, collection_name: str, vector: list,
                               limit: int = 5) -> Optional[List[dict]]:
        pass

    # ------------------------- shared helpers -------------------------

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
    def _result(record_id, score, payload) -> dict:
        return {
            "id": str(record_id),
            "score": float(score),
            "payload": payload if payload is not None else {},
        }
