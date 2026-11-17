from fastapi import Request

from controllers import VectorDBController
from stores.vectordb.VectorDBInterface import VectorDBInterface


def get_vectordb_client(request: Request) -> VectorDBInterface:
    """The single vector DB client created in the app lifespan."""
    return request.app.state.vectordb_client


def get_vectordb_controller(request: Request) -> VectorDBController:
    """Use in routes: ``controller: VectorDBController = Depends(get_vectordb_controller)``."""
    return VectorDBController(vectordb_client=get_vectordb_client(request))
