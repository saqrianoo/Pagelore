from fastapi import Request

from controllers import (DataController, EmbeddingController, ProcessController,
                         ProjectController, RetrievalController, VectorDBController)
from models import ChunkModel, CollectionModel, DocumentModel, ProjectModel
from stores.embeddings.EmbeddingInterface import EmbeddingInterface
from stores.vectordb.VectorDBInterface import VectorDBInterface


# The shared clients created once in the app lifespan.

def get_vectordb_client(request: Request) -> VectorDBInterface:
    return request.app.state.vectordb_client


def get_embedding_client(request: Request) -> EmbeddingInterface:
    return request.app.state.embedding_client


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
    )


def get_retrieval_controller(request: Request) -> RetrievalController:
    return RetrievalController(process_controller=get_process_controller(request))
