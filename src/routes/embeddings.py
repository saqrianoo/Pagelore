import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from controllers import EmbeddingController
from stores.embeddings.EmbeddingInterface import EmbeddingError
from models.enums import ApiKeyScopeEnum
from .auth import Authorize, access
from .dependencies import get_embedding_controller
from .schemas.embeddings import EmbeddingModelResponse, EmbedRequest, EmbedResponse

logger = logging.getLogger("pagelore.embedding")

embeddings_router = APIRouter(
    prefix="/api/v1/embeddings",
    tags=["api_v1", "embeddings"],
    dependencies=[Depends(Authorize())],
)

Controller = Annotated[EmbeddingController, Depends(get_embedding_controller)]


@embeddings_router.get("/model", response_model=EmbeddingModelResponse)
async def get_model(controller: Controller):
    """The configured embedding model. New collections are bound to it."""
    try:
        return await controller.get_model_info()
    except EmbeddingError as e:
        logger.error(f"Embedding model info: {e}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="The embedding provider failed; see the server logs.")


@embeddings_router.post(
    "",
    response_model=EmbedResponse,
    responses={502: {"description": "The embedding provider failed."}},
)
@access(ApiKeyScopeEnum.READ)
async def embed(request: EmbedRequest, controller: Controller):
    """Embed texts with the configured model."""
    try:
        embeddings = await controller.embed(request.texts, request.input_type)
        info = await controller.get_model_info()
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except EmbeddingError as e:
        logger.error(f"Embedding: {e}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="The embedding provider failed; see the server logs.")
    return {**info, "embeddings": embeddings}
