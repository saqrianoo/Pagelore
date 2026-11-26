from datetime import datetime
from typing import Optional

from sqlalchemy import delete, select

from .BaseDataModel import BaseDataModel
from .db_schemes import Collection


class CollectionModel(BaseDataModel):
    """Which embedding model (and vector size) each collection of the
    configured vector DB belongs to.

    Synchronous like the vector DB clients: controllers call it from the
    threadpool.
    """

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client
        self.vector_db_backend = str(self.app_settings.VECTOR_DB_BACKEND).upper()

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    def _where(self, collection_name: str):
        return (
            Collection.vector_db_backend == self.vector_db_backend,
            Collection.collection_name == collection_name,
        )

    def get_collection(self, collection_name: str) -> Optional[Collection]:
        with self.db_client() as session:
            result = session.execute(select(Collection).where(*self._where(collection_name)))
            record = result.scalar_one_or_none()
        return record

    def register_collection(self, collection_name: str, embedding_provider: Optional[str],
                                  embedding_model: Optional[str], embedding_size: int,
                                  distance_method: str) -> Collection:
        """Record a newly created collection, replacing any earlier record of
        the name. The new record has a new id, so documents indexed into the
        previous collection (``documents.collection_id``) show as stale."""
        with self.db_client() as session:
            with session.begin():
                session.execute(delete(Collection).where(*self._where(collection_name)))
                record = Collection(
                    vector_db_backend=self.vector_db_backend,
                    collection_name=collection_name,
                    embedding_provider=embedding_provider,
                    embedding_model=embedding_model,
                    embedding_size=int(embedding_size),
                    distance_method=distance_method,
                    created_at=datetime.now().astimezone(),
                )
                session.add(record)
            session.refresh(record)
        return record

    def delete_collection(self, collection_name: str) -> bool:
        with self.db_client() as session:
            with session.begin():
                result = session.execute(delete(Collection).where(*self._where(collection_name)))
        return result.rowcount > 0
