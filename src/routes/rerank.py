from typing import Annotated

from fastapi import APIRouter, Depends

from controllers import RerankController
from models.enums import ApiKeyScopeEnum
from .auth import Authorize, access
from .dependencies import get_rerank_controller
from .errors import ingestion_http_errors
from .schemas.rerank import RerankerModelResponse, RerankRequest, RerankResponse

rerank_router = APIRouter(
    prefix="/api/v1/rerank",
    tags=["api_v1", "rerank"],
    dependencies=[Depends(Authorize())],
)

Controller = Annotated[RerankController, Depends(get_rerank_controller)]

RERANK_ERRORS = {
    409: {"description": "No reranker is configured (RERANKER_PROVIDER)."},
    502: {"description": "The reranker failed."},
}


@rerank_router.get("/model", response_model=RerankerModelResponse, responses=RERANK_ERRORS)
async def get_model(controller: Controller):
    """The configured reranker."""
    with ingestion_http_errors("Reranker info"):
        return await controller.get_model_info()


@rerank_router.post("", response_model=RerankResponse, response_model_exclude_none=True,
                    responses=RERANK_ERRORS)
@access(ApiKeyScopeEnum.READ)
async def rerank(request: RerankRequest, controller: Controller):
    """Score documents against a query with the configured reranker and
    return them best first. Retrieval reranks its own candidates (``"rerank":
    true``); this endpoint reranks any texts, e.g. from another source."""
    with ingestion_http_errors("Rerank"):
        ranked = await controller.rerank(request.query, request.documents, request.top_n)
        info = await controller.get_model_info()
    results = [{"index": index, "score": score,
                "document": request.documents[index] if request.return_documents else None}
               for index, score in ranked]
    return {"provider": info["provider"], "model": info["model"], "results": results}
