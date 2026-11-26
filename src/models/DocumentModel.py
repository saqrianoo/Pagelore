from typing import List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .BaseDataModel import BaseDataModel
from .db_schemes import Document
from .enums import DocumentStatusEnum

# Fields ``update_document`` may change.
UPDATABLE_FIELDS = ("status", "error", "loader", "document_metadata", "sections",
                    "content_type", "page_unit", "chunk_count", "chunking")


class DocumentModel(BaseDataModel):
    """Uploaded files of a project. A file (by sha256) is stored once per
    project. Synchronous; controllers call it from the threadpool."""

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    def create_document(self, project_id: int, file_name: str, file_size: int,
                              file_hash: str, file_extension: Optional[str] = None,
                              mime_type: Optional[str] = None) -> Tuple[Document, bool]:
        """Insert a pending document. Returns ``(document, created)``:
        the existing document and False when the project already has a file
        with this hash."""
        existing = self.get_document_by_hash(project_id, file_hash)
        if existing is not None:
            return existing, False
        try:
            with self.db_client() as session:
                with session.begin():
                    document = Document(
                        project_id=project_id,
                        file_name=self.strip_nul(file_name),
                        file_extension=file_extension,
                        mime_type=mime_type,
                        file_size=file_size,
                        file_hash=file_hash,
                        status=DocumentStatusEnum.PENDING.value,
                    )
                    session.add(document)
                session.refresh(document)
            return document, True
        except IntegrityError:
            # The same file uploaded twice at once: the other request won.
            existing = self.get_document_by_hash(project_id, file_hash)
            if existing is None:
                raise
            return existing, False

    def get_document(self, project_id: int, document_id: int) -> Optional[Document]:
        """The document if it exists and belongs to ``project_id``."""
        with self.db_client() as session:
            return session.execute(
                select(Document).where(Document.project_id == project_id,
                                       Document.document_id == document_id)
            ).scalar_one_or_none()

    def get_document_by_hash(self, project_id: int, file_hash: str) -> Optional[Document]:
        with self.db_client() as session:
            return session.execute(
                select(Document).where(Document.project_id == project_id,
                                       Document.file_hash == file_hash)
            ).scalar_one_or_none()

    def list_documents(self, project_id: int, page: int = 1, page_size: int = 50,
                             status: Optional[str] = None) -> Tuple[List[Document], int]:
        """One page of a project's documents, newest first, and the total
        count. ``sections`` is not loaded (it can be large)."""
        where = [Document.project_id == project_id]
        if status is not None:
            where.append(Document.status == status)
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(Document).where(*where)
            ).scalar_one()
            documents = session.execute(
                select(Document)
                .where(*where)
                .order_by(Document.document_id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(documents), total

    def list_document_ids(self, project_id: int) -> List[int]:
        with self.db_client() as session:
            return list(session.execute(
                select(Document.document_id).where(Document.project_id == project_id)
                .order_by(Document.document_id)
            ).scalars().all())

    def update_document(self, document_id: int, **values) -> Optional[Document]:
        """Change processing fields (status, sections, chunk_count, ...);
        returns None if the document does not exist."""
        unknown = set(values) - set(UPDATABLE_FIELDS)
        if unknown:
            raise ValueError(f"Can not update {sorted(unknown)}.")
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id)
                if document is None:
                    return None
                for name, value in values.items():
                    setattr(document, name, self.strip_nul(value))
            session.refresh(document)
        return document

    def claim_for_processing(self, document_id: int,
                                   force: bool = False) -> Optional[Tuple[Document, str]]:
        """Mark a document ``processing`` unless it already is (``force``
        takes it anyway, e.g. after a crash). Returns ``(document, previous
        status)``, or None if it is busy or gone."""
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id, with_for_update=True)
                if document is None:
                    return None
                previous = document.status
                if previous == DocumentStatusEnum.PROCESSING.value and not force:
                    return None
                document.status = DocumentStatusEnum.PROCESSING.value
            session.refresh(document)
        return document, previous

    def delete_document(self, document_id: int) -> bool:
        """Delete a document; its chunks go with it (ON DELETE CASCADE)."""
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id)
                if document is None:
                    return False
                session.delete(document)
        return True
