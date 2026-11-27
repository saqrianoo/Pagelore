from typing import List, Optional

import ollama

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class OllamaProvider(EmbeddingInterface):
    """An embedding model served by Ollama (local, remote, or Ollama Cloud
    with an API key). Pull the model first: ``ollama pull nomic-embed-text``.

    Ollama has no query/document option: models that expect task prefixes
    (nomic-embed-text: "search_query: " / "search_document: ") need
    EMBEDDING_QUERY_PREFIX / EMBEDDING_DOCUMENT_PREFIX.
    """

    PROVIDER = EmbeddingProviderEnums.OLLAMA
    # Ollama tokenizes every input of a request at once, each with its own
    # connection to its model runner. Past the OS listen backlog (128 on
    # macOS) those connections are reset and the request fails with
    # "/tokenize: EOF" or "connection reset by peer" (status 400).
    MAX_BATCH_SIZE = 64
    SUPPORTS_DIMENSIONS = True

    def __init__(self, model_name: str, host: Optional[str] = None,
                       api_key: Optional[str] = None, timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.host = host
        self.api_key = api_key
        self.timeout = timeout
        self.client = None

    def connect(self):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else None
        self.client = ollama.Client(host=self.host, headers=headers, timeout=self.timeout)

    def disconnect(self):
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        response = self.client.embed(model=self.model_name, input=texts,
                                     dimensions=self.dimensions)
        return response.embeddings
