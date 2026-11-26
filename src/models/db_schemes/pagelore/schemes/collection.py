from .pagelore_base import SQLAlchemyBase
from sqlalchemy import Column, Integer, DateTime, func, String, UniqueConstraint


class Collection(SQLAlchemyBase):
    """The embedding model a vector DB collection was created for.

    ``embedding_provider`` / ``embedding_model`` are NULL for collections
    that store vectors computed outside the app ("external vectors").
    """

    __tablename__ = "collections"

    id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)

    vector_db_backend = Column(String(32), nullable=False)
    collection_name = Column(String(64), nullable=False)

    embedding_provider = Column(String(64), nullable=True)
    embedding_model = Column(String(512), nullable=True)
    embedding_size = Column(Integer, nullable=False)
    distance_method = Column(String(16), nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("vector_db_backend", "collection_name"),
    )

    @property
    def external_vectors(self) -> bool:
        """True when the app has no model for it: only raw vectors are accepted."""
        return self.embedding_model is None

    def to_dict(self) -> dict:
        return {
            "collection_name": self.collection_name,
            "embedding_provider": self.embedding_provider,
            "embedding_model": self.embedding_model,
            "embedding_size": self.embedding_size,
            "distance_method": self.distance_method,
            "created_at": self.created_at,
            "external_vectors": self.external_vectors,
        }
