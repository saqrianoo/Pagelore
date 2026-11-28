from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Index, Integer, Text,
                        UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import deferred


class DataChunk(SQLAlchemyBase):
    """A piece of a document, as embedded. ``chunk_id`` is also its vector's
    id in the vector DB. ``chunk_metadata`` holds where it came from:
    page_start / page_end / page_unit, char_start / char_end, titles,
    headings, start_time / end_time, row_start / row_end, json_paths.
    ``parent_id``: its parent chunk, when the document was chunked with
    ``parent_chunk_size`` (small-to-big retrieval). ``chunk_context``: the
    LLM-written context situating it in its document (``llm_context``),
    embedded and keyword-indexed with the text."""

    __tablename__ = "chunks"

    chunk_id = Column(BigInteger, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.document_id", ondelete="CASCADE"),
                         nullable=False)
    parent_id = Column(BigInteger, ForeignKey("parent_chunks.parent_id", ondelete="CASCADE"),
                       nullable=True, index=True)

    chunk_index = Column(Integer, nullable=False)
    chunk_text = Column(Text, nullable=False)
    chunk_metadata = Column(JSONB, nullable=True)
    chunk_context = Column(Text, nullable=True)
    # Full-text index of chunk_context and chunk_text, built with the project's
    # text_search_language (keyword and hybrid retrieval). Not loaded with
    # the chunk.
    search_vector = deferred(Column(TSVECTOR, nullable=True))

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Also the index for "chunks of a document" (document_id leads).
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index"),
        Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
    )

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "project_id": self.project_id,
            "document_id": self.document_id,
            "parent_id": self.parent_id,
            "chunk_index": self.chunk_index,
            "chunk_text": self.chunk_text,
            "chunk_context": self.chunk_context,
            "chunk_metadata": self.chunk_metadata,
            "created_at": self.created_at,
        }
