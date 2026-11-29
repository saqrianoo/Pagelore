from typing import Annotated

from fastapi import APIRouter, Depends, Path

from controllers.RetrievalController import RetrievalController
from models.enums import ApiKeyScopeEnum
from .auth import Authorize, CurrentPrincipal, access, check_project_access
from .dependencies import get_retrieval_controller
from .errors import ingestion_http_errors
from .schemas.retrieval import MultiRetrieveRequest, RetrieveRequest, RetrieveResponse

retrieval_router = APIRouter(
    prefix="/api/v1",
    tags=["api_v1", "retrieval"],
    dependencies=[Depends(Authorize())],
)

Retriever = Annotated[RetrievalController, Depends(get_retrieval_controller)]
ProjectId = Annotated[int, Path(ge=1)]

RETRIEVE_ERRORS = {
    400: {"description": "The query vector has the wrong size."},
    404: {"description": "Project not found, or its collection is gone."},
    409: {"description": "The project's index can not be searched with the configured vector "
                         "DB and embedding model; re-index it. Or reranking was asked for "
                         "but no reranker is configured."},
    502: {"description": "The embedding provider or the reranker failed."},
}


@retrieval_router.post("/projects/{project_id}/retrieve", response_model=RetrieveResponse,
                       response_model_exclude_none=True, responses=RETRIEVE_ERRORS)
@access(ApiKeyScopeEnum.READ)
async def retrieve(project_id: ProjectId, request: RetrieveRequest, retriever: Retriever):
    """The chunks of a project most relevant to a query, with their text,
    score, location and a citation.

    Filters narrow the documents (ids, file types, upload dates) and pages;
    ``neighbors`` adds each result's surrounding text; ``diversity`` and
    ``max_per_document`` spread results across the content; repeated text is
    dropped; ``rerank`` rescores the best candidates with the configured
    reranker. Chunks are read from Postgres, so results always match the
    stored documents."""
    with ingestion_http_errors("Retrieve"):
        return await retriever.retrieve([project_id], query=request.query,
                                        vector=request.vector, options=request.to_options())


@retrieval_router.post("/retrieve", response_model=RetrieveResponse,
                       response_model_exclude_none=True, responses=RETRIEVE_ERRORS)
@access(ApiKeyScopeEnum.READ)
async def retrieve_many(request: MultiRetrieveRequest, retriever: Retriever,
                        principal: CurrentPrincipal):
    """Like ``POST /projects/{id}/retrieve``, over several projects at once
    (one ranking; projects sharing a collection are searched together)."""
    check_project_access(principal, request.project_ids)
    with ingestion_http_errors("Retrieve"):
        return await retriever.retrieve(request.project_ids, query=request.query,
                                        vector=request.vector, options=request.to_options())
