from typing import Annotated

from fastapi import APIRouter, Depends

from controllers import LLMController
from .auth import Authorize
from .dependencies import get_llm_controller
from .errors import ingestion_http_errors
from .schemas.llm import LLMCheckResponse, LLMModelResponse

llm_router = APIRouter(
    prefix="/api/v1/llm",
    tags=["api_v1", "llm"],
    dependencies=[Depends(Authorize())],
)

Controller = Annotated[LLMController, Depends(get_llm_controller)]

LLM_ERRORS = {409: {"description": "No LLM is configured (LLM_PROVIDER)."}}


@llm_router.get("/model", response_model=LLMModelResponse, responses=LLM_ERRORS)
async def get_model(controller: Controller):
    """The configured LLM. Pagelore uses it for its own internal work
    (never to answer questions); features that need it are off without one."""
    with ingestion_http_errors("LLM info"):
        return await controller.get_model_info()


@llm_router.post("/check", response_model=LLMCheckResponse, response_model_exclude_none=True,
                 responses=LLM_ERRORS)
async def check(controller: Controller):
    """Send a one-line request to the configured LLM and report whether it
    answered with valid JSON, how long it took and the tokens used. A
    failure is reported in ``error`` (``ok`` false), not as an HTTP error."""
    with ingestion_http_errors("LLM check"):
        return await controller.check()
