import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import and_, func, not_, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from .BaseDataModel import BaseDataModel
from .JobModel import current_job_id
from .access import Access
from .db_schemes import Document
from .enums import DocumentSourceEnum, DocumentStatusEnum, OnConflictEnum
from .metadata_filter import metadata_filter_condition, validate_metadata

# Fields ``update_document`` may change.
UPDATABLE_FIELDS = ("status", "error", "loader", "document_metadata", "sections",
                    "content_type", "page_unit", "chunk_count", "chunking", "collection_id",
                    "user_metadata", "external_id", "source_info")


@dataclass
class DocumentSource:
    """Where a new document comes from and how it relates to the ones the
    project has: ``external_id`` is the key versions share (None: the file
    name), ``metadata`` and ``access`` None keep the previous version's (a
    first version without access is public)."""

    source: str = DocumentSourceEnum.UPLOAD.value
    source_uri: Optional[str] = None
    source_info: Optional[Dict[str, Any]] = None
    external_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    access: Optional[Access] = None
    on_conflict: str = OnConflictEnum.NEW_VERSION.value


class CreateOutcome:
    CREATED = "created"
    DUPLICATE = "duplicate"    # the project has a document with this content
    SKIPPED = "skipped"        # on_conflict=skip and the external_id exists


@dataclass
class CreateResult:
    document: Document
    outcome: str
    # Older versions this document replaces once it is indexed.
    replaces: List[int] = field(default_factory=list)


def _external_id_is(external_id: str):
    """``external_id = :value``, using the md5 expression index."""
    return and_(func.md5(Document.external_id) == func.md5(external_id),
                Document.external_id == external_id)


def is_current(document: Document, current_collection_id: Optional[int]) -> bool:
    """Indexed into the collection that is in use now (same vector DB
    backend, same embedding model, not recreated since)."""
    return document.status == DocumentStatusEnum.INDEXED.value and \
        current_collection_id is not None and document.collection_id == current_collection_id


def _lock_key(project_id: int, external_id: str) -> int:
    """A signed 64-bit advisory lock key for one document key."""
    digest = hashlib.sha256(f"pagelore:{project_id}:{external_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def visible_to(principals: Optional[Sequence[str]]):
    """SQL for: a caller with these access-list entries may see the
    document (None: unrestricted, every document)."""
    if principals is None:
        return None
    if not principals:
        return Document.acl.is_(None)
    return or_(Document.acl.is_(None), Document.acl.overlap(list(principals)))


def _stale_condition(current_collection_id: Optional[int]):
    """SQL for: indexed, but not into the collection in use now."""
    indexed = Document.status == DocumentStatusEnum.INDEXED.value
    if current_collection_id is None:
        return indexed
    return and_(indexed, or_(Document.collection_id.is_(None),
                             Document.collection_id != current_collection_id))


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
                              mime_type: Optional[str] = None,
                              source: Optional[DocumentSource] = None) -> CreateResult:
        """Insert a pending document, unless the project already has a file
        with this hash (``duplicate``: the existing document) or, with
        ``on_conflict=skip``, a document with this external_id (``skipped``:
        the latest version).

        A document whose external_id exists becomes the next version
        (``new_version``; ``replaces`` lists the older ones, deleted once it
        is indexed) or another document of the same version (``keep_both``).
        Without metadata (access) it takes the latest version's."""
        source = source or DocumentSource()
        external_id = self.strip_nul(source.external_id or file_name)
        existing = self.get_document_by_hash(project_id, file_hash)
        if existing is not None:
            return CreateResult(existing, CreateOutcome.DUPLICATE)
        try:
            with self.db_client() as session:
                with session.begin():
                    # One writer per (project, external_id) at a time, so two
                    # new versions do not get the same number.
                    session.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                                    {"key": _lock_key(project_id, external_id)})
                    versions = session.execute(
                        select(Document)
                        .options(defer(Document.sections))
                        .where(Document.project_id == project_id, _external_id_is(external_id))
                        .order_by(Document.version, Document.document_id)
                    ).scalars().all()
                    latest = versions[-1] if versions else None
                    if latest is not None and source.on_conflict == OnConflictEnum.SKIP.value:
                        return CreateResult(latest, CreateOutcome.SKIPPED)

                    version, replaces = 1, []
                    if latest is not None:
                        if source.on_conflict == OnConflictEnum.KEEP_BOTH.value:
                            version = latest.version
                        else:
                            version = latest.version + 1
                            replaces = [d.document_id for d in versions]
                    metadata = source.metadata
                    if metadata is None:
                        metadata = dict(latest.user_metadata or {}) if latest is not None else {}
                    if source.access is not None:
                        acl = source.access.to_acl()
                    else:
                        acl = list(latest.acl) if latest is not None and latest.acl is not None \
                            else None

                    document = Document(
                        project_id=project_id,
                        file_name=self.strip_nul(file_name),
                        file_extension=file_extension,
                        mime_type=mime_type,
                        file_size=file_size,
                        file_hash=file_hash,
                        status=DocumentStatusEnum.PENDING.value,
                        user_metadata=self.strip_nul(metadata),
                        source=source.source,
                        source_uri=self.strip_nul(source.source_uri),
                        source_info=self.strip_nul(source.source_info),
                        external_id=external_id,
                        version=version,
                        acl=self.strip_nul(acl),
                    )
                    session.add(document)
                session.refresh(document)
            return CreateResult(document, CreateOutcome.CREATED, replaces)
        except IntegrityError:
            # The same file uploaded twice at once: the other request won.
            existing = self.get_document_by_hash(project_id, file_hash)
            if existing is None:
                raise
            return CreateResult(existing, CreateOutcome.DUPLICATE)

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
                             status: Optional[str] = None, stale: Optional[bool] = None,
                             current_collection_id: Optional[int] = None,
                             source: Optional[str] = None, external_id: Optional[str] = None,
                             metadata: Optional[dict] = None,
                             principals: Optional[Sequence[str]] = None
                             ) -> Tuple[List[Document], int]:
        """One page of a project's documents, newest first, and the total
        count. ``sections`` is not loaded (it can be large). ``stale``
        filters on being indexed into another collection than
        ``current_collection_id`` (True) or not (False); ``metadata`` is a
        validated metadata filter; ``principals`` (a restricted caller's)
        keeps the documents it may see."""
        where = [Document.project_id == project_id]
        if principals is not None:
            where.append(visible_to(principals))
        if status is not None:
            where.append(Document.status == status)
        if source is not None:
            where.append(Document.source == source)
        if external_id is not None:
            where.append(_external_id_is(external_id))
        if metadata:
            where.append(metadata_filter_condition(metadata))
        if stale is not None:
            condition = _stale_condition(current_collection_id)
            where.append(condition if stale else not_(condition))
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(Document).where(*where)
            ).scalar_one()
            documents = session.execute(
                select(Document)
                .options(defer(Document.sections))
                .where(*where)
                .order_by(Document.document_id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        return list(documents), total

    def list_all_documents(self, project_id: int) -> List[Document]:
        """Every document of a project, oldest first, without ``sections``."""
        with self.db_client() as session:
            return list(session.execute(
                select(Document)
                .options(defer(Document.sections))
                .where(Document.project_id == project_id)
                .order_by(Document.document_id)
            ).scalars().all())

    def count_index_states(self, project_id: int,
                                 current_collection_id: Optional[int]) -> dict:
        """How many documents are pending, processing, failed, indexed into
        the current collection ("indexed") and indexed elsewhere ("stale")."""
        stale = _stale_condition(current_collection_id)
        with self.db_client() as session:
            rows = session.execute(
                select(Document.status, stale.label("stale"), func.count())
                .where(Document.project_id == project_id)
                .group_by(Document.status, "stale")
            ).all()
        counts = {state.value: 0 for state in DocumentStatusEnum}
        counts["stale"] = 0
        for status, is_stale, count in rows:
            key = "stale" if is_stale else status
            counts[key] = counts.get(key, 0) + count
        return counts

    def find_document_ids(self, project_ids: Sequence[int],
                                document_ids: Optional[Sequence[int]] = None,
                                exclude_document_ids: Optional[Sequence[int]] = None,
                                file_extensions: Optional[Sequence[str]] = None,
                                created_after: Optional[datetime] = None,
                                created_before: Optional[datetime] = None,
                                metadata: Optional[dict] = None,
                                sources: Optional[Sequence[str]] = None,
                                external_ids: Optional[Sequence[str]] = None,
                                principals: Optional[Sequence[str]] = None) -> List[int]:
        """Ids of the projects' documents that match every given condition
        (``file_extensions`` without the dot, lower case; ``metadata`` a
        validated metadata filter; ``principals`` a restricted caller's
        access-list entries)."""
        where = [Document.project_id.in_(list(project_ids))]
        if principals is not None:
            where.append(visible_to(principals))
        if document_ids is not None:
            where.append(Document.document_id.in_(list(document_ids)))
        if exclude_document_ids:
            where.append(Document.document_id.not_in(list(exclude_document_ids)))
        if file_extensions is not None:
            where.append(func.lower(func.ltrim(Document.file_extension, "."))
                         .in_(list(file_extensions)))
        if created_after is not None:
            where.append(Document.created_at >= created_after)
        if created_before is not None:
            where.append(Document.created_at < created_before)
        if metadata:
            where.append(metadata_filter_condition(metadata))
        if sources is not None:
            where.append(Document.source.in_(list(sources)))
        if external_ids is not None:
            where.append(or_(*[_external_id_is(e) for e in external_ids]))
        with self.db_client() as session:
            return list(session.execute(
                select(Document.document_id).where(*where).order_by(Document.document_id)
            ).scalars().all())

    def has_hidden_documents(self, project_ids: Sequence[int],
                                   principals: Sequence[str]) -> bool:
        """Whether the projects have a document a caller with these entries
        may not see (when not, retrieval needs no access filter)."""
        with self.db_client() as session:
            return session.execute(
                select(Document.document_id)
                .where(Document.project_id.in_(list(project_ids)),
                       not_(visible_to(principals)))
                .limit(1)
            ).first() is not None

    def set_access(self, project_id: int, access: Access, document_ids: Sequence[int] = (),
                   external_ids: Sequence[str] = ()) -> List[int]:
        """Set the access list of documents, by id or external_id; every
        version of each (an older version is still searched until the new
        one is indexed). Returns the ids changed."""
        keys = list(external_ids)
        with self.db_client() as session:
            with session.begin():
                if document_ids:
                    keys += [k for k in session.execute(
                        select(Document.external_id)
                        .where(Document.project_id == project_id,
                               Document.document_id.in_(list(document_ids)),
                               Document.external_id.is_not(None))
                    ).scalars().all()]
                conditions = []
                if document_ids:
                    conditions.append(Document.document_id.in_(list(document_ids)))
                conditions += [_external_id_is(k) for k in dict.fromkeys(keys)]
                if not conditions:
                    return []
                documents = session.execute(
                    select(Document).options(defer(Document.sections))
                    .where(Document.project_id == project_id, or_(*conditions))
                    .order_by(Document.document_id)
                    .with_for_update()
                ).scalars().all()
                acl = self.strip_nul(access.to_acl())
                for document in documents:
                    document.acl = acl
        return [d.document_id for d in documents]

    def get_documents(self, document_ids: Sequence[int]) -> List[Document]:
        """Documents by id, without ``sections``, in id order."""
        if not document_ids:
            return []
        with self.db_client() as session:
            return list(session.execute(
                select(Document).options(defer(Document.sections))
                .where(Document.document_id.in_(list(document_ids)))
                .order_by(Document.document_id)
            ).scalars().all())

    def list_document_ids(self, project_id: int) -> List[int]:
        with self.db_client() as session:
            return list(session.execute(
                select(Document.document_id).where(Document.project_id == project_id)
                .order_by(Document.document_id)
            ).scalars().all())

    def older_versions(self, document: Document) -> List[Document]:
        """Documents with the same external_id and a lower version (what a
        new version replaces), without ``sections``."""
        if document.external_id is None:
            return []
        with self.db_client() as session:
            return list(session.execute(
                select(Document)
                .options(defer(Document.sections))
                .where(Document.project_id == document.project_id,
                       _external_id_is(document.external_id),
                       Document.version < document.version)
                .order_by(Document.version, Document.document_id)
            ).scalars().all())

    def latest_version(self, project_id: int, external_id: str) -> Optional[Document]:
        """The newest document with this external_id, without ``sections``."""
        with self.db_client() as session:
            return session.execute(
                select(Document)
                .options(defer(Document.sections))
                .where(Document.project_id == project_id, _external_id_is(external_id))
                .order_by(Document.version.desc(), Document.document_id.desc())
                .limit(1)
            ).scalar_one_or_none()

    def list_latest_versions(self, project_id: int, sources: Sequence[str],
                                   document_ids: Optional[Sequence[int]] = None
                                   ) -> List[Document]:
        """The newest version of each external_id from these sources (every
        document of that version, after on_conflict=keep_both), oldest
        first, without ``sections``."""
        where = [Document.project_id == project_id, Document.source.in_(list(sources))]
        if document_ids is not None:
            where.append(Document.document_id.in_(list(document_ids)))
        with self.db_client() as session:
            documents = session.execute(
                select(Document).options(defer(Document.sections)).where(*where)
                .order_by(Document.document_id)
            ).scalars().all()
        newest: Dict[Optional[str], int] = {}
        for document in documents:
            newest[document.external_id] = max(newest.get(document.external_id, 0),
                                               document.version)
        return [d for d in documents if d.version == newest[d.external_id]]

    def update_metadata(self, document_id: int, metadata: Dict[str, Any],
                              replace: bool = False) -> Optional[Document]:
        """Merge ``metadata`` into the document's (a null value removes the
        key), or replace it; None if the document does not exist."""
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id, with_for_update=True)
                if document is None:
                    return None
                merged = {} if replace else dict(document.user_metadata or {})
                for key, value in self.strip_nul(metadata).items():
                    if value is None and not replace:
                        merged.pop(key, None)
                    else:
                        merged[key] = value
                # The limits hold for the result too (ValueError rolls back).
                document.user_metadata = validate_metadata(merged)
            session.refresh(document)
        return document

    def set_external_id(self, document_id: int, external_id: str) -> Optional[Document]:
        """Re-key a document (it becomes version 1 of ``external_id``).
        ValueError if another document of the project has that key: versions
        are made by ingesting, not by renaming."""
        external_id = self.strip_nul(external_id)
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id, with_for_update=True)
                if document is None:
                    return None
                if document.external_id == external_id:
                    return document
                session.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                                {"key": _lock_key(document.project_id, external_id)})
                taken = session.execute(
                    select(Document.document_id)
                    .where(Document.project_id == document.project_id,
                           _external_id_is(external_id),
                           Document.document_id != document_id)
                    .limit(1)
                ).scalar_one_or_none()
                if taken is not None:
                    raise ValueError(f"external_id '{external_id}' is used by document "
                                     f"{taken}.")
                document.external_id = external_id
                document.version = 1
            session.refresh(document)
        return document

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
        takes it anyway, e.g. after a crash), recording the background job
        that took it (``current_job_id``) and the status it had (what an
        interrupted job puts back). Returns ``(document, previous status)``,
        or None if it is busy or gone."""
        with self.db_client() as session:
            with session.begin():
                document = session.get(Document, document_id, with_for_update=True)
                if document is None:
                    return None
                previous = document.status
                if previous == DocumentStatusEnum.PROCESSING.value and not force:
                    return None
                document.status = DocumentStatusEnum.PROCESSING.value
                if previous != DocumentStatusEnum.PROCESSING.value:
                    # (Taken over with ``force``: what it had before stays.)
                    document.previous_status = previous
                # The background job doing it (None: a request).
                document.job_id = current_job_id.get()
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
