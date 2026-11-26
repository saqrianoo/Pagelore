from typing import List, Optional

import voyageai

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class VoyageProvider(EmbeddingInterface):
    """Voyage AI embeddings, with Voyage's query / document input types."""

    PROVIDER = EmbeddingProviderEnums.VOYAGE
    MAX_BATCH_SIZE = 128
    SUPPORTS_DIMENSIONS = True  # voyage-3.5 / voyage-3-large etc.: 256, 512, 1024, 2048

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        self.client = voyageai.Client(api_key=self.api_key, max_retries=2,
                                      timeout=self.timeout, base_url=self.base_url)

    def disconnect(self):
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        response = self.client.embed(
            texts,
            model=self.model_name,
            input_type=input_type.value,  # "query" | "document"
            truncation=True,
            output_dimension=self.dimensions,
        )
        return response.embeddings
