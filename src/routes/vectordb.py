import logging
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status

from controllers import (
    CollectionNotFoundError,
    EmbeddingModelMismatchError,
    UnregisteredCollectionError,
    VectorDBController,
)
from stores.embeddings.EmbeddingInterface import EmbeddingError
from models.enums import ApiKeyScopeEnum
from .auth import Authorize
from .dependencies import get_vectordb_controller
from .schemas.vectordb import (
    COLLECTION_NAME_PATTERN,
    CollectionInfoResponse,
    CollectionListResponse,
    CreateCollectionRequest,
    CreateCollectionResponse,
    DeleteRecordsRequest,
    InsertRecordsRequest,
    InsertRecordsResponse,
    SearchRequest,
    SearchResponse,
)

logger = logging.getLogger("pagelore.vectordb")

vectordb_router = APIRouter(
    prefix="/api/v1/vectordb",
    tags=["api_v1", "vectordb"],
    dependencies=[Depends(Authorize(ApiKeyScopeEnum.ADMIN))],
)

Controller = Annotated[VectorDBController, Depends(get_vectordb_controller)]
CollectionPath = Annotated[str, Path(pattern=COLLECTION_NAME_PATTERN)]

NOT_FOUND = {404: {"description": "Collection not found."}}
MODEL_ERRORS = {
    409: {"description": "The collection has no recorded embedding model, or belongs to "
                         "another model than the configured one."},
    502: {"description": "The embedding provider failed."},
}


def _not_found(collection_name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Collection '{collection_name}' does not exist.",
    )


@contextmanager
def _http_errors(action: str):
    """Map controller and provider errors to HTTP errors."""
    try:
        yield
    except HTTPException:
        raise
    except CollectionNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except (UnregisteredCollectionError, EmbeddingModelMismatchError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except EmbeddingError as e:
        logger.error(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The embedding provider failed; see the server logs.",
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{action} failed.",
        )


# ------------------------- collections -------------------------

@vectordb_router.get("/collections", response_model=CollectionListResponse)
async def list_collections(controller: Controller):
    return {"collections": await controller.list_collections()}


@vectordb_router.post(
    "/collections",
    response_model=CreateCollectionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "Collection already exists (use do_reset to recreate)."},
        502: MODEL_ERRORS[502],
    },
)
async def create_collection(request: CreateCollectionRequest, controller: Controller):
    """Create a collection bound to the configured embedding model, or, with
    ``embedding_size``, a collection of external vectors."""
    with _http_errors(f"Creating collection '{request.collection_name}'"):
        entry = await controller.create_collection(
            collection_name=request.collection_name,
            do_reset=request.do_reset,
            embedding_size=request.embedding_size,
        )
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Collection '{request.collection_name}' already exists.",
        )
    return {"collection_name": request.collection_name, "created": True,
            "embedding": entry.to_dict()}


@vectordb_router.get(
    "/collections/{collection_name}",
    response_model=CollectionInfoResponse,
    responses=NOT_FOUND,
)
async def get_collection_info(collection_name: CollectionPath, controller: Controller):
    info = await controller.get_collection_info(collection_name)
    if info is None:
        raise _not_found(collection_name)
    return info


@vectordb_router.delete(
    "/collections/{collection_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def delete_collection(collection_name: CollectionPath, controller: Controller):
    if not await controller.delete_collection(collection_name):
        raise _not_found(collection_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------- records -------------------------

@vectordb_router.post(
    "/collections/{collection_name}/records",
    response_model=InsertRecordsResponse,
    responses={
        400: {"description": "Invalid records, or a vector of the wrong size."},
        **NOT_FOUND,
        **MODEL_ERRORS,
        500: {"description": "The vector DB rejected the records."},
    },
)
async def insert_records(collection_name: CollectionPath,
                         request: InsertRecordsRequest, controller: Controller):
    """Each record has ``text`` (embedded with the collection's model) or a
    precomputed ``vector`` of the collection's size."""
    with _http_errors(f"Inserting into '{collection_name}'"):
        inserted = await controller.insert_records(
            collection_name=collection_name,
            records=[item.payload for item in request.records],
            texts=[item.text for item in request.records],
            vectors=[item.vector for item in request.records],
            record_ids=[item.id for item in request.records],
            batch_size=request.batch_size,
        )

    if not inserted:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The vector DB rejected the records; see the server logs.",
        )

    return {"collection_name": collection_name, "inserted_count": len(request.records)}


@vectordb_router.post(
    "/collections/{collection_name}/search",
    response_model=SearchResponse,
    responses={
        400: {"description": "A query vector of the wrong size."},
        **NOT_FOUND,
        **MODEL_ERRORS,
        500: {"description": "The vector DB rejected the query."},
    },
)
async def search(collection_name: CollectionPath,
                 request: SearchRequest, controller: Controller):
    """Search with ``text`` (embedded with the collection's model) or a raw ``vector``."""
    with _http_errors(f"Search in '{collection_name}'"):
        results = await controller.search(
            collection_name=collection_name,
            text=request.text,
            vector=request.vector,
            limit=request.limit,
            filters=request.filters.to_filters() if request.filters else None,
        )
    return {"results": results}


@vectordb_router.post(
    "/collections/{collection_name}/records/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        400: {"description": "Invalid ids or filters."},
        **NOT_FOUND,
        500: {"description": "The vector DB rejected the delete."},
    },
)
async def delete_records(collection_name: CollectionPath,
                         request: DeleteRecordsRequest, controller: Controller):
    """Delete records by id or by filters. Unknown ids and filters that match
    nothing are not errors."""
    with _http_errors(f"Delete in '{collection_name}'"):
        deleted = await controller.delete_records(
            collection_name=collection_name,
            record_ids=request.ids,
            filters=request.filters.to_filters() if request.filters else None,
        )

    if not deleted:
        raise _not_found(collection_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
