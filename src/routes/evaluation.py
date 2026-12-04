from typing import Annotated

from fastapi import APIRouter, Depends, Path

from controllers import AccessController
from controllers.EvaluationController import EvaluationController
from .auth import Authorize, CurrentPrincipal
from .dependencies import get_access_controller, get_evaluation_controller
from .errors import ingestion_http_errors
from .schemas.evaluation import (EvaluateRequest, EvaluateResponse, QuestionsRequest,
                                 QuestionsResponse)

evaluation_router = APIRouter(
    prefix="/api/v1/projects",
    tags=["api_v1", "evaluation"],
    dependencies=[Depends(Authorize())],
)

Evaluator = Annotated[EvaluationController, Depends(get_evaluation_controller)]
Permissions = Annotated[AccessController, Depends(get_access_controller)]
ProjectId = Annotated[int, Path(ge=1)]


@evaluation_router.post(
    "/{project_id}/evaluation/questions", response_model=QuestionsResponse,
    response_model_exclude_none=True,
    responses={400: {"description": "The project has no indexed chunks to ask about."},
               404: {"description": "Project not found."},
               409: {"description": "No LLM is configured (LLM_PROVIDER)."},
               502: {"description": "The LLM failed."}})
async def generate_questions(project_id: ProjectId, request: QuestionsRequest,
                             evaluator: Evaluator):
    """A synthetic test set: samples chunks (spread over the documents) and
    has the configured LLM write, for each, a question it answers in other
    words. The chunk's character range is the relevant answer, so the set
    stays valid when the documents are re-chunked. Review the questions,
    keep them, and send them to ``POST .../evaluate``."""
    with ingestion_http_errors("Generate evaluation questions"):
        return await evaluator.generate_questions(
            project_id, count=request.count, document_ids=request.document_ids,
            seed=request.seed, min_chars=request.min_chars,
            instructions=request.instructions)


@evaluation_router.post(
    "/{project_id}/evaluate", response_model=EvaluateResponse,
    response_model_exclude_none=True,
    responses={404: {"description": "Project not found, or its collection is gone."},
               409: {"description": "The project's index can not be searched, or reranking "
                                    "was asked for but no reranker is configured."},
               502: {"description": "The embedding provider or the reranker failed."}})
async def evaluate(project_id: ProjectId, request: EvaluateRequest, evaluator: Evaluator,
                   permissions: Permissions, principal: CurrentPrincipal):
    """Run each question through retrieval with each config and report
    hit rate, MRR, nDCG, recall and precision at ``top_k``, with latency,
    to compare modes, rerankers, chunking or contextual chunks on your own
    data. Needs no LLM. A config with a ``user`` searches only the
    documents that user may see."""
    with ingestion_http_errors("Evaluate"):
        viewers = [await permissions.viewer(principal, user.id if user else None,
                                            user.groups if user else None)
                   for user in request.config_users()]
        return await evaluator.evaluate(
            project_id, [q.model_dump() for q in request.questions],
            request.resolved_configs(), request.top_k, request.min_overlap, request.details,
            viewers=viewers)
