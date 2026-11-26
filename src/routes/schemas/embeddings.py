from typing import Annotated, List

from pydantic import BaseModel, Field, StringConstraints

from stores.embeddings.EmbeddingEnums import InputType

Text = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]


class EmbeddingModelResponse(BaseModel):
    provider: str
    model: str
    dimension: int


class EmbedRequest(BaseModel):
    texts: List[Text] = Field(min_length=1, max_length=256)
    input_type: InputType = Field(
        InputType.DOCUMENT,
        description="'document' for passages to store, 'query' for search queries.",
    )


class EmbedResponse(EmbeddingModelResponse):
    embeddings: List[List[float]]
