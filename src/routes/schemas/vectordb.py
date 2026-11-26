from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Names valid across every provider: 3-45 chars (Pinecone's max), starting and
# ending with a letter or digit (Chroma), only letters, digits, '_' and '-'.
COLLECTION_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{1,43}[A-Za-z0-9]$"

CollectionName = Annotated[str, StringConstraints(pattern=COLLECTION_NAME_PATTERN)]
Vector = Annotated[List[float], Field(min_length=1)]
RecordId = Union[str, int]
Text = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]

FilterValue = Union[Annotated[str, StringConstraints(min_length=1, max_length=512)], int]
FilterValues = Union[FilterValue, Annotated[List[FilterValue], Field(min_length=1, max_length=1000)]]


# ------------------------- requests -------------------------

def _exactly_one(model: BaseModel, *fields: str):
    if sum(getattr(model, f) is not None for f in fields) != 1:
        raise ValueError(f"Give exactly one of {' or '.join(repr(f) for f in fields)}.")


class CreateCollectionRequest(BaseModel):
    collection_name: CollectionName
    do_reset: bool = Field(False, description="Drop and recreate it if it already exists.")
    embedding_size: Optional[int] = Field(
        None, gt=0,
        description="Leave empty to bind the collection to the configured embedding model "
                    "(its dimension is used). Set it only for a collection of vectors computed "
                    "outside the app: it then accepts raw vectors of this size, never text.",
    )


class RecordFilters(BaseModel):
    """Fields are ANDed; a list matches any of its values.
    Mirrors ``VectorDBInterface.FILTERABLE_FIELDS``."""

    model_config = ConfigDict(extra="forbid")

    project_id: Optional[FilterValues] = None
    document_id: Optional[FilterValues] = None

    def to_filters(self) -> Dict[str, Any]:
        return self.model_dump(exclude_none=True)


class RecordItem(BaseModel):
    id: Optional[RecordId] = Field(
        None, description="Record id. Defaults to payload['chunk_id'], else a random UUID."
    )
    payload: Dict[str, Any] = Field(default_factory=dict)
    text: Optional[Text] = Field(
        None, description="Embedded with the collection's model and stored in payload['text']."
    )
    vector: Optional[Vector] = Field(None, description="A precomputed vector instead of text.")

    @model_validator(mode="after")
    def _text_or_vector(self):
        _exactly_one(self, "text", "vector")
        return self


class InsertRecordsRequest(BaseModel):
    records: List[RecordItem] = Field(min_length=1, max_length=1000)
    batch_size: int = Field(50, gt=0, le=1000)


class SearchRequest(BaseModel):
    text: Optional[Text] = Field(None, description="Query embedded with the collection's model.")
    vector: Optional[Vector] = Field(None, description="A precomputed query vector instead of text.")
    limit: int = Field(5, gt=0, le=100)
    filters: Optional[RecordFilters] = Field(
        None, description="Only search records that match these filters."
    )

    @model_validator(mode="after")
    def _text_or_vector(self):
        _exactly_one(self, "text", "vector")
        return self


class DeleteRecordsRequest(BaseModel):
    """Delete by ``ids`` or by ``filters`` (exactly one of them)."""

    ids: Optional[List[RecordId]] = Field(None, min_length=1, max_length=1000)
    filters: Optional[RecordFilters] = None

    @model_validator(mode="after")
    def _exactly_one_selector(self):
        has_ids = self.ids is not None
        has_filters = self.filters is not None and bool(self.filters.to_filters())
        if has_ids == has_filters:
            raise ValueError("Give exactly one of 'ids' or a non-empty 'filters'.")
        return self


# ------------------------- responses -------------------------

class CollectionListResponse(BaseModel):
    collections: List[str]


class CollectionEmbedding(BaseModel):
    """The embedding model a collection is bound to."""

    embedding_provider: Optional[str]
    embedding_model: Optional[str]
    embedding_size: int
    distance_method: str
    external_vectors: bool = Field(
        description="No model: the collection only accepts raw vectors."
    )
    created_at: Optional[datetime] = None


class CollectionInfoResponse(BaseModel):
    name: str
    record_count: Optional[int] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    embedding: Optional[CollectionEmbedding] = Field(
        None, description="Null if no model is recorded: recreate the collection to use it."
    )


class CreateCollectionResponse(BaseModel):
    collection_name: str
    created: bool
    embedding: CollectionEmbedding


class InsertRecordsResponse(BaseModel):
    collection_name: str
    inserted_count: int


class SearchResult(BaseModel):
    id: str
    score: float
    payload: Dict[str, Any]


class SearchResponse(BaseModel):
    results: List[SearchResult]
