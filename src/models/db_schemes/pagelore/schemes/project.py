from .pagelore_base import SQLAlchemyBase
from sqlalchemy import Column, Integer, DateTime, func, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship


class Project(SQLAlchemyBase):
    """A set of documents searched together, stored in one vector DB
    collection (``pagelore_project_<id>`` unless named at creation)."""

    __tablename__ = "projects"

    project_id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)

    project_name = Column(String(128), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    collection_name = Column(String(64), nullable=True)
    # Default chunking options for this project's uploads (ChunkingConfig fields).
    chunking = Column(JSONB, nullable=True)
    # Postgres text search configuration (english, arabic, simple, ...) the
    # chunks' full-text index is built with: stemming and stop words.
    text_search_language = Column(String(64), nullable=False, server_default="english")
    # Knowledge graph settings (GraphSettings fields); null: no graph.
    graph = Column(JSONB, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    documents = relationship("Document", back_populates="project", passive_deletes=True)

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "project_name": self.project_name,
            "description": self.description,
            "collection_name": self.collection_name,
            "chunking": self.chunking,
            "text_search_language": self.text_search_language,
            "graph": self.graph,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
