"""Documents from other places than file uploads: text and JSON sent in a
request, web pages (one URL or a whole site), S3 objects; and ``sync``,
which re-reads web and S3 documents and replaces those that changed.

Every source goes through the same steps as an upload: written to a
temporary file with its sha256, registered (duplicate / version /
``on_conflict``) by ``DataController.register``, then processed. A new
version replaces the older ones once it is indexed.

Synchronous: routes call it from the threadpool, background jobs from their
worker threads.
"""
import hashlib
import json
import logging
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from .BaseController import BaseController
from .DataController import ReceivedFile, UploadStatus, disk_suffix, safe_file_name
from .ProcessController import ProcessController, previous_chunking
from models.DocumentModel import DocumentSource
from models.access import Access
from models.db_schemes import Document, Project
from models.enums import DocumentSourceEnum, DocumentStatusEnum, OnConflictEnum
from stores.sources.SourceErrors import SourceError, SourceMissingError
from stores.sources.s3 import S3Object, S3Reader, parse_s3_uri
from stores.sources.web import (CrawlOptions, CrawledPage, KnownPage, WebCrawler, WebFetcher,
                                check_url, file_name_for_url)

# Text item formats -> file extension (which picks the loader).
TEXT_FORMATS = {"text": "txt", "markdown": "md", "html": "html", "json": "json"}


@dataclass
class TextItem:
    content: str
    # text | markdown | html | json; None: by file_name's extension (else text)
    format: Optional[str] = None
    file_name: Optional[str] = None
    external_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    # None: a new version keeps the previous version's access (else public).
    access: Optional[Access] = None


@dataclass
class IngestReport:
    results: List[ReceivedFile] = field(default_factory=list)
    # Crawl / listing counters (pages fetched, blocked by robots.txt, ...).
    stats: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    # The import stopped early (``should_stop``).
    stopped: bool = False

    def counts(self) -> Dict[str, int]:
        return dict(Counter(item.status for item in self.results))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class IngestController(BaseController):

    def __init__(self, process_controller: ProcessController, web_transport=None,
                       s3_client=None):
        super().__init__()
        self.processor = process_controller
        self.data = process_controller.data_controller
        self.document_model = process_controller.document_model
        self.settings = process_controller.settings
        # Injected in tests: an httpx transport, a fake S3 client.
        self.web_transport = web_transport
        self.s3_client = s3_client
        self.logger = logging.getLogger("pagelore.ingest")

    @property
    def max_file_size(self) -> int:
        return self.settings.FILE_MAX_SIZE_MB * 1024 * 1024

    # ------------------------- processing -------------------------

    @staticmethod
    def should_process(item: ReceivedFile) -> bool:
        """New documents, and documents met again that never got indexed."""
        if item.status == UploadStatus.CREATED:
            return True
        return item.status in (UploadStatus.DUPLICATE, UploadStatus.UNCHANGED) and \
            item.document is not None and item.document.status in (
                DocumentStatusEnum.PENDING.value, DocumentStatusEnum.FAILED.value)

    def select_for_processing(self, received: List[ReceivedFile]) -> List[ReceivedFile]:
        """One run per document: the same file can come twice in one request
        (e.g. alone and inside a ZIP)."""
        selected, seen = [], set()
        for item in received:
            if self.should_process(item) and item.document.document_id not in seen:
                seen.add(item.document.document_id)
                selected.append(item)
        return selected

    def process_received(self, project: Project, received: List[ReceivedFile],
                               chunking: Optional[dict] = None,
                               should_stop: Optional[Callable[[], bool]] = None,
                               on_document: Optional[Callable[[Document], None]] = None
                               ) -> bool:
        """Process the documents that need it, one after another, and set
        each result's status to indexed / failed. Background jobs pass
        ``should_stop`` (checked before each document: False stops early,
        and the result is False) and ``on_document`` (called after each)."""
        to_process = self.select_for_processing(received)
        processed: Dict[int, Document] = {}
        completed = True
        for item in to_process:
            if should_stop is not None and should_stop():
                completed = False
                break
            options = item.chunking if item.chunking is not None else chunking
            document = self.processor.process_quietly(project, item.document, item.path,
                                                      options)
            processed[document.document_id] = document
            if on_document is not None:
                on_document(document)
        for item in received:
            document = processed.get(item.document.document_id) if item.document else None
            if document is None:
                continue
            item.document = document
            if item.status in (UploadStatus.DUPLICATE, UploadStatus.UNCHANGED) and \
                    not any(item is run for run in to_process):
                continue  # a copy of a file processed above: keep its status
            if document.status == DocumentStatusEnum.INDEXED.value:
                item.status = UploadStatus.INDEXED
            else:
                item.status = UploadStatus.FAILED
                item.message = document.error
        return completed

    # ------------------------- shared steps -------------------------

    def _refresh_source_info(self, item: ReceivedFile, external_id: str,
                                   info: Dict[str, Any]) -> None:
        """Content already stored under this key: it is unchanged; keep its
        new validators (ETag, Last-Modified) for the next conditional fetch."""
        document = item.document
        if item.status != UploadStatus.DUPLICATE or document is None or \
                document.external_id != external_id:
            return
        item.status = UploadStatus.UNCHANGED
        item.message = f"Same content as document {document.document_id}."
        updated = self.document_model.update_document(
            document.document_id, source_info={**(document.source_info or {}), **info})
        item.document = updated or document

    def _reusable(self, document: Document) -> bool:
        """Whether an import can keep a stored document without fetching it
        again (a conditional request, an unchanged ETag): it needs no
        processing, or its original is kept for it. A document stored but
        not processed by an earlier run, without ``FILE_KEEP_ORIGINALS``,
        has only the file that run downloaded, which is gone."""
        if document.status not in (DocumentStatusEnum.PENDING.value,
                                   DocumentStatusEnum.FAILED.value):
            return True
        return self.data.get_document_file_path(document) is not None

    def _chunking_of(self, document: Document) -> Optional[dict]:
        """The chunking options a sync processes a document's new version
        with: those it was indexed with, or, for a version not processed yet
        (stored by a sync that stopped before), those of the one before."""
        chunking = previous_chunking(document)
        if chunking is None:
            for older in reversed(self.document_model.older_versions(document)):
                chunking = previous_chunking(older)
                if chunking is not None:
                    break
        return chunking

    @staticmethod
    def _failed(name: str, error: SourceError, source_uri: Optional[str]) -> ReceivedFile:
        status = UploadStatus.MISSING if isinstance(error, SourceMissingError) \
            else UploadStatus.REJECTED
        return ReceivedFile(name, status, source_uri=source_uri, message=str(error))

    # ------------------------- text and JSON -------------------------

    def ingest_text(self, project_id: int, items: List[TextItem], work_dir: str,
                          on_conflict: str = OnConflictEnum.NEW_VERSION.value
                          ) -> List[ReceivedFile]:
        """Each item becomes a document (``.txt`` / ``.md`` / ``.html`` /
        ``.json`` by its format), named by ``file_name`` or by its hash."""
        results: List[ReceivedFile] = []
        for index, item in enumerate(items):
            data = item.content.encode("utf-8")
            file_hash = hashlib.sha256(data).hexdigest()
            if item.format is None and item.file_name and \
                    self.data.loader_factory.is_supported(safe_file_name(item.file_name)):
                file_name = safe_file_name(item.file_name)
                register_name = file_name
            else:
                extension = TEXT_FORMATS[item.format or "text"]
                file_name = safe_file_name(item.file_name) if item.file_name \
                    else f"text-{file_hash[:12]}.{extension}"
                # The format decides the loader, whatever file_name says.
                register_name = file_name if file_name.lower().endswith(f".{extension}") \
                    else f"{file_name}.{extension}"
            if len(data) > self.max_file_size:
                results.append(ReceivedFile(
                    file_name, UploadStatus.REJECTED, file_size=len(data),
                    message=f"The text is larger than {self.settings.FILE_MAX_SIZE_MB} MB "
                            "(FILE_MAX_SIZE_MB)."))
                continue
            path = os.path.join(work_dir, f"text-{index}{disk_suffix(register_name)}")
            with open(path, "wb") as f:
                f.write(data)
            source = DocumentSource(source=DocumentSourceEnum.TEXT.value,
                                    external_id=item.external_id, metadata=item.metadata,
                                    on_conflict=on_conflict, access=item.access)
            results.append(self.data.register(project_id, register_name, path, len(data),
                                              file_hash, source=source))
        return results

    @staticmethod
    def json_text(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2)

    # ------------------------- web pages -------------------------

    def check_urls(self, urls: Sequence[str]) -> List[str]:
        """Normalized URLs; ValueError / SourceNotAllowedError for the first
        bad one (before anything is fetched)."""
        checked = []
        for url in urls:
            normalized = check_url(url, self.settings.URL_ALLOW_PRIVATE_NETWORKS)
            if normalized not in checked:
                checked.append(normalized)
        return checked

    def web_fetcher(self) -> WebFetcher:
        return WebFetcher.from_settings(self.settings, transport=self.web_transport)

    def _known_page(self, project_id: int, url: str) -> Optional[KnownPage]:
        latest = self.document_model.latest_version(project_id, url)
        if latest is None or latest.source != DocumentSourceEnum.URL.value or \
                not self._reusable(latest):
            return None
        info = latest.source_info or {}
        if not info.get("etag") and not info.get("last_modified"):
            return None
        return KnownPage(etag=info.get("etag"), last_modified=info.get("last_modified"),
                         content_type=info.get("content_type"),
                         path=self.data.get_document_file_path(latest))

    def _register_page(self, project_id: int, page: CrawledPage,
                             metadata: Optional[dict], on_conflict: str,
                             chunking: Optional[dict] = None,
                             access: Optional[Access] = None) -> ReceivedFile:
        if page.skipped is not None:
            return ReceivedFile(page.url, UploadStatus.REJECTED, source_uri=page.url,
                                message=page.skipped)
        if page.error is not None:
            return self._failed(page.url, page.error, page.url)
        resource = page.resource
        if resource.not_modified:
            latest = self.document_model.latest_version(project_id, page.url)
            return ReceivedFile(latest.file_name, UploadStatus.UNCHANGED, document=latest,
                                file_size=latest.file_size, source_uri=resource.final_url,
                                message="Not modified since it was fetched (HTTP 304).",
                                chunking=chunking)
        file_name = safe_file_name(file_name_for_url(resource.final_url, resource.content_type,
                                                     self.data.loader_factory.is_supported))
        info = {**resource.info(), "fetched_at": _now()}
        source = DocumentSource(source=DocumentSourceEnum.URL.value,
                                source_uri=resource.final_url, source_info=info,
                                external_id=page.url, metadata=metadata,
                                on_conflict=on_conflict, access=access)
        item = self.data.register(project_id, file_name, resource.path, resource.size,
                                  resource.sha256, source=source)
        self._refresh_source_info(item, page.url, info)
        item.chunking = chunking
        return item

    def ingest_urls(self, project_id: int, urls: Sequence[str], options: CrawlOptions,
                          work_dir: str, metadata: Optional[dict] = None,
                          on_conflict: str = OnConflictEnum.NEW_VERSION.value,
                          should_stop: Optional[Callable[[], bool]] = None,
                          access: Optional[Access] = None) -> IngestReport:
        """Fetch the URLs (and, with ``options``, crawl from them); each
        page or file becomes a document keyed by its URL. Background jobs
        pass ``should_stop`` (checked before each page: True stops the
        import there)."""
        seeds = self.check_urls(urls)
        report = IngestReport()
        with self.web_fetcher() as fetcher:
            crawler = WebCrawler(fetcher, work_dir, self.max_file_size,
                                 delay_seconds=self.settings.URL_CRAWL_DELAY_MS / 1000,
                                 known=lambda url: self._known_page(project_id, url))
            for page in crawler.crawl(seeds, options):
                if should_stop is not None and should_stop():
                    report.stopped = True
                    break
                report.results.append(self._register_page(project_id, page, metadata,
                                                          on_conflict, access=access))
        report.stats = crawler.stats
        report.warnings = crawler.warnings
        return report

    # ------------------------- S3 -------------------------

    def s3_reader(self) -> S3Reader:
        return S3Reader.from_settings(self.settings, client=self.s3_client)

    def _import_object(self, project_id: int, reader: S3Reader, obj: S3Object,
                             path: str, metadata: Optional[dict], on_conflict: str,
                             chunking: Optional[dict] = None,
                             access: Optional[Access] = None) -> ReceivedFile:
        latest = self.document_model.latest_version(project_id, obj.uri)
        if latest is not None and latest.source == DocumentSourceEnum.S3.value and obj.etag \
                and (latest.source_info or {}).get("etag") == obj.etag and \
                self._reusable(latest):
            return ReceivedFile(latest.file_name, UploadStatus.UNCHANGED, document=latest,
                                file_size=latest.file_size, source_uri=obj.uri,
                                message="The object's ETag did not change.",
                                chunking=chunking)
        file_name = safe_file_name(obj.key)
        try:
            size, file_hash = reader.download(obj, path, self.max_file_size)
        except SourceError as error:
            return self._failed(file_name, error, obj.uri)
        info = {**obj.info(), "fetched_at": _now()}
        source = DocumentSource(source=DocumentSourceEnum.S3.value, source_uri=obj.uri,
                                source_info=info, external_id=obj.uri, metadata=metadata,
                                on_conflict=on_conflict, access=access)
        item = self.data.register(project_id, file_name, path, size, file_hash, source=source)
        self._refresh_source_info(item, obj.uri, info)
        item.chunking = chunking
        return item

    def ingest_s3(self, project_id: int, bucket: str, work_dir: str, prefix: str = "",
                        keys: Optional[Sequence[str]] = None, include: Sequence[str] = (),
                        exclude: Sequence[str] = (), max_objects: Optional[int] = None,
                        metadata: Optional[dict] = None,
                        on_conflict: str = OnConflictEnum.NEW_VERSION.value,
                        reader: Optional[S3Reader] = None,
                        should_stop: Optional[Callable[[], bool]] = None,
                        access: Optional[Access] = None) -> IngestReport:
        """Import the objects under ``prefix`` (or exactly ``keys``) that
        match the globs; each becomes a document keyed ``s3://bucket/key``.
        Objects whose ETag did not change are not downloaded again.
        ``should_stop`` is checked before each object (as for web pages)."""
        reader = reader or self.s3_reader()
        limit = min(max_objects or self.settings.S3_MAX_OBJECTS, self.settings.S3_MAX_OBJECTS)
        objects, truncated = reader.list_objects(bucket, prefix, keys, include, exclude, limit)
        report = IngestReport(stats={"objects": len(objects)})
        if truncated:
            report.warnings.append(f"More than {limit} objects match; only the first {limit} "
                                   "were imported (max_objects, S3_MAX_OBJECTS).")
        for index, obj in enumerate(objects):
            if should_stop is not None and should_stop():
                report.stopped = True
                break
            path = os.path.join(work_dir, f"s3-{index}{disk_suffix(obj.key)}")
            report.results.append(self._import_object(project_id, reader, obj, path, metadata,
                                                      on_conflict, access=access))
        return report

    # ------------------------- sync -------------------------

    def sync_targets(self, project_id: int, document_ids: Optional[Sequence[int]] = None
                           ) -> Dict[str, List[Document]]:
        """The latest web / S3 documents, by external_id."""
        documents = self.document_model.list_latest_versions(
            project_id, [DocumentSourceEnum.URL.value, DocumentSourceEnum.S3.value],
            document_ids)
        targets: Dict[str, List[Document]] = {}
        for document in documents:
            targets.setdefault(document.external_id, []).append(document)
        return targets

    def sync(self, project: Project, work_dir: str,
                   document_ids: Optional[Sequence[int]] = None,
                   delete_missing: bool = False,
                   should_stop: Optional[Callable[[], bool]] = None) -> IngestReport:
        """Re-read every web and S3 document (the latest version of each):
        unchanged ones stay; changed ones get a new version, processed with
        the chunking options of the one it replaces; gone ones (HTTP 404 /
        410, no such key) are reported, or deleted with ``delete_missing``.
        Uploaded and text documents have no source to re-read.
        ``should_stop`` is checked before each document (as for web pages)."""
        targets = self.sync_targets(project.project_id, document_ids)
        report = IngestReport(stats={"checked": 0})
        fetcher: Optional[WebFetcher] = None
        reader: Optional[S3Reader] = None
        try:
            for index, (external_id, documents) in enumerate(targets.items()):
                if should_stop is not None and should_stop():
                    report.stopped = True
                    break
                report.stats["checked"] += 1
                document = documents[0]
                path = os.path.join(work_dir, f"sync-{index}{disk_suffix(document.file_name)}")
                if document.source == DocumentSourceEnum.URL.value:
                    fetcher = fetcher or self.web_fetcher()
                    item = self._sync_url(project.project_id, fetcher, document, path)
                else:
                    try:
                        reader = reader or self.s3_reader()
                        item = self._sync_object(project.project_id, reader, document, path)
                    except SourceError as error:  # boto3 missing, bad S3 settings
                        item = self._failed(document.file_name, error, document.source_uri)
                        item.document = document
                if item.status == UploadStatus.MISSING and delete_missing:
                    for gone in documents:
                        self.processor.delete_document_sync(project, gone)
                    item.status = UploadStatus.DELETED
                    item.message = f"{item.message} Deleted documents " \
                                   f"{[d.document_id for d in documents]}."
                    item.document = None
                report.results.append(item)
        finally:
            if fetcher is not None:
                fetcher.close()
        return report

    def _sync_url(self, project_id: int, fetcher: WebFetcher, document: Document,
                        path: str) -> ReceivedFile:
        url = document.external_id
        info = (document.source_info or {}) if self._reusable(document) else {}
        try:
            resource = fetcher.fetch(url, path, self.max_file_size, etag=info.get("etag"),
                                     last_modified=info.get("last_modified"))
        except (SourceError, ValueError) as error:
            if not isinstance(error, SourceError):
                error = SourceError(str(error))
            item = self._failed(document.file_name, error, url)
            item.document = document
            return item
        page = CrawledPage(url, 0, resource=resource)
        item = self._register_page(project_id, page, None, OnConflictEnum.NEW_VERSION.value,
                                   self._chunking_of(document))
        if item.status == UploadStatus.DUPLICATE:
            # Now the same as another document of the project.
            item.message = f"The page now has the content of document " \
                           f"{item.document.document_id}; document {document.document_id} " \
                           "was left as it is."
        return item

    def _sync_object(self, project_id: int, reader: S3Reader, document: Document,
                           path: str) -> ReceivedFile:
        try:
            bucket, key = parse_s3_uri(document.external_id)
            obj = reader.head(bucket, key)
        except (SourceError, ValueError) as error:
            if not isinstance(error, SourceError):
                error = SourceError(str(error))
            item = self._failed(document.file_name, error, document.source_uri)
            item.document = document
            return item
        item = self._import_object(project_id, reader, obj, path, None,
                                   OnConflictEnum.NEW_VERSION.value, self._chunking_of(document))
        if item.status == UploadStatus.DUPLICATE:
            item.message = f"The object now has the content of document " \
                           f"{item.document.document_id}; document {document.document_id} " \
                           "was left as it is."
        return item
