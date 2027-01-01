import json
import logging
import shutil
from collections import Counter
from datetime import datetime
from typing import Annotated, Dict, List, Literal, Optional, Tuple

from fastapi import (APIRouter, Depends, File, Form, HTTPException, Path, Query,
                     Response, UploadFile, status)
from starlette.concurrency import run_in_threadpool

from controllers import (AccessController, IndexState, IngestController, JobController,
                         ProcessController, ProjectController)
from controllers.ProcessController import DocumentNotFoundError
from models.DocumentModel import (DocumentFilters, DocumentSource, created_range,
                                  is_current)
from models.access import MAX_REQUEST_GROUPS, Access, Viewer
from models.db_schemes import Document
from models.enums import DocumentSourceEnum, DocumentStatusEnum, JobKindEnum
from models.metadata_filter import parse_metadata_json, validate_metadata_filter
from stores.loaders.LoaderFactory import is_archive
from .auth import Authorize, CurrentPrincipal
from .data import chunking_form
from .dependencies import (get_access_controller, get_ingest_controller, get_job_controller,
                           get_process_controller, get_project_controller)
from .errors import ingestion_http_errors
from .ingest import finish_ingest, make_work_dir
from .schemas.data import (
    ChunkingOptions,
    ChunkListResponse,
    CreateProjectRequest,
    DocumentCountsResponse,
    DocumentListResponse,
    DocumentResponse,
    IndexStatusResponse,
    ParentChunkListResponse,
    PreviewRequest,
    PreviewResponse,
    ProcessRequest,
    ProjectListResponse,
    ProjectResponse,
    ReindexRequest,
    ReindexResponse,
    UpdateProjectRequest,
    UploadResponse,
)
from .schemas.access import ACCESS_DESCRIPTION, SetAccessRequest, SetAccessResponse
from .schemas.ingest import ON_CONFLICT_DESCRIPTION, OnConflict, UpdateDocumentRequest

logger = logging.getLogger("pagelore.projects")

projects_router = APIRouter(
    prefix="/api/v1/projects",
    tags=["api_v1", "projects"],
    dependencies=[Depends(Authorize())],
)

Projects = Annotated[ProjectController, Depends(get_project_controller)]
Processor = Annotated[ProcessController, Depends(get_process_controller)]
Ingest = Annotated[IngestController, Depends(get_ingest_controller)]
Jobs = Annotated[JobController, Depends(get_job_controller)]
Permissions = Annotated[AccessController, Depends(get_access_controller)]
ProjectId = Annotated[int, Path(ge=1)]
DocumentId = Annotated[int, Path(ge=1)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=200)]
AsUser = Annotated[Optional[str], Query(
    alias="user", min_length=1, max_length=256,
    description="Read as this user: only documents they may see (their stored groups "
                "count). A key bound to a user always reads as that user.")]
AsGroups = Annotated[Optional[List[str]], Query(
    alias="groups", max_length=MAX_REQUEST_GROUPS,
    description="Read as members of these groups (repeat the parameter), with or without "
                "user.")]

PROJECT_NOT_FOUND = {404: {"description": "Project not found."}}
DOCUMENT_NOT_FOUND = {404: {"description": "Project or document not found."}}
READ_AS = {403: {"description": "A key bound to a user sent another user or groups."}}


# ------------------------- projects -------------------------

@projects_router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED,
                      responses={409: {"description": "The name is taken, or the named "
                                                      "collection belongs to another embedding "
                                                      "model."}})
async def create_project(request: CreateProjectRequest, projects: Projects,
                         principal: CurrentPrincipal):
    """Create a project and its vector DB collection (for the configured
    embedding model). Keys limited to projects can't create one."""
    if not principal.all_projects:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This key is limited to some projects, so it can't create "
                                   "projects.")
    with ingestion_http_errors("Create project"):
        project = await projects.create_project(
            project_name=request.project_name,
            description=request.description,
            collection_name=request.collection_name,
            chunking=request.chunking.to_options() if request.chunking else None,
            text_search_language=request.text_search_language,
            graph=request.graph.to_options() if request.graph is not None else None,
        )
    return project.to_dict()


@projects_router.get("", response_model=ProjectListResponse)
async def list_projects(projects: Projects, principal: CurrentPrincipal, page: Page = 1,
                        page_size: PageSize = 50):
    """The projects, newest first (for a key limited to projects, only
    those)."""
    allowed = None if principal.all_projects else sorted(principal.project_ids)
    with ingestion_http_errors("List projects"):
        items, total = await projects.list_projects(page, page_size, allowed)
    return {"projects": [p.to_dict() for p in items], "total": total,
            "page": page, "page_size": page_size}


@projects_router.get("/{project_id}", response_model=ProjectResponse, responses=PROJECT_NOT_FOUND)
async def get_project(project_id: ProjectId, projects: Projects):
    with ingestion_http_errors("Get project"):
        project = await projects.get_project(project_id)
    return project.to_dict()


@projects_router.patch("/{project_id}", response_model=ProjectResponse,
                       responses={**PROJECT_NOT_FOUND, 409: {"description": "The name is taken."}})
async def update_project(project_id: ProjectId, request: UpdateProjectRequest,
                         projects: Projects):
    """Rename a project, or change its description, default chunking
    (existing documents keep their chunks until re-processed), keyword
    index language (the chunks' full-text index is rebuilt at once) or
    knowledge graph settings."""
    with ingestion_http_errors("Update project"):
        project = await projects.update_project(
            project_id,
            project_name=request.project_name,
            description=request.description,
            chunking=request.chunking.to_options() if request.chunking is not None else None,
            text_search_language=request.text_search_language,
            graph=request.graph.to_options() if request.graph is not None else None,
        )
    return project.to_dict()


@projects_router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT,
                        responses=PROJECT_NOT_FOUND)
async def delete_project(project_id: ProjectId, projects: Projects):
    """Delete a project with its documents, chunks, vectors and kept files
    (its collection too, unless another project shares it)."""
    with ingestion_http_errors("Delete project"):
        await projects.delete_project(project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------- index state / re-indexing -------------------------

@projects_router.get("/{project_id}/index", response_model=IndexStatusResponse,
                     responses=PROJECT_NOT_FOUND)
async def index_status(project_id: ProjectId, processor: Processor):
    """Whether the project's collection fits the configured vector DB and
    embedding model, and how many documents are indexed into it, stale
    (indexed into another collection: the vector DB or model changed, or the
    collection was recreated) or failed. Fix it with POST .../reindex."""
    with ingestion_http_errors("Index status"):
        project = await run_in_threadpool(processor.get_project, project_id)
        state = await run_in_threadpool(processor.index_state, project)
    return state.to_dict()


@projects_router.post("/{project_id}/reindex", response_model=ReindexResponse, responses={
    **PROJECT_NOT_FOUND,
    409: {"description": "The collection is shared with other projects (recreate_shared)."},
    422: {"description": "Invalid chunking options."},
    502: {"description": "The embedding provider failed."}})
async def reindex_project(project_id: ProjectId, request: ReindexRequest,
                          processor: Processor, jobs: Jobs):
    """Bring the project's index in line with the configured vector DB and
    embedding model, after changing either:

    1. the collection is created if the vector DB lacks it, or recreated
       (its vectors dropped) if it belongs to another embedding model;
    2. every document not indexed into it (stale or failed; with ``all``,
       every processed one) is re-chunked and re-embedded from its stored
       text (``reload``: from the kept file), keeping the chunking options it
       was indexed with unless ``chunking`` is given.

    Documents only stored (``process=false``) are left alone. With
    ``background``, step 2 runs as a job (``job_id``)."""
    options = request.chunking.to_options() if request.chunking else None
    with ingestion_http_errors("Re-index"):
        project = await run_in_threadpool(processor.get_project, project_id)
        plan = await run_in_threadpool(processor.prepare_reindex, project, request.all,
                                       options, request.force, request.recreate_shared)
        targets = plan["targets"]
        response = {"project_id": project_id, "collection": plan["collection"],
                    "processing": "none", "targets": len(targets), "counts": {},
                    "results": [], "skipped": plan["skipped"], "index": None,
                    "job_id": None}
        if targets and request.background:
            job = await run_in_threadpool(jobs.enqueue, project_id, JobKindEnum.REINDEX, {
                "document_ids": [d.document_id for d in targets], "chunking": options,
                "reload": request.reload, "force": request.force})
            response["processing"] = "background"
            response["job_id"] = job.job_id
            return response
        if targets:
            documents = await run_in_threadpool(processor.run_reindex, project, targets,
                                                options, request.reload, request.force)
            await run_in_threadpool(jobs.queue_auto_graph_build, project_id)
            response["processing"] = "inline"
            response["results"] = [{"document_id": d.document_id, "file_name": d.file_name,
                                    "status": d.status, "chunk_count": d.chunk_count,
                                    "error": d.error} for d in documents]
            response["counts"] = dict(Counter(d.status for d in documents))
        state = await run_in_threadpool(processor.index_state, project)
        response["index"] = state.to_dict()
    return response


# ------------------------- documents -------------------------

def _document_dict(document: Document, state: Optional[IndexState],
                   with_sections: bool = False, viewer: Optional[Viewer] = None,
                   replaced_by: Optional[Dict[int, List[dict]]] = None) -> dict:
    """A document with ``stale`` (unknown, so null, when the vector DB can
    not be reached) and what replaces it (from ``_replaced_by``). Restricted
    callers don't see who else may read it."""
    data = document.to_dict(with_sections=with_sections)
    if replaced_by is not None:
        data["replaced_by"] = replaced_by.get(document.document_id, [])
    if viewer is not None:
        data["access"] = None
    if document.status == DocumentStatusEnum.INDEXED.value and state is not None:
        data["stale"] = not is_current(document, state.collection_id)
    return data


async def _replaced_by(processor: ProcessController, documents: List[Document],
                       viewer: Optional[Viewer] = None) -> Dict[int, List[dict]]:
    """The current documents that replace each of these, of those the viewer
    may see."""
    return await run_in_threadpool(processor.document_model.replaced_by, documents,
                                   viewer.principals if viewer else None)


async def _visible_document(processor: ProcessController, project_id: int, document_id: int,
                            viewer: Optional[Viewer]) -> Document:
    """The document, or DocumentNotFoundError when the viewer may not see
    it (so restricted callers can't tell hidden documents from missing
    ones)."""
    document = await run_in_threadpool(processor.get_document, project_id, document_id)
    if viewer is not None and not viewer.can_see(document.acl):
        raise DocumentNotFoundError(document_id)
    return document


def _parse_access(value: Optional[str]) -> Optional[Access]:
    if value is None or not value.strip():
        return None
    try:
        return Access.from_dict(json.loads(value))
    except json.JSONDecodeError as error:
        raise ValueError(f"access is not valid JSON: {error}")


@projects_router.post("/{project_id}/documents", response_model=UploadResponse,
                      responses={**PROJECT_NOT_FOUND,
                                 400: {"description": "Bad metadata or access, or "
                                                      "external_id with several files."},
                                 422: {"description": "Invalid chunking options."}})
async def upload_documents(
    project_id: ProjectId,
    files: Annotated[List[UploadFile], File(description="Any supported file type; ZIP and TAR "
                                                        "archives are expanded.")],
    chunking: Annotated[ChunkingOptions, Depends(chunking_form)],
    ingest: Ingest,
    jobs: Jobs,
    process: Annotated[bool, Form(description="Extract, chunk and index the files "
                                              "(false: only store them).")] = True,
    background: Annotated[bool, Form(description="Return at once and process afterwards; "
                                                 "poll the job (job_id).")] = False,
    metadata: Annotated[Optional[str], Form(
        description="Your metadata for every file, as a JSON object, e.g. "
                    "{\"team\": \"legal\", \"year\": 2025}. Omitted: a new version keeps "
                    "the previous version's.")] = None,
    external_id: Annotated[Optional[str], Form(
        max_length=2048, description="Your id for the file (one file, not an archive). "
                                     "Omitted: the file name. For a mailbox or ticket "
                                     "export: what the ids of its documents start with.")] = None,
    access: Annotated[Optional[str], Form(description=ACCESS_DESCRIPTION + " As JSON.")] =
        None,
    on_conflict: Annotated[OnConflict, Form(description=ON_CONFLICT_DESCRIPTION)] =
        "new_version",
):
    """Upload files: each becomes a document. A file already in the project
    is reported as a duplicate; a file with the name (or ``external_id``) of
    a document but other content is a new version of it, which replaces the
    older versions once indexed (``on_conflict``). Each conversation or ticket
    of a Slack, mailbox, Jira, Linear or GitHub export becomes a document
    of its own (``SPLIT_EXPORTS``). Unless ``process`` is
    false, each is extracted, chunked with the given options (else the
    project's, else the defaults), embedded and pushed to the project's
    collection. Every file gets its own result, so one bad file does not
    fail the others."""
    with ingestion_http_errors("Upload"):
        project = await run_in_threadpool(ingest.processor.get_project, project_id)
        limit = ingest.settings.FILE_MAX_FILES_PER_REQUEST
        if len(files) > limit:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"At most {limit} files per request "
                                       "(FILE_MAX_FILES_PER_REQUEST); send a ZIP for more.")
        if external_id is not None and (len(files) != 1 or is_archive(files[0].filename or "")):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="external_id needs exactly one file (not an archive).")
        source = DocumentSource(source=DocumentSourceEnum.UPLOAD.value,
                                external_id=external_id or None,
                                metadata=parse_metadata_json(metadata), on_conflict=on_conflict,
                                access=_parse_access(access))
        options = chunking.to_options()
        ingest.processor.chunking_config(project, options)  # reject bad options before storing

        work_dir = make_work_dir(jobs, background, "upload")
        try:
            received = await run_in_threadpool(
                ingest.data.receive_files, project_id,
                [(upload.filename, upload.file) for upload in files], work_dir, source)
        except BaseException:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        mode, job_id = await finish_ingest(ingest, project, received, process, background,
                                           options, work_dir, jobs, JobKindEnum.UPLOAD)

    return {
        "project_id": project_id,
        "results": [item.to_dict() for item in received],
        "counts": dict(Counter(item.status for item in received)),
        "processing": mode,
        "job_id": job_id,
    }


class DocumentQuery:
    """The filters of the document list and counts, as query parameters."""

    def __init__(
        self,
        status_filter: Annotated[Optional[str], Query(
            alias="status", pattern="^(pending|processing|indexed|failed)$")] = None,
        stale: Annotated[Optional[bool], Query(
            description="true: only documents indexed into another collection than the one in "
                        "use now; false: all others.")] = None,
        source: Annotated[Optional[List[Literal["upload", "text", "url", "s3"]]], Query(
            description="Repeat it for any of several sources.")] = None,
        external_id: Annotated[Optional[str], Query(max_length=2048)] = None,
        file_extension: Annotated[Optional[List[str]], Query(
            max_length=100, description="e.g. pdf (case and leading dot ignored); repeat it for "
                                        "any of several types.")] = None,
        folder: Annotated[Optional[str], Query(
            max_length=2048, description="Only documents below this folder, at any depth: a "
                                         "path their external_id starts with, e.g. "
                                         "s3://bucket/contracts or https://example.com/docs.")]
        = None,
        created_after: Annotated[Optional[datetime], Query(
            description="Documents added at or after this time (UTC unless it says).")] = None,
        created_before: Annotated[Optional[datetime], Query(
            description="Documents added before this time.")] = None,
        metadata: Annotated[Optional[str], Query(
            description="A metadata filter as JSON, e.g. {\"team\": \"legal\"} or "
                        "{\"year\": {\"$gte\": 2024}}.")] = None,
    ):
        self.status = status_filter
        self.stale = stale
        self.sources = source
        self.external_id = external_id
        self.file_extensions = file_extension
        self.folder = folder
        self.created_after = created_after
        self.created_before = created_before
        self.metadata = metadata


DocumentQueryParams = Annotated[DocumentQuery, Depends()]


async def _document_filters(query: DocumentQuery, processor: ProcessController, project_id: int,
                            viewer: Optional[Viewer]
                            ) -> Tuple[DocumentFilters, Optional[IndexState]]:
    """The filters of a request, and the project's index state (None when the
    vector DB can't be reached)."""
    metadata = None
    if query.metadata is not None and query.metadata.strip():
        try:
            metadata = validate_metadata_filter(json.loads(query.metadata))
        except json.JSONDecodeError as error:
            raise ValueError(f"metadata is not valid JSON: {error}")
    created_after, created_before = created_range(query.created_after, query.created_before)
    extensions = [e.strip().lstrip(".").lower() for e in query.file_extensions or []]
    project = await run_in_threadpool(processor.get_project, project_id)
    state = await run_in_threadpool(processor.try_index_state, project)
    if state is None and query.stale is not None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The vector DB can not be reached, so staleness is "
                                   "unknown; retry without the stale filter.")
    return DocumentFilters(
        status=query.status, stale=query.stale,
        current_collection_id=state.collection_id if state else None,
        sources=query.sources, external_id=query.external_id, file_extensions=extensions,
        created_after=created_after, created_before=created_before,
        folder=query.folder, metadata=metadata,
        principals=viewer.principals if viewer else None), state


@projects_router.get("/{project_id}/documents", response_model=DocumentListResponse,
                     responses={**PROJECT_NOT_FOUND, **READ_AS})
async def list_documents(
    project_id: ProjectId, processor: Processor, permissions: Permissions,
    principal: CurrentPrincipal, query: DocumentQueryParams,
    page: Page = 1, page_size: PageSize = 50,
    as_user: AsUser = None, as_groups: AsGroups = None,
):
    """A project's documents, newest first (every version of each).
    ``user`` / ``groups`` list only the documents they may see."""
    with ingestion_http_errors("List documents"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        filters, state = await _document_filters(query, processor, project_id, viewer)
        items, total = await run_in_threadpool(
            processor.document_model.list_documents, project_id, page, page_size, filters)
        replaced_by = await _replaced_by(processor, items, viewer)
    return {"documents": [_document_dict(d, state, viewer=viewer, replaced_by=replaced_by)
                          for d in items],
            "total": total,
            "page": page, "page_size": page_size}


@projects_router.get("/{project_id}/documents/counts", response_model=DocumentCountsResponse,
                     responses={**PROJECT_NOT_FOUND, **READ_AS})
async def count_documents(
    project_id: ProjectId, processor: Processor, permissions: Permissions,
    principal: CurrentPrincipal,
    by: Annotated[str, Query(
        max_length=140,
        description="folder (the folders directly below `folder`), source, file_extension, "
                    "month (added in), metadata (the keys in use) or metadata.<key> (its "
                    "values).")],
    query: DocumentQueryParams,
    limit: Annotated[int, Query(ge=1, le=1000, description="At most this many groups.")] = 100,
    as_user: AsUser = None, as_groups: AsGroups = None,
):
    """How many documents each folder, source, file type, month or metadata
    value has, with the filters of the document list."""
    with ingestion_http_errors("Count documents"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        filters, _ = await _document_filters(query, processor, project_id, viewer)
        groups, groups_total, total = await run_in_threadpool(
            processor.document_model.count_documents, project_id, by, filters, limit)
    return {"by": by, "total": total, "groups_total": groups_total,
            "groups": [{"value": value, "documents": count} for value, count in groups]}


@projects_router.put("/{project_id}/documents/access", response_model=SetAccessResponse,
                     responses={**PROJECT_NOT_FOUND,
                                400: {"description": "A bad user id or group name."}})
async def set_documents_access(project_id: ProjectId, request: SetAccessRequest,
                               processor: Processor):
    """Set who may see documents, by ``document_id`` or ``external_id``
    (every version of each), up to 1000 per request: what a permission sync
    sends. Retrieval sees the change at once; nothing is re-indexed."""
    with ingestion_http_errors("Set document access"):
        await run_in_threadpool(processor.get_project, project_id)

        def apply():
            results = []
            for item in request.documents:
                updated = processor.document_model.set_access(
                    project_id, item.access.to_access(),
                    document_ids=[item.document_id] if item.document_id else (),
                    external_ids=[item.external_id] if item.external_id else ())
                results.append({"document_id": item.document_id,
                                "external_id": item.external_id, "updated": updated})
            return results
        results = await run_in_threadpool(apply)
    return {"project_id": project_id, "results": results,
            "updated": len({i for r in results for i in r["updated"]}),
            "not_found": sum(1 for r in results if not r["updated"])}


@projects_router.get("/{project_id}/documents/{document_id}", response_model=DocumentResponse,
                     responses={**DOCUMENT_NOT_FOUND, **READ_AS})
async def get_document(project_id: ProjectId, document_id: DocumentId, processor: Processor,
                       permissions: Permissions, principal: CurrentPrincipal,
                       with_sections: bool = False, as_user: AsUser = None,
                       as_groups: AsGroups = None):
    """A document; ``with_sections`` adds its extracted text, section by
    section with each one's page / title / times. 404 when ``user`` /
    ``groups`` may not see it."""
    with ingestion_http_errors("Get document"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await _visible_document(processor, project_id, document_id, viewer)
        state = await run_in_threadpool(processor.try_index_state, project)
        replaced_by = await _replaced_by(processor, [document], viewer)
    return _document_dict(document, state, with_sections=with_sections, viewer=viewer,
                          replaced_by=replaced_by)


@projects_router.patch("/{project_id}/documents/{document_id}", response_model=DocumentResponse,
                       responses={**DOCUMENT_NOT_FOUND,
                                  400: {"description": "Bad metadata or access, or the "
                                                       "external_id is used by another "
                                                       "document."}})
async def update_document(project_id: ProjectId, document_id: DocumentId,
                          request: UpdateDocumentRequest, processor: Processor):
    """Change a document's metadata (merged, or replaced with
    ``replace_metadata``; a null value removes a key), its ``external_id``
    and / or its ``access`` (every version of it). Retrieval sees the change
    at once; nothing is re-indexed."""
    with ingestion_http_errors("Update document"):
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
        if request.external_id is not None and request.external_id != document.external_id:
            document = await run_in_threadpool(processor.document_model.set_external_id,
                                               document_id, request.external_id) or document
        if request.metadata is not None:
            document = await run_in_threadpool(processor.document_model.update_metadata,
                                               document_id, request.metadata,
                                               request.replace_metadata) or document
        if request.access is not None:
            await run_in_threadpool(processor.document_model.set_access, project_id,
                                    request.access.to_access(), [document_id])
            document = await run_in_threadpool(processor.get_document, project_id, document_id)
        state = await run_in_threadpool(processor.try_index_state, project)
        replaced_by = await _replaced_by(processor, [document])
    return _document_dict(document, state, replaced_by=replaced_by)


@projects_router.delete("/{project_id}/documents/{document_id}",
                        status_code=status.HTTP_204_NO_CONTENT, responses=DOCUMENT_NOT_FOUND)
async def delete_document(project_id: ProjectId, document_id: DocumentId, processor: Processor):
    """Delete a document with its chunks, vectors and kept file."""
    with ingestion_http_errors("Delete document"):
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
        await processor.delete_document(project, document)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@projects_router.post("/{project_id}/documents/{document_id}/process",
                      response_model=DocumentResponse, responses={
                          **DOCUMENT_NOT_FOUND,
                          409: {"description": "Already being processed, or the collection "
                                               "belongs to another embedding model."},
                          422: {"description": "The file can not be read, or invalid "
                                               "chunking options."},
                          502: {"description": "The embedding provider failed."}})
async def process_document(project_id: ProjectId, document_id: DocumentId,
                           request: ProcessRequest, processor: Processor, jobs: Jobs):
    """Re-chunk and re-index a document (e.g. with other chunking options),
    from its stored text, or from the kept file with ``reload``. Its old
    chunks and vectors are replaced. With ``background``, it is processed by
    a job (``job_id``)."""
    options = request.chunking.to_options() if request.chunking else None
    with ingestion_http_errors("Process document"):
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
        if request.background:
            processor.chunking_config(project, options)
            if document.status == DocumentStatusEnum.PROCESSING.value and not request.force:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                    detail=f"Document {document_id} is being processed.")
            job = await run_in_threadpool(jobs.enqueue, project_id, JobKindEnum.PROCESS, {
                "document_id": document_id, "chunking": options, "reload": request.reload,
                "force": request.force})
            return {**document.to_dict(), "job_id": job.job_id}
        document = await processor.process_document(project, document, None, options,
                                                    request.reload, request.force)
        await run_in_threadpool(jobs.queue_auto_graph_build, project_id)
        state = await run_in_threadpool(processor.try_index_state, project)
        replaced_by = await _replaced_by(processor, [document])
    return _document_dict(document, state, replaced_by=replaced_by)


@projects_router.post("/{project_id}/documents/{document_id}/preview",
                      response_model=PreviewResponse, responses=DOCUMENT_NOT_FOUND)
async def preview_document(project_id: ProjectId, document_id: DocumentId,
                           request: PreviewRequest, processor: Processor):
    """How the document's stored text would be chunked with other options
    (nothing is stored or embedded, except by the semantic strategy)."""
    options = request.chunking.to_options() if request.chunking else None
    with ingestion_http_errors("Preview document"):
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
        return await processor.preview_document(project, document, options, request.limit)


@projects_router.get("/{project_id}/documents/{document_id}/chunks",
                     response_model=ChunkListResponse,
                     responses={**DOCUMENT_NOT_FOUND, **READ_AS})
async def list_chunks(project_id: ProjectId, document_id: DocumentId, processor: Processor,
                      permissions: Permissions, principal: CurrentPrincipal,
                      page: Page = 1, page_size: PageSize = 50, as_user: AsUser = None,
                      as_groups: AsGroups = None):
    """A document's chunks in reading order, each with where it came from."""
    with ingestion_http_errors("List chunks"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        await _visible_document(processor, project_id, document_id, viewer)
        items, total = await run_in_threadpool(
            processor.chunk_model.list_chunks, document_id, page, page_size)
    return {"chunks": [c.to_dict() for c in items], "total": total,
            "page": page, "page_size": page_size}


@projects_router.get("/{project_id}/documents/{document_id}/parents",
                     response_model=ParentChunkListResponse,
                     responses={**DOCUMENT_NOT_FOUND, **READ_AS})
async def list_parents(project_id: ProjectId, document_id: DocumentId, processor: Processor,
                       permissions: Permissions, principal: CurrentPrincipal,
                       page: Page = 1, page_size: PageSize = 50, as_user: AsUser = None,
                       as_groups: AsGroups = None):
    """A document's parent chunks in reading order (when it was chunked with
    ``parent_chunk_size``): what small-to-big searches return."""
    with ingestion_http_errors("List parent chunks"):
        viewer = await permissions.viewer(principal, as_user, as_groups)
        await _visible_document(processor, project_id, document_id, viewer)
        items, total = await run_in_threadpool(
            processor.chunk_model.list_parents, document_id, page, page_size)
    return {"parents": [p.to_dict() for p in items], "total": total,
            "page": page, "page_size": page_size}
