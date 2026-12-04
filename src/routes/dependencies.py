from typing import Optional

from fastapi import Request
from starlette.datastructures import State

from controllers import (AccessController, AuthController, DataController, EmbeddingController,
                         EvaluationController, GraphController, HealthController, IngestController,
                         JobController,
                         LLMController,
                         ProcessController, ProjectController, RerankController,
                         RetrievalController, VectorDBController)
from models import (AccessGroupModel, ApiKeyModel, ChunkModel, CollectionModel, DocumentModel,
                    GraphModel, JobModel, ProjectModel)
from stores.embeddings.EmbeddingInterface import EmbeddingInterface
from stores.llm.LLMInterface import LLMInterface
from stores.rerankers.RerankerInterface import RerankerInterface
from stores.vectordb.VectorDBInterface import VectorDBInterface

# Controllers are built from the shared clients the app lifespan keeps in
# ``app.state``: by routes (``Depends(get_..._controller)``) and by the
# background job worker, which has no request (``build_..._controller(state)``).
# They hold no state of their own, so they are cheap to create per request.


# ------------------------- the shared clients -------------------------

def get_vectordb_client(request: Request) -> VectorDBInterface:
    return request.app.state.vectordb_client


def get_embedding_client(request: Request) -> EmbeddingInterface:
    return request.app.state.embedding_client


def get_reranker_client(request: Request) -> Optional[RerankerInterface]:
    """``None`` when no reranker is configured (RERANKER_PROVIDER empty)."""
    return getattr(request.app.state, "reranker_client", None)


def get_llm_client(request: Request) -> Optional[LLMInterface]:
    """``None`` when no LLM is configured (LLM_PROVIDER empty)."""
    return getattr(request.app.state, "llm_client", None)


def get_db_client(request: Request):
    """The metadata DB session factory the models open their sessions from."""
    return request.app.state.db_client


# ------------------------- builders (from app.state) -------------------------

def build_vectordb_controller(state: State) -> VectorDBController:
    return VectorDBController(
        vectordb_client=state.vectordb_client,
        embedding_client=state.embedding_client,
        collection_model=CollectionModel.create_instance(db_client=state.db_client),
    )


def build_process_controller(state: State) -> ProcessController:
    db_client = state.db_client
    document_model = DocumentModel.create_instance(db_client=db_client)
    return ProcessController(
        project_model=ProjectModel.create_instance(db_client=db_client),
        document_model=document_model,
        chunk_model=ChunkModel.create_instance(db_client=db_client),
        vectordb_controller=build_vectordb_controller(state),
        data_controller=DataController(document_model=document_model),
        llm_client=getattr(state, "llm_client", None),
    )


def build_ingest_controller(state: State) -> IngestController:
    """Tests set ``app.state.web_transport`` (an httpx transport) and
    ``app.state.s3_client`` (a fake S3 client); otherwise both are made
    from the settings when needed."""
    return IngestController(
        process_controller=build_process_controller(state),
        web_transport=getattr(state, "web_transport", None),
        s3_client=getattr(state, "s3_client", None),
    )


def build_job_controller(state: State) -> JobController:
    """With this process's worker (``app.state.job_worker``), a queued job
    starts at once instead of at its next look at the queue."""
    worker = getattr(state, "job_worker", None)
    job_model = JobModel.create_instance(db_client=state.db_client)
    ingest = build_ingest_controller(state)
    return JobController(job_model=job_model, ingest_controller=ingest,
                         wake=worker.wake if worker is not None else None,
                         graph_controller=build_graph_controller(state, ingest.processor,
                                                                 job_model))


def build_graph_controller(state: State, process_controller: Optional[ProcessController] = None,
                           job_model: Optional[JobModel] = None) -> GraphController:
    return GraphController(
        graph_model=GraphModel.create_instance(db_client=state.db_client),
        process_controller=process_controller or build_process_controller(state),
        llm_client=getattr(state, "llm_client", None),
        job_model=job_model or JobModel.create_instance(db_client=state.db_client),
        gliner_loader=getattr(state, "gliner_loader", None))


# ------------------------- controllers, for routes -------------------------

def get_vectordb_controller(request: Request) -> VectorDBController:
    return build_vectordb_controller(request.app.state)


def get_embedding_controller(request: Request) -> EmbeddingController:
    return EmbeddingController(embedding_client=get_embedding_client(request))


def get_rerank_controller(request: Request) -> RerankController:
    return RerankController(reranker_client=get_reranker_client(request))


def get_llm_controller(request: Request) -> LLMController:
    return LLMController(llm_client=get_llm_client(request))


def get_project_controller(request: Request) -> ProjectController:
    return ProjectController(
        project_model=ProjectModel.create_instance(db_client=get_db_client(request)),
        vectordb_controller=get_vectordb_controller(request),
    )


def get_data_controller(request: Request) -> DataController:
    return DataController(
        document_model=DocumentModel.create_instance(db_client=get_db_client(request)),
    )


def get_process_controller(request: Request) -> ProcessController:
    return build_process_controller(request.app.state)


def get_retrieval_controller(request: Request) -> RetrievalController:
    return RetrievalController(
        process_controller=get_process_controller(request),
        reranker_client=get_reranker_client(request),
        rerank_by_default=getattr(request.app.state, "rerank_by_default", False),
        llm_client=get_llm_client(request),
    )


def get_evaluation_controller(request: Request) -> EvaluationController:
    return EvaluationController(retrieval_controller=get_retrieval_controller(request),
                                llm_client=get_llm_client(request))


def get_ingest_controller(request: Request) -> IngestController:
    return build_ingest_controller(request.app.state)


def get_job_controller(request: Request) -> JobController:
    return build_job_controller(request.app.state)


def get_graph_controller(request: Request) -> GraphController:
    return build_graph_controller(request.app.state)


def get_job_model(request: Request) -> JobModel:
    """Only the jobs table: what polling needs (no clients, no controllers)."""
    return JobModel.create_instance(db_client=get_db_client(request))


def get_project_model(request: Request) -> ProjectModel:
    return ProjectModel.create_instance(db_client=get_db_client(request))


def get_auth_controller(request: Request) -> AuthController:
    db_client = get_db_client(request)
    return AuthController(api_key_model=ApiKeyModel.create_instance(db_client=db_client),
                          project_model=ProjectModel.create_instance(db_client=db_client))


def get_access_controller(request: Request) -> AccessController:
    return AccessController(
        group_model=AccessGroupModel.create_instance(db_client=get_db_client(request)))


def get_health_controller(request: Request) -> HealthController:
    """Built even before startup finished: a missing client is reported as
    not connected."""
    state = request.app.state
    return HealthController(db_client=getattr(state, "db_client", None),
                            vectordb_client=getattr(state, "vectordb_client", None))
