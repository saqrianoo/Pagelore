from typing import Annotated, Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field, StringConstraints

# Names valid across every provider: 3-45 chars (Pinecone's max), starting and
# ending with a letter or digit (Chroma), only letters, digits, '_' and '-'.
COLLECTION_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{1,43}[A-Za-z0-9]$"

CollectionName = Annotated[str, StringConstraints(pattern=COLLECTION_NAME_PATTERN)]
Vector = Annotated[List[float], Field(min_length=1)]


# ------------------------- requests -------------------------

class CreateCollectionRequest(BaseModel):
    collection_name: CollectionName
    embedding_size: int = Field(gt=0, description="Dimension of the vectors stored in it.")
    do_reset: bool = Field(False, description="Drop and recreate it if it already exists.")


class RecordItem(BaseModel):
    id: Optional[Union[str, int]] = Field(
        None, description="Record id. Defaults to payload['chunk_id'], else a random UUID."
    )
    payload: Dict[str, Any] = Field(default_factory=dict)
    vector: Vector


class InsertRecordsRequest(BaseModel):
    records: List[RecordItem] = Field(min_length=1, max_length=1000)
    batch_size: int = Field(50, gt=0, le=1000)


class SearchRequest(BaseModel):
    vector: Vector
    limit: int = Field(5, gt=0, le=100)


# ------------------------- responses -------------------------

class CollectionListResponse(BaseModel):
    collections: List[str]


class CollectionInfoResponse(BaseModel):
    name: str
    record_count: Optional[int] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class CreateCollectionResponse(BaseModel):
    collection_name: str
    created: bool


class InsertRecordsResponse(BaseModel):
    collection_name: str
    inserted_count: int


class SearchResult(BaseModel):
    id: str
    score: float
    payload: Dict[str, Any]


class SearchResponse(BaseModel):
    results: List[SearchResult]
