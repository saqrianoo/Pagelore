"""Documents from text / JSON, web pages (a URL or a whole site) and S3, and
re-syncing web and S3 documents with their source."""
import shutil
import tempfile
from collections import Counter
from dataclasses import asdict
from typing import Annotated, Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Path
from starlette.concurrency import run_in_threadpool

from controllers import IngestController, IngestReport, JobController, ReceivedFile
from controllers.IngestController import TextItem
from models.db_schemes import Project
from models.access import Access
from models.enums import JobKindEnum
from models.metadata_filter import validate_metadata
from stores.sources.web import CrawlOptions
from .auth import Authorize
from .dependencies import get_ingest_controller, get_job_controller
from .errors import ingestion_http_errors
from .schemas.data import UploadResponse
from .schemas.access import DocumentAccess
from .schemas.ingest import S3IngestRequest, SyncRequest, TextIngestRequest, UrlIngestRequest

ingest_router = APIRouter(
    prefix="/api/v1/projects",
    tags=["api_v1", "projects"],
    dependencies=[Depends(Authorize())],
)

Ingest = Annotated[IngestController, Depends(get_ingest_controller)]
Jobs = Annotated[JobController, Depends(get_job_controller)]
ProjectId = Annotated[int, Path(ge=1)]

INGEST_RESPONSES = {
    400: {"description": "A bad URL, key or option."},
    403: {"description": "The URL or bucket is not allowed (private network, S3_BUCKETS)."},
    404: {"description": "Project not found."},
    409: {"description": "The source is not available here (e.g. boto3 not installed)."},
    422: {"description": "Invalid chunking options."},
    502: {"description": "The source failed (HTTP error, S3 error)."},
}


def to_access(*parts: Optional[DocumentAccess]) -> Optional[Access]:
    """The first access given (an item's over its request's), or None (a
    new version keeps the previous version's)."""
    for part in parts:
        if part is not None:
            return part.to_access()
    return None


def access_payload(access: Optional[Access]) -> Optional[dict]:
    """How a background job's payload keeps the access (JSON)."""
    return access.to_dict() if access is not None else None


def merge_metadata(*parts: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Later parts win; None when every part is None (a new version then
    keeps the previous version's metadata)."""
    if all(part is None for part in parts):
        return None
    merged: Dict[str, Any] = {}
    for part in parts:
        merged.update(part or {})
    return validate_metadata(merged)


def _response(project_id: int, results: List[ReceivedFile], processing: str,
              report: Optional[IngestReport] = None, job_id: Optional[int] = None) -> dict:
    return {
        "project_id": project_id,
        "results": [item.to_dict() for item in results],
        "counts": dict(Counter(item.status for item in results)),
        "processing": processing,
        "job_id": job_id,
        "stats": report.stats if report else {},
        "warnings": report.warnings if report else [],
    }


def make_work_dir(jobs: JobController, background: bool, prefix: str) -> str:
    """Where received files wait: a staging folder a background job reads
    (under assets/jobs, so it survives a restart), else a temporary one."""
    if background:
        return jobs.new_staging_dir(prefix)
    return tempfile.mkdtemp(prefix=f"pagelore-{prefix}-")


async def finish_ingest(ingest: IngestController, project: Project,
                        received: List[ReceivedFile], process: bool, background: bool,
                        chunking: Optional[dict], work_dir: str,
                        jobs: Optional[JobController] = None,
                        kind: JobKindEnum = JobKindEnum.UPLOAD) -> Tuple[str, Optional[int]]:
    """Process what was received, inline or as a background job (which
    deletes ``work_dir`` when it ends); returns the processing mode and the
    job's id. Deletes ``work_dir`` itself unless a job will. Inline
    processing queues the graph's automatic build (``auto_build``); a job
    does that when it ends."""
    to_process = ingest.select_for_processing(received) if process else []
    if to_process and background:
        try:
            job = await run_in_threadpool(jobs.enqueue_received, project.project_id, kind,
                                          to_process, chunking, work_dir)
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        return "background", job.job_id
    try:
        if to_process:
            await run_in_threadpool(ingest.process_received, project, received, chunking)
            if jobs is not None:
                await run_in_threadpool(jobs.queue_auto_graph_build, project.project_id)
            return "inline", None
        return "none", None
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def _start(ingest: IngestController, project_id: int, chunking) -> tuple:
    """The project and the request's chunking options (checked before
    anything is stored)."""
    project = await run_in_threadpool(ingest.processor.get_project, project_id)
    options = chunking.to_options() if chunking else None
    ingest.processor.chunking_config(project, options)
    return project, options


@ingest_router.post("/{project_id}/documents/text", response_model=UploadResponse,
                    responses=INGEST_RESPONSES)
async def ingest_text(project_id: ProjectId, request: TextIngestRequest, ingest: Ingest,
                      jobs: Jobs):
    """Text, Markdown, HTML or JSON sent in the request: each item becomes a
    document. Sending an item again with the same ``external_id`` (or
    ``file_name``) and other content makes a new version of it."""
    with ingestion_http_errors("Text ingest"):
        project, options = await _start(ingest, project_id, request.chunking)
        items = []
        for item in request.items:
            is_json = "json_value" in item.model_fields_set
            items.append(TextItem(
                content=ingest.json_text(item.json_value) if is_json else item.text,
                format="json" if is_json else item.format,
                file_name=item.file_name, external_id=item.external_id,
                metadata=merge_metadata(request.metadata, item.metadata),
                access=to_access(item.access, request.access)))
        work_dir = make_work_dir(jobs, request.background, "text")
        try:
            received = await run_in_threadpool(ingest.ingest_text, project_id, items, work_dir,
                                               request.on_conflict)
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        mode, job_id = await finish_ingest(ingest, project, received, request.process,
                                           request.background, options, work_dir, jobs,
                                           JobKindEnum.TEXT)
    return _response(project_id, received, mode, job_id=job_id)


@ingest_router.post("/{project_id}/documents/url", response_model=UploadResponse,
                    responses=INGEST_RESPONSES)
async def ingest_urls(project_id: ProjectId, request: UrlIngestRequest, ingest: Ingest,
                      jobs: Jobs):
    """Fetch web pages or files (any supported type), each becoming a
    document keyed by its URL. With ``max_depth`` the links of HTML pages
    are followed (same site by default), and with ``use_sitemaps`` (or a
    sitemap URL) the sites' sitemaps are read: a whole site is imported, up
    to ``max_pages``. Pages fetched before are asked for with their ETag /
    Last-Modified and only re-imported when they changed.

    URLs on private networks are refused (unless URL_ALLOW_PRIVATE_NETWORKS),
    robots.txt is obeyed (unless ``respect_robots_txt`` is false), and
    requests are spaced by URL_CRAWL_DELAY_MS.

    ``background`` returns at once with a ``job_id`` to poll (GET
    .../jobs/{job_id}); the documents appear in the project as they are
    stored."""
    settings = ingest.settings
    warnings: List[str] = []
    limit = settings.URL_MAX_PAGES
    max_pages = request.max_pages or limit
    if max_pages > limit:
        warnings.append(f"max_pages was lowered to {limit} (URL_MAX_PAGES).")
        max_pages = limit
    crawl = CrawlOptions(max_depth=request.max_depth, max_pages=max_pages,
                         same_domain=request.same_domain, include=list(request.include),
                         exclude=list(request.exclude), use_sitemaps=request.use_sitemaps,
                         respect_robots_txt=request.respect_robots_txt)
    with ingestion_http_errors("URL ingest"):
        project, options = await _start(ingest, project_id, request.chunking)
        seeds = ingest.check_urls(request.urls)  # refuse bad URLs before fetching
        if request.background:
            job = await run_in_threadpool(jobs.enqueue, project_id, JobKindEnum.URL, {
                "urls": seeds, "crawl": asdict(crawl), "metadata": request.metadata,
                "access": access_payload(to_access(request.access)),
                "on_conflict": request.on_conflict, "process": request.process,
                "chunking": options, "warnings": warnings})
            return {**_response(project_id, [], "background", job_id=job.job_id),
                    "warnings": warnings}
        work_dir = tempfile.mkdtemp(prefix="pagelore-url-")
        try:
            report = await run_in_threadpool(ingest.ingest_urls, project_id, seeds, crawl,
                                             work_dir, request.metadata, request.on_conflict,
                                             access=to_access(request.access))
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        report.warnings = warnings + report.warnings
        mode, _ = await finish_ingest(ingest, project, report.results, request.process, False,
                                      options, work_dir, jobs)
    return _response(project_id, report.results, mode, report)


@ingest_router.post("/{project_id}/documents/s3", response_model=UploadResponse,
                    responses=INGEST_RESPONSES)
async def ingest_s3(project_id: ProjectId, request: S3IngestRequest, ingest: Ingest,
                    jobs: Jobs):
    """Import S3 objects (or from S3-compatible storage) under ``prefix``, or
    exactly ``keys``; each becomes a document keyed ``s3://bucket/key``.
    Objects whose ETag did not change since they were imported are not
    downloaded again. Credentials come from the server's S3_* settings;
    S3_BUCKETS limits the buckets."""
    with ingestion_http_errors("S3 ingest"):
        project, options = await _start(ingest, project_id, request.chunking)
        reader = await run_in_threadpool(ingest.s3_reader)
        reader.check_bucket(request.bucket)
        if request.background:
            job = await run_in_threadpool(jobs.enqueue, project_id, JobKindEnum.S3, {
                "bucket": request.bucket, "prefix": request.prefix,
                "keys": list(request.keys) if request.keys is not None else None,
                "include": list(request.include), "exclude": list(request.exclude),
                "max_objects": request.max_objects, "metadata": request.metadata,
                "access": access_payload(to_access(request.access)),
                "on_conflict": request.on_conflict, "process": request.process,
                "chunking": options})
            return _response(project_id, [], "background", job_id=job.job_id)
        work_dir = tempfile.mkdtemp(prefix="pagelore-s3-")
        try:
            report = await run_in_threadpool(
                lambda: ingest.ingest_s3(project_id, request.bucket, work_dir, request.prefix,
                                         request.keys, request.include, request.exclude,
                                         request.max_objects, request.metadata,
                                         request.on_conflict, reader=reader,
                                         access=to_access(request.access)))
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        mode, _ = await finish_ingest(ingest, project, report.results, request.process, False,
                                      options, work_dir, jobs)
    return _response(project_id, report.results, mode, report)


@ingest_router.post("/{project_id}/sync", response_model=UploadResponse,
                    responses=INGEST_RESPONSES)
async def sync_project(project_id: ProjectId, request: SyncRequest, ingest: Ingest,
                       jobs: Jobs):
    """Re-read the project's web and S3 documents (or ``document_ids``):
    unchanged ones stay (``unchanged``); changed ones get a new version,
    indexed with the chunking options of the version it replaces, which is
    then deleted; gone ones (HTTP 404 / 410, no such key) are ``missing``, or
    ``deleted`` with ``delete_missing``. New pages or objects are not
    discovered: import the URL / prefix again for that."""
    with ingestion_http_errors("Sync"):
        project = await run_in_threadpool(ingest.processor.get_project, project_id)
        if request.background:
            job = await run_in_threadpool(jobs.enqueue, project_id, JobKindEnum.SYNC, {
                "document_ids": list(request.document_ids)
                if request.document_ids is not None else None,
                "delete_missing": request.delete_missing})
            return _response(project_id, [], "background", job_id=job.job_id)
        work_dir = tempfile.mkdtemp(prefix="pagelore-sync-")
        try:
            report = await run_in_threadpool(ingest.sync, project, work_dir,
                                             request.document_ids, request.delete_missing)
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        mode, _ = await finish_ingest(ingest, project, report.results, True, False, None,
                                      work_dir, jobs)
    return _response(project_id, report.results, mode, report)
