from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Integer, Text,
                        UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB


class ParentChunk(SQLAlchemyBase):
    """A larger piece of a document made of consecutive chunks (small-to-big
    retrieval): the small chunks are embedded and searched, their parent is
    what a search returns. Not embedded. ``parent_metadata`` holds the
    children's location combined (pages, titles, headings, rows, times,
    char_start / char_end) and ``chunk_start`` / ``chunk_end``, the
    chunk_index range of its chunks."""

    __tablename__ = "parent_chunks"

    parent_id = Column(BigInteger, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("documents.document_id", ondelete="CASCADE"),
                         nullable=False)

    parent_index = Column(Integer, nullable=False)
    parent_text = Column(Text, nullable=False)
    parent_metadata = Column(JSONB, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Also the index for "parents of a document" (document_id leads).
    __table_args__ = (
        UniqueConstraint("document_id", "parent_index"),
    )

    def to_dict(self) -> dict:
        return {
            "parent_id": self.parent_id,
            "project_id": self.project_id,
            "document_id": self.document_id,
            "parent_index": self.parent_index,
            "parent_text": self.parent_text,
            "parent_metadata": self.parent_metadata,
            "created_at": self.created_at,
        }
