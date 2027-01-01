from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer, String,
                        Text, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import relationship


def access_dict(acl) -> dict:
    """An access list as the API shows it: ``{"public": true}`` for NULL,
    else the users and groups it names."""
    if acl is None:
        return {"public": True, "users": [], "groups": []}
    users = sorted(entry[len("user:"):] for entry in acl if entry.startswith("user:"))
    groups = sorted(entry[len("group:"):] for entry in acl if entry.startswith("group:"))
    return {"public": False, "users": users, "groups": groups}


class Document(SQLAlchemyBase):
    """An ingested file (uploaded, sent as text, fetched from a URL or read
    from S3): what was extracted from it (``sections``, each with its page /
    slide / sheet / timestamps), how it was chunked, the user's metadata and
    where it came from.

    ``external_id`` is the document's identity across versions (default: the
    file name, the URL or ``s3://bucket/key``). A new version is a new row
    with the same external_id and a higher ``version``; once it is indexed
    the older rows are deleted with their chunks, vectors and files."""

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

    # Metadata extracted from the file (title, author, ...).
    document_metadata = Column(JSONB, nullable=True)
    # Metadata the user gave (filterable in retrieval and listings).
    user_metadata = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    # DocumentSourceEnum value: upload, text, url, s3.
    source = Column(String(16), nullable=False, server_default="upload")
    # The URL (after redirects) or s3://bucket/key it was read from.
    source_uri = Column(Text, nullable=True)
    # What sync compares: etag, last_modified, content_type, requested_url, ...
    source_info = Column(JSONB, nullable=True)
    # The key versions share; not unique (on_conflict=keep_both).
    external_id = Column(String(2048), nullable=True)
    version = Column(Integer, nullable=False, server_default="1")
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
    # The background job that last processed it (NULL: a request did). A job
    # interrupted by a restart resets the documents it left ``processing``.
    job_id = Column(Integer, ForeignKey("jobs.job_id", ondelete="SET NULL"), nullable=True,
                    index=True)
    # The status it had when it was last claimed for processing. A job
    # interrupted by a restart puts it back: an indexed document whose index
    # was not replaced yet (``collection_id`` still set) stays indexed.
    previous_status = Column(String(16), nullable=True)
    # Who may see it: ``user:<id>`` and ``group:<name>`` entries (models.access).
    # NULL = public (every caller); an empty list = only unrestricted callers.
    acl = Column(ARRAY(Text), nullable=True)
    # Whether its chunks are in the compact keyword index (KeywordPosting);
    # until then keyword search reads the chunks themselves. Set to false by
    # everything that adds or deletes chunks.
    keyword_merged = Column(Boolean, nullable=False, server_default=text("false"))

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    project = relationship("Project", back_populates="documents")

    # Also the index for "documents of a project" (project_id leads).
    __table_args__ = (
        UniqueConstraint("project_id", "file_hash"),
        # Versions of a document; md5 keeps long URLs under the btree row limit.
        Index("ix_documents_project_id_external_id", project_id, func.md5(external_id)),
        Index("ix_documents_user_metadata", user_metadata, postgresql_using="gin"),
        # The typed fields of emails, chats and tickets (utils.record_fields).
        Index("ix_documents_record_fields", document_metadata, postgresql_using="gin",
              postgresql_ops={"document_metadata": "jsonb_path_ops"},
              postgresql_where=text("document_metadata ? 'record_type'")),
        # ``acl && :principals`` (what a restricted caller may see).
        Index("ix_documents_acl", acl, postgresql_using="gin"),
        # Documents waiting to be merged into the compact keyword index.
        Index("ix_documents_keyword_pending", project_id,
              postgresql_where=text("NOT keyword_merged AND status = 'indexed'")),
    )

    def to_dict(self, with_sections: bool = False) -> dict:
        # Not at the top: Alembic imports these models without the app.
        from utils.dates import content_date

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
            "metadata": self.user_metadata or {},
            "source": self.source,
            "source_uri": self.source_uri,
            "source_info": self.source_info,
            "external_id": self.external_id,
            "version": self.version,
            "content_date": content_date(self),
            "chunk_count": self.chunk_count,
            "chunking": self.chunking,
            "job_id": self.job_id,
            "access": access_dict(self.acl),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if with_sections:
            data["sections"] = self.sections
        return data
