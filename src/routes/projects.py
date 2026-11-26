import logging
import shutil
import tempfile
from collections import Counter
from typing import Annotated, List, Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Path, Query,
                     Response, UploadFile, status)
from starlette.concurrency import run_in_threadpool

from controllers import (DataController, ProcessController, ProjectController, ReceivedFile,
                         UploadStatus)
from models.enums import DocumentStatusEnum
from .data import chunking_form
from .dependencies import get_data_controller, get_process_controller, get_project_controller
from .errors import ingestion_http_errors
from .schemas.data import (
    ChunkingOptions,
    ChunkListResponse,
    CreateProjectRequest,
    DocumentListResponse,
    DocumentResponse,
    PreviewRequest,
    PreviewResponse,
    ProcessRequest,
    ProjectListResponse,
    ProjectResponse,
    UpdateProjectRequest,
    UploadResponse,
)

logger = logging.getLogger("uvicorn.error")

projects_router = APIRouter(
    prefix="/api/v1/projects",
    tags=["api_v1", "projects"],
)

Projects = Annotated[ProjectController, Depends(get_project_controller)]
Data = Annotated[DataController, Depends(get_data_controller)]
Processor = Annotated[ProcessController, Depends(get_process_controller)]
ProjectId = Annotated[int, Path(ge=1)]
DocumentId = Annotated[int, Path(ge=1)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=200)]

PROJECT_NOT_FOUND = {404: {"description": "Project not found."}}
DOCUMENT_NOT_FOUND = {404: {"description": "Project or document not found."}}


# ------------------------- projects -------------------------

@projects_router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED,
                      responses={409: {"description": "The name is taken, or the named "
                                                      "collection belongs to another embedding "
                                                      "model."}})
async def create_project(request: CreateProjectRequest, projects: Projects):
    """Create a project and its vector DB collection (for the configured
    embedding model)."""
    with ingestion_http_errors("Create project"):
        project = await projects.create_project(
            project_name=request.project_name,
            description=request.description,
            collection_name=request.collection_name,
            chunking=request.chunking.to_options() if request.chunking else None,
        )
    return project.to_dict()


@projects_router.get("", response_model=ProjectListResponse)
async def list_projects(projects: Projects, page: Page = 1, page_size: PageSize = 50):
    with ingestion_http_errors("List projects"):
        items, total = await projects.list_projects(page, page_size)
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
    """Rename a project, or change its description or default chunking
    (existing documents keep their chunks until re-processed)."""
    with ingestion_http_errors("Update project"):
        project = await projects.update_project(
            project_id,
            project_name=request.project_name,
            description=request.description,
            chunking=request.chunking.to_options() if request.chunking is not None else None,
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


# ------------------------- documents -------------------------

def _should_process(item: ReceivedFile) -> bool:
    """New documents, and re-uploads of documents that never got indexed."""
    if item.status == UploadStatus.CREATED:
        return True
    return item.status == UploadStatus.DUPLICATE and item.document.status in (
        DocumentStatusEnum.PENDING.value, DocumentStatusEnum.FAILED.value)


@projects_router.post("/{project_id}/documents", response_model=UploadResponse,
                      responses={**PROJECT_NOT_FOUND,
                                 422: {"description": "Invalid chunking options."}})
async def upload_documents(
    project_id: ProjectId,
    files: Annotated[List[UploadFile], File(description="Any supported file type; ZIP and TAR "
                                                        "archives are expanded.")],
    chunking: Annotated[ChunkingOptions, Depends(chunking_form)],
    background_tasks: BackgroundTasks,
    processor: Processor,
    data: Data,
    process: Annotated[bool, Form(description="Extract, chunk and index the files "
                                              "(false: only store them).")] = True,
    background: Annotated[bool, Form(description="Return at once and process afterwards; "
                                                 "poll the documents' status.")] = False,
):
    """Upload files: each becomes a document (a file already in the project
    is reported as a duplicate). Unless ``process`` is false, each is
    extracted, chunked with the given options (else the project's, else the
    defaults), embedded and pushed to the project's collection. Every file
    gets its own result, so one bad file does not fail the others."""
    with ingestion_http_errors("Upload"):
        project = await run_in_threadpool(processor.get_project, project_id)
        limit = processor.settings.FILE_MAX_FILES_PER_REQUEST
        if len(files) > limit:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"At most {limit} files per request "
                                       "(FILE_MAX_FILES_PER_REQUEST); send a ZIP for more.")
        options = chunking.to_options()
        processor.chunking_config(project, options)  # reject bad options before storing

        work_dir = tempfile.mkdtemp(prefix="pagelore-upload-")
        cleanup_now = True
        try:
            received = await run_in_threadpool(
                data.receive_files, project_id,
                [(upload.filename, upload.file) for upload in files], work_dir)

            # One run per document: the same file can come twice in one upload
            # (e.g. alone and inside a ZIP).
            to_process, seen = [], set()
            for item in received:
                if process and _should_process(item) and \
                        item.document.document_id not in seen:
                    seen.add(item.document.document_id)
                    to_process.append(item)

            mode = "none"
            if to_process and background:
                mode = "background"
                for item in to_process:
                    background_tasks.add_task(processor.process_quietly, project, item.document,
                                              item.path, options)
                # Tasks run in order: the temporary files go after the last one.
                background_tasks.add_task(shutil.rmtree, work_dir, True)
                cleanup_now = False
            elif to_process:
                mode = "inline"
                processed = {}
                for item in to_process:
                    document = await run_in_threadpool(
                        processor.process_quietly, project, item.document, item.path, options)
                    processed[document.document_id] = document
                for item in received:
                    document = processed.get(item.document.document_id) if item.document else None
                    if document is None:
                        continue
                    item.document = document
                    if item.status == UploadStatus.DUPLICATE and \
                            not any(item is run for run in to_process):
                        continue  # a copy of a file processed above: keep "duplicate"
                    if document.status == DocumentStatusEnum.INDEXED.value:
                        item.status = UploadStatus.INDEXED
                    else:
                        item.status = UploadStatus.FAILED
                        item.message = document.error
        finally:
            if cleanup_now:
                shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "project_id": project_id,
        "results": [item.to_dict() for item in received],
        "counts": dict(Counter(item.status for item in received)),
        "processing": mode,
    }


@projects_router.get("/{project_id}/documents", response_model=DocumentListResponse,
                     responses=PROJECT_NOT_FOUND)
async def list_documents(
    project_id: ProjectId, processor: Processor, page: Page = 1, page_size: PageSize = 50,
    status_filter: Annotated[Optional[str], Query(
        alias="status", pattern="^(pending|processing|indexed|failed)$")] = None,
):
    with ingestion_http_errors("List documents"):
        await run_in_threadpool(processor.get_project, project_id)
        items, total = await run_in_threadpool(
            processor.document_model.list_documents, project_id, page, page_size, status_filter)
    return {"documents": [d.to_dict() for d in items], "total": total,
            "page": page, "page_size": page_size}


@projects_router.get("/{project_id}/documents/{document_id}", response_model=DocumentResponse,
                     responses=DOCUMENT_NOT_FOUND)
async def get_document(project_id: ProjectId, document_id: DocumentId, processor: Processor,
                       with_sections: bool = False):
    """A document; ``with_sections`` adds its extracted text, section by
    section with each one's page / title / times."""
    with ingestion_http_errors("Get document"):
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
    return document.to_dict(with_sections=with_sections)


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
                           request: ProcessRequest, background_tasks: BackgroundTasks,
                           processor: Processor):
    """Re-chunk and re-index a document (e.g. with other chunking options),
    from its stored text, or from the kept file with ``reload``. Its old
    chunks and vectors are replaced."""
    options = request.chunking.to_options() if request.chunking else None
    with ingestion_http_errors("Process document"):
        project = await run_in_threadpool(processor.get_project, project_id)
        document = await run_in_threadpool(processor.get_document, project_id, document_id)
        if request.background:
            processor.chunking_config(project, options)
            if document.status == DocumentStatusEnum.PROCESSING.value and not request.force:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                    detail=f"Document {document_id} is being processed.")
            background_tasks.add_task(processor.process_quietly, project, document, None,
                                      options, request.reload, request.force)
            return document.to_dict()
        document = await processor.process_document(project, document, None, options,
                                                    request.reload, request.force)
    return document.to_dict()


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
                     response_model=ChunkListResponse, responses=DOCUMENT_NOT_FOUND)
async def list_chunks(project_id: ProjectId, document_id: DocumentId, processor: Processor,
                      page: Page = 1, page_size: PageSize = 50):
    """A document's chunks in reading order, each with where it came from."""
    with ingestion_http_errors("List chunks"):
        await run_in_threadpool(processor.get_document, project_id, document_id)
        items, total = await run_in_threadpool(
            processor.chunk_model.list_chunks, document_id, page, page_size)
    return {"chunks": [c.to_dict() for c in items], "total": total,
            "page": page, "page_size": page_size}
