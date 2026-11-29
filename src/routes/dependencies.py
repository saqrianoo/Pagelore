from typing import Optional

from fastapi import Request

from controllers import (AuthController, DataController, EmbeddingController, EvaluationController,
                         IngestController, LLMController, ProcessController, ProjectController,
                         RerankController, RetrievalController, VectorDBController)
from models import ApiKeyModel, ChunkModel, CollectionModel, DocumentModel, ProjectModel
from stores.embeddings.EmbeddingInterface import EmbeddingInterface
from stores.llm.LLMInterface import LLMInterface
from stores.rerankers.RerankerInterface import RerankerInterface
from stores.vectordb.VectorDBInterface import VectorDBInterface


# The shared clients created once in the app lifespan.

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


# Controllers, for routes: ``controller: VectorDBController = Depends(get_vectordb_controller)``.
# They hold no state of their own, so they are cheap to create per request.

def get_vectordb_controller(request: Request) -> VectorDBController:
    return VectorDBController(
        vectordb_client=get_vectordb_client(request),
        embedding_client=get_embedding_client(request),
        collection_model=CollectionModel.create_instance(db_client=get_db_client(request)),
    )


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
    db_client = get_db_client(request)
    document_model = DocumentModel.create_instance(db_client=db_client)
    return ProcessController(
        project_model=ProjectModel.create_instance(db_client=db_client),
        document_model=document_model,
        chunk_model=ChunkModel.create_instance(db_client=db_client),
        vectordb_controller=get_vectordb_controller(request),
        data_controller=DataController(document_model=document_model),
        llm_client=get_llm_client(request),
    )


def get_retrieval_controller(request: Request) -> RetrievalController:
    return RetrievalController(
        process_controller=get_process_controller(request),
        reranker_client=get_reranker_client(request),
        rerank_by_default=getattr(request.app.state, "rerank_by_default", False),
    )


def get_evaluation_controller(request: Request) -> EvaluationController:
    return EvaluationController(retrieval_controller=get_retrieval_controller(request),
                                llm_client=get_llm_client(request))


def get_ingest_controller(request: Request) -> IngestController:
    """Tests set ``app.state.web_transport`` (an httpx transport) and
    ``app.state.s3_client`` (a fake S3 client); otherwise both are made
    from the settings when needed."""
    return IngestController(
        process_controller=get_process_controller(request),
        web_transport=getattr(request.app.state, "web_transport", None),
        s3_client=getattr(request.app.state, "s3_client", None),
    )


def get_auth_controller(request: Request) -> AuthController:
    db_client = get_db_client(request)
    return AuthController(api_key_model=ApiKeyModel.create_instance(db_client=db_client),
                          project_model=ProjectModel.create_instance(db_client=db_client))
