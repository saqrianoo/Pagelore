"""Background jobs: what a request queues (``enqueue``) and how a worker runs
each kind of job (``run``).

A job's payload holds what it needs to run again from the start: the
request's options, and for uploads and text the documents already created
and the folder (under ``assets/jobs``) holding their files. Running again is
safe: documents this job already processed (``documents.job_id``) are not
processed twice, and web / S3 imports find what they stored before
(duplicate, unchanged).

Synchronous: routes call it from the threadpool, workers from their threads.
"""
import logging
import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from .DataController import ReceivedFile, UploadStatus
from .IngestController import IngestController, IngestReport
from .BaseController import BaseController
from .ProcessController import (DocumentBusyError, DocumentNotFoundError, ProcessingError,
                                ReindexConflictError)
from .ProjectController import ProjectNotFoundError
from models import JobModel
from models.db_schemes import Document, Job, Project
from models.enums import DocumentStatusEnum, JobKindEnum, JobStatusEnum
from stores.chunking.splitting import ChunkingError
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.llm.LLMInterface import LLMError
from stores.loaders.LoaderInterface import LoaderError
from stores.sources.SourceErrors import SourceError
from stores.sources.web import CrawlOptions

# Errors whose message is meant for API users (no internals or secrets).
USER_ERRORS = (SourceError, ChunkingError, LoaderError, ProcessingError, ProjectNotFoundError,
               DocumentNotFoundError, DocumentBusyError, ReindexConflictError)

DONE = (DocumentStatusEnum.INDEXED.value, DocumentStatusEnum.FAILED.value)

# Staging folders no unfinished job names are deleted after this long.
ORPHAN_SECONDS = 3600


class JobStopped(Exception):
    """The job stopped before the end: cancelled, the worker is shutting
    down, or it lost the job. ``result`` is what was done so far."""

    def __init__(self, result: Optional[Dict[str, Any]] = None):
        super().__init__("The job stopped before the end.")
        self.result = result


class JobFailed(Exception):
    """The job could not do its work; ``str(error)`` is for API users."""

    def __init__(self, message: str, result: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.result = result


@dataclass
class JobRun:
    """A claimed job, as the worker hands it to ``JobController.run``."""

    job_id: int
    project_id: int
    kind: str
    payload: Dict[str, Any]
    attempts: int
    # True when the job should stop (checked between documents).
    should_stop: Callable[[], bool]
    # Stores the job's progress (a dict).
    report: Callable[[Dict[str, Any]], None]


class Progress:
    """Document counts, reported after each document."""

    def __init__(self, run: JobRun, total: int, stage: str = "processing"):
        self.run = run
        self.data: Dict[str, Any] = {"stage": stage, "total": total, "done": 0,
                                     "indexed": 0, "failed": 0}

    def count(self, document: Document) -> None:
        self.data["done"] += 1
        if document.status == DocumentStatusEnum.INDEXED.value:
            self.data["indexed"] += 1
        elif document.status == DocumentStatusEnum.FAILED.value:
            self.data["failed"] += 1

    def document(self, document: Document) -> None:
        self.count(document)
        self.report()

    def report(self) -> None:
        self.run.report(dict(self.data))


def _item_summary(item: ReceivedFile) -> Dict[str, Any]:
    return {"file_name": item.file_name, "status": item.status, "message": item.message,
            "document_id": item.document.document_id if item.document is not None else None,
            "source_uri": item.source_uri, "archive": item.archive, "replaces": item.replaces}


def _document_summary(document: Document) -> Dict[str, Any]:
    return {"document_id": document.document_id, "file_name": document.file_name,
            "status": document.status, "chunk_count": document.chunk_count,
            "error": document.error}


def _counts(statuses: Sequence[str]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for status in statuses:
        counts[status] = counts.get(status, 0) + 1
    return counts


class JobController(BaseController):

    def __init__(self, job_model: JobModel, ingest_controller: IngestController,
                       wake: Optional[Callable[[], None]] = None):
        super().__init__()
        self.job_model = job_model
        self.ingest = ingest_controller
        self.processor = ingest_controller.processor
        self.document_model = ingest_controller.document_model
        # Tells this process's worker that a job is waiting (None: no worker here).
        self.wake = wake
        self.logger = logging.getLogger("uvicorn.error")

    # ------------------------- staging folders -------------------------

    def new_staging_dir(self, prefix: str) -> str:
        """A new folder for the files a queued job will read."""
        path = os.path.join(self.jobs_dir, f"{prefix}-{uuid.uuid4().hex}")
        os.makedirs(path)
        return path

    def staging_path(self, name: str) -> str:
        return os.path.join(self.jobs_dir, os.path.basename(name))

    def _run_dir(self, job_id: int) -> str:
        """A job's folder for what it downloads (emptied at every run)."""
        path = self.staging_path(f"job-{job_id}")
        shutil.rmtree(path, ignore_errors=True)
        os.makedirs(path)
        return path

    def discard_files(self, job_id: int, payload: Optional[Dict[str, Any]]) -> None:
        """Delete a finished job's staging folders."""
        if payload and payload.get("work_dir"):
            shutil.rmtree(self.staging_path(payload["work_dir"]), ignore_errors=True)
        shutil.rmtree(self.staging_path(f"job-{job_id}"), ignore_errors=True)

    def clean_staging(self, older_than: float = ORPHAN_SECONDS) -> List[str]:
        """Delete staging folders no queued or running job needs (left by
        a crash), once older than ``older_than`` seconds (a request may be
        writing to a new one before its job exists)."""
        if not os.path.isdir(self.jobs_dir):
            return []
        needed = self.job_model.unfinished_staging_dirs()
        removed = []
        now = time.time()
        for name in os.listdir(self.jobs_dir):
            path = os.path.join(self.jobs_dir, name)
            if name in needed or not os.path.isdir(path):
                continue
            try:
                if now - os.path.getmtime(path) < older_than:
                    continue
            except OSError:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed.append(name)
        return removed

    # ------------------------- queueing -------------------------

    def enqueue(self, project_id: int, kind: JobKindEnum, payload: Dict[str, Any]) -> Job:
        job = self.job_model.create_job(project_id, kind, payload)
        self.logger.info(f"Queued job {job.job_id} ({job.kind}) for project {project_id}")
        if self.wake is not None:
            self.wake()
        return job

    def enqueue_received(self, project_id: int, kind: JobKindEnum,
                               items: List[ReceivedFile], chunking: Optional[dict],
                               work_dir: str) -> Job:
        """Queue processing of uploaded / text documents already created;
        their files stay in ``work_dir`` (a staging folder) until it ends."""
        root = os.path.realpath(work_dir)
        entries = []
        for item in items:
            path = None
            if item.path and os.path.realpath(item.path).startswith(root + os.sep):
                path = os.path.relpath(os.path.realpath(item.path), root)
            # A path outside work_dir is the kept original: process finds it.
            entries.append({"document_id": item.document.document_id,
                            "file_name": item.file_name, "path": path,
                            "file_size": item.file_size, "archive": item.archive,
                            "source_uri": item.source_uri, "replaces": item.replaces,
                            "chunking": item.chunking})
        payload = {"work_dir": os.path.basename(work_dir), "items": entries,
                   "chunking": chunking}
        return self.enqueue(project_id, kind, payload)

    def cancel(self, project_id: int, job_id: int) -> Optional[Job]:
        """Cancel a queued job (its files are deleted) or ask a running one
        to stop; None if the project has no such job."""
        job = self.job_model.request_cancel(project_id, job_id)
        if job is not None and job.worker_id is None and \
                job.status == JobStatusEnum.CANCELLED.value:
            self.discard_files(job.job_id, job.payload)
        return job

    # ------------------------- running -------------------------

    def run(self, run: JobRun) -> Dict[str, Any]:
        """Do the job; returns its result. Raises JobStopped when it stopped
        early, JobFailed (or anything else) when it failed."""
        runner = {
            JobKindEnum.UPLOAD.value: self._run_received,
            JobKindEnum.TEXT.value: self._run_received,
            JobKindEnum.URL.value: self._run_url,
            JobKindEnum.S3.value: self._run_s3,
            JobKindEnum.SYNC.value: self._run_sync,
            JobKindEnum.REINDEX.value: self._run_reindex,
            JobKindEnum.PROCESS.value: self._run_process,
        }.get(run.kind)
        if runner is None:
            raise JobFailed(f"Unknown job kind '{run.kind}'.")
        try:
            return runner(run)
        finally:
            shutil.rmtree(self.staging_path(f"job-{run.job_id}"), ignore_errors=True)

    def error_message(self, job_id: int, error: Exception) -> str:
        """What the job's ``error`` says: user errors as they are, provider
        and unexpected errors logged and summarized."""
        if isinstance(error, (JobFailed,) + USER_ERRORS):
            return str(error)
        if isinstance(error, EmbeddingError):
            self.logger.error(f"Job {job_id}: embedding failed: {error}")
            return "The embedding provider failed; see the server logs."
        if isinstance(error, LLMError):
            self.logger.error(f"Job {job_id}: the LLM failed: {error}")
            return "The LLM failed; see the server logs."
        self.logger.exception(f"Job {job_id} failed: {error}", exc_info=error)
        return f"The job failed ({type(error).__name__}); see the server logs."

    # Uploads and text: documents already created, files in the staging folder.

    def _received_item(self, run: JobRun, entry: Dict[str, Any], work_dir: str) -> ReceivedFile:
        document = self.document_model.get_document(run.project_id, entry["document_id"])
        path = os.path.join(work_dir, entry["path"]) if entry.get("path") else None
        item = ReceivedFile(entry["file_name"], UploadStatus.CREATED, path=path,
                            file_size=entry.get("file_size"), document=document,
                            archive=entry.get("archive"), source_uri=entry.get("source_uri"),
                            replaces=entry.get("replaces") or [],
                            chunking=entry.get("chunking"))
        if document is None:
            item.status = UploadStatus.REJECTED
            item.message = f"Document {entry['document_id']} was deleted before it was " \
                           "processed."
        elif document.status == DocumentStatusEnum.INDEXED.value:
            item.status = UploadStatus.INDEXED  # by an earlier run, or a request
        elif document.status == DocumentStatusEnum.FAILED.value and \
                document.job_id == run.job_id:
            item.status = UploadStatus.FAILED   # an earlier run of this job
            item.message = document.error
        return item

    def _run_received(self, run: JobRun) -> Dict[str, Any]:
        project = self.processor.get_project(run.project_id)
        work_dir = self.staging_path(run.payload["work_dir"])
        received = [self._received_item(run, entry, work_dir)
                    for entry in run.payload.get("items", [])]
        return self._process(run, project, received, run.payload.get("chunking"))

    def _process(self, run: JobRun, project: Project, received: List[ReceivedFile],
                       chunking: Optional[dict], report: Optional[IngestReport] = None,
                       process: bool = True, warnings: Sequence[str] = ()) -> Dict[str, Any]:
        """Process what was received (skipping what this job already did)
        and sum it up."""
        for item in received:
            document = item.document
            if item.status != UploadStatus.CREATED and document is not None and \
                    document.job_id == run.job_id and document.status in DONE:
                # Met again by a web / S3 import run again: done before.
                item.status = UploadStatus.INDEXED if document.status == \
                    DocumentStatusEnum.INDEXED.value else UploadStatus.FAILED
                item.message = document.error
        to_process = self.ingest.select_for_processing(received) if process else []
        progress = Progress(run, total=len(to_process))
        for item in received:
            if item.document is not None and item.document.job_id == run.job_id and \
                    item.status in (UploadStatus.INDEXED, UploadStatus.FAILED):
                progress.data["total"] += 1
                progress.count(item.document)
        progress.report()

        def result() -> Dict[str, Any]:
            data = {"counts": _counts([item.status for item in received]),
                    "results": [_item_summary(item) for item in received]}
            if report is not None:
                data["stats"] = report.stats
            data["warnings"] = list(warnings) + (report.warnings if report else [])
            return data

        if to_process and not self.ingest.process_received(
                project, received, chunking, run.should_stop, progress.document):
            raise JobStopped(result())
        return result()

    # Web pages, S3, sync: imported by the job (again, when it runs again).

    def _run_url(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.ingest_urls(run.project_id, payload["urls"],
                                         CrawlOptions(**payload.get("crawl", {})),
                                         self._run_dir(run.job_id), payload.get("metadata"),
                                         payload["on_conflict"])
        return self._process(run, project, report.results, payload.get("chunking"), report,
                             payload.get("process", True), payload.get("warnings", []))

    def _run_s3(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.ingest_s3(run.project_id, payload["bucket"],
                                       self._run_dir(run.job_id), payload.get("prefix", ""),
                                       payload.get("keys"), payload.get("include", []),
                                       payload.get("exclude", []), payload.get("max_objects"),
                                       payload.get("metadata"), payload["on_conflict"])
        return self._process(run, project, report.results, payload.get("chunking"), report,
                             payload.get("process", True))

    def _run_sync(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.sync(project, self._run_dir(run.job_id),
                                  payload.get("document_ids"),
                                  payload.get("delete_missing", False))
        return self._process(run, project, report.results, None, report)

    # Re-processing documents the project has.

    def _run_reindex(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        documents = [d for d in self.document_model.get_documents(payload["document_ids"])
                     if d.project_id == run.project_id]
        done = [d for d in documents if d.job_id == run.job_id and d.status in DONE]
        todo = [d for d in documents if not (d.job_id == run.job_id and d.status in DONE)]
        progress = Progress(run, total=len(documents))
        for document in done:
            progress.count(document)
        progress.report()
        results = self.processor.run_reindex(project, todo, payload.get("chunking"),
                                             payload.get("reload", False),
                                             payload.get("force", False),
                                             run.should_stop, progress.document)
        finished = done + results
        result = {"counts": _counts([d.status for d in finished]),
                  "results": [_document_summary(d) for d in finished]}
        if len(results) < len(todo):
            raise JobStopped(result)
        return result

    def _run_process(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        document = self.processor.get_document(run.project_id, payload["document_id"])
        if document.job_id == run.job_id and document.status in DONE:
            pass  # an earlier run of this job processed it
        else:
            run.report({"stage": "processing", "total": 1, "done": 0})
            try:
                document = self.processor.process(project, document, None,
                                                  payload.get("chunking"),
                                                  payload.get("reload", False),
                                                  payload.get("force", False))
            except DocumentBusyError:
                raise
            except Exception:
                # Recorded on the document by ``process``.
                document = self.processor.get_document(run.project_id, document.document_id)
        result = {"document": _document_summary(document)}
        if document.status != DocumentStatusEnum.INDEXED.value or (
                document.error or "").startswith("Re-processing failed"):
            raise JobFailed(document.error or "Processing failed.", result)
        return result


def crawl_payload(crawl: CrawlOptions) -> Dict[str, Any]:
    return asdict(crawl)
