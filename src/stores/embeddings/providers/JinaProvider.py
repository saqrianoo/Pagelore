from typing import List, Optional

import httpx

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class JinaProvider(EmbeddingInterface):
    """Jina AI embeddings over its REST API. v3/v4 models get the
    retrieval.query / retrieval.passage tasks."""

    PROVIDER = EmbeddingProviderEnums.JINA
    MAX_BATCH_SIZE = 512
    SUPPORTS_DIMENSIONS = True  # jina-embeddings-v3 / v4

    DEFAULT_URL = "https://api.jina.ai/v1"
    TASKS = {InputType.QUERY: "retrieval.query", InputType.DOCUMENT: "retrieval.passage"}
    # Models that do not accept the `task` parameter.
    NO_TASK_MODEL_PREFIXES = ("jina-embeddings-v2", "jina-clip")

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        if not api_key:
            raise ValueError("JINA needs an API key (EMBEDDING_API_KEY).")
        self.api_key = api_key
        self.base_url = (base_url or self.DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        self.client = None

    def connect(self):
        self.client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        body = {"model": self.model_name, "input": texts, "embedding_type": "float"}
        if not self.model_name.startswith(self.NO_TASK_MODEL_PREFIXES):
            body["task"] = self.TASKS[input_type]
        if self.dimensions:
            body["dimensions"] = self.dimensions

        response = self.client.post("/embeddings", json=body)
        if response.is_error:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")
        data = response.json()["data"]
        return [item["embedding"] for item in sorted(data, key=lambda d: d["index"])]
