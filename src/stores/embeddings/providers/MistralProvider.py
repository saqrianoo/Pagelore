from typing import List, Optional

from mistralai.client import Mistral

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class MistralProvider(EmbeddingInterface):
    """Mistral embeddings (mistral-embed, codestral-embed)."""

    PROVIDER = EmbeddingProviderEnums.MISTRAL
    MAX_BATCH_SIZE = 64
    SUPPORTS_DIMENSIONS = True  # codestral-embed only

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        self.client = Mistral(api_key=self.api_key, server_url=self.base_url,
                              timeout_ms=int(self.timeout * 1000))

    def disconnect(self):
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        kwargs = {"output_dimension": self.dimensions} if self.dimensions else {}
        response = self.client.embeddings.create(model=self.model_name, inputs=texts, **kwargs)
        return [item.embedding for item in sorted(response.data, key=lambda d: d.index)]
