import shutil
import tempfile
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from controllers import DataController, ProcessController, ProjectController
from controllers.DataController import disk_suffix, safe_file_name
from stores.chunking.ChunkerFactory import ChunkerFactory
from stores.chunking.ChunkerInterface import ChunkingConfig
from stores.loaders.LoaderFactory import LoaderFactory, is_archive
from utils.config import Settings, get_settings
from .auth import Authorize
from .dependencies import get_process_controller, get_project_controller
from .errors import ingestion_http_errors
from .schemas.data import (ChunkingOptions, FileTypesResponse, PreviewResponse, Strategy,
                           TextSearchLanguagesResponse)

data_router = APIRouter(
    prefix="/api/v1/data",
    tags=["api_v1", "data"],
    dependencies=[Depends(Authorize())],
)


def chunking_form(
    extractor: Annotated[Optional[str], Form(description="native | docling")] = None,
    strategy: Annotated[Optional[Strategy], Form()] = None,
    chunk_size: Annotated[Optional[int], Form()] = None,
    chunk_overlap: Annotated[Optional[int], Form()] = None,
    length_unit: Annotated[Optional[str], Form(description="chars | tokens")] = None,
    token_encoding: Annotated[Optional[str], Form()] = None,
    separators: Annotated[Optional[List[str]], Form(description="Repeat the field for each "
                                                                "separator, in order.")] = None,
    separators_regex: Annotated[Optional[bool], Form()] = None,
    language: Annotated[Optional[str], Form()] = None,
    rows_per_chunk: Annotated[Optional[int], Form()] = None,
    table_format: Annotated[Optional[str], Form(description="csv | markdown | key_value")] = None,
    semantic_threshold_type: Annotated[Optional[str], Form(
        description="percentile | standard_deviation | interquartile | gradient")] = None,
    semantic_threshold_amount: Annotated[Optional[float], Form()] = None,
    semantic_buffer_size: Annotated[Optional[int], Form()] = None,
    contextual_header: Annotated[Optional[bool], Form()] = None,
    llm_context: Annotated[Optional[bool], Form(
        description="An LLM-written context per chunk (needs LLM_PROVIDER)")] = None,
    parent_chunk_size: Annotated[Optional[int], Form(
        description="Small-to-big: parents of about this size (0 = none)")] = None,
) -> ChunkingOptions:
    """The chunking options of a multipart request (see ``ChunkingOptions``)."""
    if separators is not None and not any(separators):
        # An empty form item (as Swagger UI sends for an untouched list) is
        # not a request for the hard split alone; that is strategy=fixed.
        separators = None
    values = {k: v for k, v in locals().items() if v is not None}
    try:
        return ChunkingOptions(**values)
    except ValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=[{k: e[k] for k in ("loc", "msg", "type") if k in e}
                    for e in error.errors()],
        )


@data_router.get("/file-types", response_model=FileTypesResponse)
async def file_types(settings: Annotated[Settings, Depends(get_settings)]):
    """Every supported file type (and whether its optional parser is
    installed here), every chunking strategy, the default chunking options
    and the upload limits."""
    types = await run_in_threadpool(LoaderFactory(settings).supported_file_types)
    return {
        "file_types": types,
        "chunking_strategies": ChunkerFactory.strategies(),
        "chunking_defaults": ChunkingConfig.from_settings(settings).to_dict(),
        "limits": {
            "file_max_size_mb": settings.FILE_MAX_SIZE_MB,
            "max_files_per_request": settings.FILE_MAX_FILES_PER_REQUEST,
            "archive_max_files": settings.ARCHIVE_MAX_FILES,
            "archive_max_total_size_mb": settings.ARCHIVE_MAX_TOTAL_SIZE_MB,
        },
    }


@data_router.get("/text-search-languages", response_model=TextSearchLanguagesResponse)
async def text_search_languages(projects: Annotated[ProjectController,
                                                    Depends(get_project_controller)],
                                settings: Annotated[Settings, Depends(get_settings)]):
    """The languages a project's keyword index can use (the Postgres text
    search configurations: stemming and stop words). ``simple`` only
    lower-cases words, for any language."""
    with ingestion_http_errors("List text search languages"):
        languages = await projects.text_search_languages()
    return {"default": settings.TEXT_SEARCH_LANGUAGE, "languages": languages}


@data_router.post("/preview", response_model=PreviewResponse, responses={
    413: {"description": "The file is larger than FILE_MAX_SIZE_MB."},
    422: {"description": "The file can not be read, or invalid chunking options."},
})
async def preview_file(
    file: Annotated[UploadFile, File()],
    chunking: Annotated[ChunkingOptions, Depends(chunking_form)],
    process_controller: Annotated[ProcessController, Depends(get_process_controller)],
    limit: Annotated[int, Form(ge=1, le=500)] = 20,
):
    """Extract and chunk a file without storing anything: try strategies
    and sizes before uploading to a project."""
    if is_archive(file.filename or ""):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Preview one file at a time, not an archive.")
    with ingestion_http_errors("Preview"):
        work_dir = tempfile.mkdtemp(prefix="pagelore-preview-")
        try:
            file_name = safe_file_name(file.filename)
            path = f"{work_dir}/file{disk_suffix(file_name)}"
            max_size = process_controller.settings.FILE_MAX_SIZE_MB * 1024 * 1024
            await run_in_threadpool(DataController._copy, file.file, path, max_size)
            return await process_controller.preview_file(
                path, file_name, chunking.to_options(), limit)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
