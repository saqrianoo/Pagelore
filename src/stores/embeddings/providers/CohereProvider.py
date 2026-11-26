from typing import List, Optional

import cohere

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class CohereProvider(EmbeddingInterface):
    """Cohere Embed (v3 / v4). Uses Cohere's search_query / search_document
    input types."""

    PROVIDER = EmbeddingProviderEnums.COHERE
    MAX_BATCH_SIZE = 96
    SUPPORTS_DIMENSIONS = True  # embed-v4.0: 256, 512, 1024, 1536

    INPUT_TYPES = {InputType.QUERY: "search_query", InputType.DOCUMENT: "search_document"}

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        kwargs = {"base_url": self.base_url} if self.base_url else {}
        self.client = cohere.ClientV2(api_key=self.api_key, timeout=self.timeout,
                                      max_retries=2, **kwargs)

    def disconnect(self):
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        kwargs = {"output_dimension": self.dimensions} if self.dimensions else {}
        response = self.client.embed(
            model=self.model_name,
            texts=texts,
            input_type=self.INPUT_TYPES[input_type],
            embedding_types=["float"],
            truncate="END",
            **kwargs,
        )
        return response.embeddings.float_
