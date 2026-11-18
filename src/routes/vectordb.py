import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status

from controllers import VectorDBController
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

logger = logging.getLogger("uvicorn.error")

vectordb_router = APIRouter(
    prefix="/api/v1/vectordb",
    tags=["api_v1", "vectordb"],
)

Controller = Annotated[VectorDBController, Depends(get_vectordb_controller)]
CollectionPath = Annotated[str, Path(pattern=COLLECTION_NAME_PATTERN)]


def _not_found(collection_name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Collection '{collection_name}' does not exist.",
    )


# ------------------------- collections -------------------------

@vectordb_router.get("/collections", response_model=CollectionListResponse)
async def list_collections(controller: Controller):
    return {"collections": await controller.list_collections()}


@vectordb_router.post(
    "/collections",
    response_model=CreateCollectionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "Collection already exists (use do_reset to recreate)."}},
)
async def create_collection(request: CreateCollectionRequest, controller: Controller):
    created = await controller.create_collection(
        collection_name=request.collection_name,
        embedding_size=request.embedding_size,
        do_reset=request.do_reset,
    )
    if not created:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Collection '{request.collection_name}' already exists.",
        )
    return {"collection_name": request.collection_name, "created": True}


@vectordb_router.get(
    "/collections/{collection_name}",
    response_model=CollectionInfoResponse,
    responses={404: {"description": "Collection not found."}},
)
async def get_collection_info(collection_name: CollectionPath, controller: Controller):
    info = await controller.get_collection_info(collection_name)
    if info is None:
        raise _not_found(collection_name)
    return info


@vectordb_router.delete(
    "/collections/{collection_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "Collection not found."}},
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
        400: {"description": "Invalid records."},
        404: {"description": "Collection not found."},
        500: {"description": "The vector DB rejected the records."},
    },
)
async def insert_records(collection_name: CollectionPath,
                         request: InsertRecordsRequest, controller: Controller):
    if not await controller.collection_exists(collection_name):
        raise _not_found(collection_name)

    try:
        inserted = await controller.insert_records(
            collection_name=collection_name,
            records=[item.payload for item in request.records],
            vectors=[item.vector for item in request.records],
            record_ids=[item.id for item in request.records],
            batch_size=request.batch_size,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if not inserted:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to insert records. Check that every vector matches the "
                   "collection's embedding size.",
        )

    return {"collection_name": collection_name, "inserted_count": len(request.records)}


@vectordb_router.post(
    "/collections/{collection_name}/search",
    response_model=SearchResponse,
    responses={
        404: {"description": "Collection not found."},
        500: {"description": "The vector DB rejected the query."},
    },
)
async def search(collection_name: CollectionPath,
                 request: SearchRequest, controller: Controller):
    try:
        results = await controller.search(
            collection_name=collection_name,
            vector=request.vector,
            limit=request.limit,
            filters=request.filters.to_filters() if request.filters else None,
        )
    except Exception as e:
        # Filters are already validated by RecordFilters (422), so anything
        # here comes from the vector DB, e.g. a vector of the wrong size.
        logger.error(f"Search in '{collection_name}' failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Search failed. Check that the vector matches the collection's "
                   "embedding size.",
        )

    if results is None:
        raise _not_found(collection_name)

    return {"results": results}


@vectordb_router.post(
    "/collections/{collection_name}/records/delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        400: {"description": "Invalid ids or filters."},
        404: {"description": "Collection not found."},
        500: {"description": "The vector DB rejected the delete."},
    },
)
async def delete_records(collection_name: CollectionPath,
                         request: DeleteRecordsRequest, controller: Controller):
    """Delete records by id or by filters. Unknown ids and filters that match
    nothing are not errors."""
    try:
        deleted = await controller.delete_records(
            collection_name=collection_name,
            record_ids=request.ids,
            filters=request.filters.to_filters() if request.filters else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"Delete in '{collection_name}' failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete records.",
        )

    if not deleted:
        raise _not_found(collection_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
