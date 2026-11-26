from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship


class Document(SQLAlchemyBase):
    """An uploaded file: what was extracted from it (``sections``, each with
    its page / slide / sheet / timestamps) and how it was chunked."""

    __tablename__ = "documents"

    document_id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        nullable=False)

    file_name = Column(String(512), nullable=False)
    file_extension = Column(String(32), nullable=True)
    mime_type = Column(String(255), nullable=True)
    file_size = Column(BigInteger, nullable=False)
    # sha256 of the file; the same file is stored once per project.
    file_hash = Column(String(64), nullable=False)

    # LoaderEnums value, and DocumentStatusEnum: pending, processing, indexed, failed.
    loader = Column(String(32), nullable=True)
    status = Column(String(16), nullable=False, server_default="pending")
    error = Column(Text, nullable=True)

    document_metadata = Column(JSONB, nullable=True)
    # LoadedDocument.sections as dicts; re-chunking reads them instead of the file.
    sections = Column(JSONB, nullable=True)
    content_type = Column(String(16), nullable=True)
    page_unit = Column(String(16), nullable=True)

    chunk_count = Column(Integer, nullable=False, server_default="0")
    # The ChunkingConfig used, plus the strategy ``auto`` resolved to.
    chunking = Column(JSONB, nullable=True)
    # The collection record (vector DB backend + embedding model) the chunks
    # were indexed into. A recreated collection, another backend or another
    # model has another record, so the document shows as stale; NULL when it
    # is not indexed.
    collection_id = Column(Integer, ForeignKey("collections.id", ondelete="SET NULL"),
                           nullable=True, index=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    project = relationship("Project", back_populates="documents")

    # Also the index for "documents of a project" (project_id leads).
    __table_args__ = (
        UniqueConstraint("project_id", "file_hash"),
    )

    def to_dict(self, with_sections: bool = False) -> dict:
        data = {
            "document_id": self.document_id,
            "project_id": self.project_id,
            "file_name": self.file_name,
            "file_extension": self.file_extension,
            "mime_type": self.mime_type,
            "file_size": self.file_size,
            "file_hash": self.file_hash,
            "loader": self.loader,
            "status": self.status,
            "error": self.error,
            "content_type": self.content_type,
            "page_unit": self.page_unit,
            "document_metadata": self.document_metadata,
            "chunk_count": self.chunk_count,
            "chunking": self.chunking,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if with_sections:
            data["sections"] = self.sections
        return data
