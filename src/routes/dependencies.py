from fastapi import Request

from controllers import EmbeddingController, VectorDBController
from models import CollectionModel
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

def get_vectordb_controller(request: Request) -> VectorDBController:
    return VectorDBController(
        vectordb_client=get_vectordb_client(request),
        embedding_client=get_embedding_client(request),
        collection_model=CollectionModel.create_instance(db_client=get_db_client(request)),
    )


def get_embedding_controller(request: Request) -> EmbeddingController:
    return EmbeddingController(embedding_client=get_embedding_client(request))
