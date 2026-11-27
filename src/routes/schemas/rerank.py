from typing import List, Optional

from pydantic import BaseModel, Field, model_validator

from .embeddings import Text


class RerankerModelResponse(BaseModel):
    provider: str
    model: str
    batch_size: int = Field(description="Documents sent per request to the provider.")


class RerankRequest(BaseModel):
    query: Text
    documents: List[Text] = Field(min_length=1, max_length=1000)
    top_n: Optional[int] = Field(None, ge=1, description="Return only the best top_n "
                                                         "(default: all, best first).")
    return_documents: bool = Field(False, description="Include each document's text.")

    @model_validator(mode="after")
    def _check(self):
        if not self.query.strip() or any(not d.strip() for d in self.documents):
            raise ValueError("The query and every document must contain text.")
        return self


class RerankResult(BaseModel):
    index: int = Field(description="Position of the document in the request.")
    score: float = Field(description="Relevance to the query, higher is better; the scale "
                                     "depends on the model (0-1 for most rerank APIs).")
    document: Optional[str] = None


class RerankResponse(BaseModel):
    provider: str
    model: str
    results: List[RerankResult]
