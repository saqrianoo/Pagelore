"""Background jobs: what a request queues (``enqueue``) and how a worker runs
each kind of job (``run``).

A job's payload holds what it needs to run again from the start: the
request's options, and for uploads and text the documents already created
and the folder (under ``assets/jobs``) holding their files. Running again is
safe: documents this job already indexed (``documents.job_id``) are not
processed twice (those it failed on are tried again), and web / S3 imports
find what they stored before (duplicate, unchanged).

Synchronous: routes call it from the threadpool, workers from their threads.
"""
import logging
import os
import shutil
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from .DataController import ReceivedFile, UploadStatus
from .IngestController import IngestController, IngestReport
from .BaseController import BaseController
from .GraphController import GraphBuildRunningError, GraphController, graph_settings
from .ProcessController import DocumentBusyError, JobLostError
from .UserErrors import USER_ERRORS
from models import JobModel
from models.access import Access
from models.db_schemes import Document, Job, Project
from models.enums import DocumentStatusEnum, JobKindEnum, JobStatusEnum
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.llm.LLMInterface import LLMError
from stores.sources.web import CrawlOptions

# Staging folders no unfinished job names are deleted after this long.
ORPHAN_SECONDS = 3600

# An import reports how far it got (which also notices a cancel request) at
# most this often.
IMPORT_REPORT_SECONDS = 1.0


def _payload_access(payload: Dict[str, Any]) -> Optional[Access]:
    """A URL / S3 job's access (None: keep each document's previous access,
    as for jobs queued before access lists existed)."""
    value = payload.get("access")
    return Access.from_dict(value) if value is not None else None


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
    # This run's own folder under ``job-<id>`` (a run that lost the job may
    # still be working in its folder).
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    # A document it processed failed, or kept its index with the failure
    # noted (the worker requeues a job broken by its shutdown).
    broken: bool = False
    # The progress a previous attempt stored (a retry resumes from it).
    progress: Dict[str, Any] = field(default_factory=dict)

    def importing(self) -> Callable[[], bool]:
        """``should_stop`` for an import, checked before each page, object
        or document: also reports how far it got (which notices a cancel
        request), at most every ``IMPORT_REPORT_SECONDS``."""
        imported = 0
        reported: Optional[float] = None

        def stop() -> bool:
            nonlocal imported, reported
            now = time.monotonic()
            if reported is None or now - reported >= IMPORT_REPORT_SECONDS:
                reported = now
                self.report({"stage": "importing", "imported": imported})
            imported += 1
            return self.should_stop()

        return stop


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
        """A document this run processed."""
        if document.status != DocumentStatusEnum.INDEXED.value or document.error:
            self.run.broken = True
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


def done_by(run: JobRun, document: Optional[Document]) -> bool:
    """An earlier run of this job indexed the document (a failure noted on
    it, or a document it failed on, is processed again)."""
    return document is not None and document.job_id == run.job_id and \
        document.status == DocumentStatusEnum.INDEXED.value and not document.error


class JobController(BaseController):

    def __init__(self, job_model: JobModel, ingest_controller: IngestController,
                       wake: Optional[Callable[[], None]] = None,
                       graph_controller: Optional[GraphController] = None):
        super().__init__()
        self.job_model = job_model
        self.ingest = ingest_controller
        self.processor = ingest_controller.processor
        self.document_model = ingest_controller.document_model
        # Tells this process's worker that a job is waiting (None: no worker here).
        self.wake = wake
        self.graph = graph_controller
        self.logger = logging.getLogger("uvicorn.error")

    # ------------------------- staging folders -------------------------

    def new_staging_dir(self, prefix: str) -> str:
        """A new folder for the files a queued job will read."""
        path = os.path.join(self.jobs_dir, f"{prefix}-{uuid.uuid4().hex}")
        os.makedirs(path)
        return path

    def staging_path(self, name: str) -> str:
        return os.path.join(self.jobs_dir, os.path.basename(name))

    def _run_dir(self, run: JobRun) -> str:
        """The folder this run downloads into: ``job-<id>/<run_id>``
        (deleted when the run ends; ``job-<id>`` when the job finishes)."""
        path = os.path.join(self.staging_path(f"job-{run.job_id}"), run.run_id)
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

    def enqueue_graph_build(self, project_id: int, rebuild: bool = False) -> Job:
        """Queue a graph build; GraphBuildRunningError when one is queued
        or running (checked and queued atomically)."""
        job, created = self.job_model.create_unique_job(
            project_id, JobKindEnum.GRAPH, {"rebuild": rebuild},
            blocking=(JobStatusEnum.QUEUED, JobStatusEnum.RUNNING))
        if not created:
            raise GraphBuildRunningError(project_id, job.job_id)
        self.logger.info(f"Queued job {job.job_id} (graph) for project {project_id}")
        if self.wake is not None:
            self.wake()
        return job

    def queue_auto_graph_build(self, project_id: int) -> Optional[Job]:
        """After ingestion: queue a build of the new chunks when the
        project's graph has ``auto_build`` on and chunks are pending. Not
        when a build is already queued (it will see them); a running one
        may have passed them, so one more is queued behind it. Never
        raises: a failure is logged (the ingestion itself succeeded)."""
        if self.graph is None:
            return None
        try:
            project = self.processor.get_project(project_id)
            settings = graph_settings(project)
            if not (settings.enabled and settings.auto_build):
                return None
            if self.graph.graph_model.count_pending(project_id) == 0:
                return None
            job, created = self.job_model.create_unique_job(
                project_id, JobKindEnum.GRAPH, {"rebuild": False, "auto": True},
                blocking=(JobStatusEnum.QUEUED,))
        except Exception as error:
            self.logger.warning(f"Project {project_id}: could not queue the automatic graph "
                                f"build: {type(error).__name__}: {error}")
            return None
        if not created:
            return None
        self.logger.info(f"Queued job {job.job_id} (automatic graph build) for project "
                         f"{project_id}")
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
            JobKindEnum.GRAPH.value: self._run_graph,
        }.get(run.kind)
        if runner is None:
            raise JobFailed(f"Unknown job kind '{run.kind}'.")
        try:
            return runner(run)
        finally:
            shutil.rmtree(os.path.join(self.staging_path(f"job-{run.job_id}"), run.run_id),
                          ignore_errors=True)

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

    @staticmethod
    def _received_item(entry: Dict[str, Any], document: Optional[Document],
                       work_dir: str) -> ReceivedFile:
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
        return item

    def _run_received(self, run: JobRun) -> Dict[str, Any]:
        project = self.processor.get_project(run.project_id)
        work_dir = self.staging_path(run.payload["work_dir"])
        entries = run.payload.get("items", [])
        documents = {d.document_id: d for d in self.document_model.get_documents(
            [entry["document_id"] for entry in entries]) if d.project_id == run.project_id}
        received = [self._received_item(entry, documents.get(entry["document_id"]), work_dir)
                    for entry in entries]
        return self._process(run, project, received, run.payload.get("chunking"))

    def _process(self, run: JobRun, project: Project, received: List[ReceivedFile],
                       chunking: Optional[dict], report: Optional[IngestReport] = None,
                       process: bool = True, warnings: Sequence[str] = ()) -> Dict[str, Any]:
        """Process what was received (skipping what this job already did)
        and sum it up."""
        done = [item for item in received if done_by(run, item.document)]
        for item in done:
            # Indexed by an earlier run (met again by a web / S3 import).
            item.status = UploadStatus.INDEXED
        to_process = self.ingest.select_for_processing(received) if process else []
        progress = self._progress(run, [item.document for item in done], len(to_process))

        def result() -> Dict[str, Any]:
            data = {"counts": dict(Counter(item.status for item in received)),
                    "results": [_item_summary(item) for item in received]}
            if report is not None:
                data["stats"] = report.stats
            data["warnings"] = list(warnings) + (report.warnings if report else [])
            return data

        if report is not None and report.stopped:  # cancelled (or stopping) mid-import
            raise JobStopped(result())
        if to_process and not self.ingest.process_received(
                project, received, chunking, run.should_stop, progress.document):
            raise JobStopped(result())
        return result()

    @staticmethod
    def _progress(run: JobRun, done: List[Document], todo: int) -> Progress:
        """The progress of a run: ``done`` (by an earlier run) counted, and
        ``todo`` documents to go; reported."""
        progress = Progress(run, total=len(done) + todo)
        for document in done:
            progress.count(document)
        progress.report()
        return progress

    # Web pages, S3, sync: imported by the job (again, when it runs again).

    def _run_url(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.ingest_urls(run.project_id, payload["urls"],
                                         CrawlOptions(**payload.get("crawl", {})),
                                         self._run_dir(run), payload.get("metadata"),
                                         payload["on_conflict"], should_stop=run.importing(),
                                         access=_payload_access(payload))
        return self._process(run, project, report.results, payload.get("chunking"), report,
                             payload.get("process", True), payload.get("warnings", []))

    def _run_s3(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.ingest_s3(run.project_id, payload["bucket"],
                                       self._run_dir(run), payload.get("prefix", ""),
                                       payload.get("keys"), payload.get("include", []),
                                       payload.get("exclude", []), payload.get("max_objects"),
                                       payload.get("metadata"), payload["on_conflict"],
                                       should_stop=run.importing(),
                                       access=_payload_access(payload))
        return self._process(run, project, report.results, payload.get("chunking"), report,
                             payload.get("process", True))

    def _run_sync(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        run.report({"stage": "importing"})
        report = self.ingest.sync(project, self._run_dir(run), payload.get("document_ids"),
                                  payload.get("delete_missing", False),
                                  should_stop=run.importing())
        return self._process(run, project, report.results, None, report)

    # Re-processing documents the project has.

    def _run_reindex(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        found = {d.document_id: d for d in self.document_model.get_documents(
            payload["document_ids"]) if d.project_id == run.project_id}
        documents = [found[i] for i in payload["document_ids"] if i in found]  # in order
        done = [d for d in documents if done_by(run, d)]
        todo = [d for d in documents if not done_by(run, d)]
        progress = self._progress(run, done, len(todo))
        results = self.processor.run_reindex(project, todo, payload.get("chunking"),
                                             payload.get("reload", False),
                                             payload.get("force", False),
                                             run.should_stop, progress.document)
        latest = {d.document_id: d for d in done + results}
        finished = [latest[d.document_id] for d in documents if d.document_id in latest]
        result = {"counts": dict(Counter(d.status for d in finished)),
                  "results": [_document_summary(d) for d in finished]}
        if len(results) < len(todo):
            raise JobStopped(result)
        return result

    def _run_process(self, run: JobRun) -> Dict[str, Any]:
        payload = run.payload
        project = self.processor.get_project(run.project_id)
        document = self.processor.get_document(run.project_id, payload["document_id"])
        if not done_by(run, document):  # else an earlier run of this job did it
            # Options it cannot use fail the job (``process`` would raise them
            # before recording anything on the document).
            self.processor.chunking_config(project, payload.get("chunking"))
            run.report({"stage": "processing", "total": 1, "done": 0})
            if run.should_stop():
                raise JobStopped({"document": _document_summary(document)})
            try:
                document = self.processor.process(project, document, None,
                                                  payload.get("chunking"),
                                                  payload.get("reload", False),
                                                  payload.get("force", False))
            except (DocumentBusyError, JobLostError):
                raise
            except Exception:
                # Recorded on the document by ``process``.
                document = self.processor.get_document(run.project_id, document.document_id)
        result = {"document": _document_summary(document)}
        if document.status != DocumentStatusEnum.INDEXED.value or (
                document.error or "").startswith("Re-processing failed"):
            raise JobFailed(document.error or "Processing failed.", result)
        return result

    # Building the project's knowledge graph.

    def _run_graph(self, run: JobRun) -> Dict[str, Any]:
        """Extract the chunks not extracted yet. Running again goes on
        where the last run stopped (extracted chunks are stored per batch);
        a ``rebuild`` retried after it cleared the graph (its progress says
        ``cleared``) does not clear it again."""
        if self.graph is None:
            raise JobFailed("This worker can not build knowledge graphs.")
        result = self.graph.build(run.project_id, run.payload.get("rebuild", False),
                                  should_stop=run.should_stop, report=run.report,
                                  cleared=bool(run.progress.get("cleared")))
        if result.pop("stopped"):
            raise JobStopped(result)
        return result
