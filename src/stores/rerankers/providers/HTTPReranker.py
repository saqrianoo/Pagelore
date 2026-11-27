"""Rerankers behind a plain HTTP rerank endpoint (no client library besides
httpx). Most servers follow the Cohere / Jina shape:

    POST {base_url}/rerank  {"model", "query", "documents", "top_n"}
    ->  {"results": [{"index", "relevance_score"}, ...]}
"""
from typing import Any, List, Optional

import httpx

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerError, RerankerInterface, scores_from_results


class OpenAICompatibleReranker(RerankerInterface):
    """Any server with a Cohere / Jina style ``POST /rerank``: vLLM,
    llama.cpp server (``--reranking``), Infinity, Xinference, Together,
    DeepInfra, NVIDIA NIM, ... ``base_url`` is the URL the endpoint path is
    added to (usually ending in ``/v1``), ``model_name`` the model the server
    runs, and the API key is optional."""

    PROVIDER = RerankerProviderEnums.OPENAI_COMPATIBLE
    MAX_BATCH_SIZE = 100
    DEFAULT_URL: Optional[str] = None
    REQUIRES_API_KEY = False
    ENDPOINT = "/rerank"

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = (base_url or self.DEFAULT_URL or "").rstrip("/")
        self.timeout = timeout
        self.client = None
        if not self.base_url:
            raise ValueError(f"{self.PROVIDER.value} needs the server URL in RERANKER_URL "
                             "(e.g. http://localhost:8000/v1).")
        if self.REQUIRES_API_KEY and not self.api_key:
            raise ValueError(f"{self.PROVIDER.value} needs an API key (RERANKER_API_KEY).")

    def connect(self):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        self.client = httpx.Client(base_url=self.base_url, headers=headers,
                                   timeout=self.timeout)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _body(self, query: str, documents: List[str]) -> dict:
        return {"model": self.model_name, "query": query, "documents": documents,
                "top_n": len(documents)}

    @staticmethod
    def _results(data: Any) -> Any:
        if isinstance(data, dict):
            for key in ("results", "data"):
                if isinstance(data.get(key), list):
                    return data[key]
            raise RerankerError(f"Unexpected rerank response: {str(data)[:300]}")
        return data

    def _rerank(self, query: str, documents: List[str]):
        response = self.client.post(self.ENDPOINT, json=self._body(query, documents))
        if response.is_error:
            raise RerankerError(f"{self.provider_name} HTTP {response.status_code} from "
                                f"{response.request.url}: {response.text[:500]}")
        return scores_from_results(self._results(response.json()), len(documents))


class LocalAIReranker(OpenAICompatibleReranker):
    """LocalAI (https://localai.io) with a reranker backend (rerankers)."""

    PROVIDER = RerankerProviderEnums.LOCALAI
    DEFAULT_URL = "http://localhost:8080/v1"


class LemonadeReranker(OpenAICompatibleReranker):
    """Lemonade Server (https://lemonade-server.ai): reranking models with the
    llamacpp recipe, served at ``/reranking``. The API key is only needed if
    LEMONADE_API_KEY is set on the server."""

    PROVIDER = RerankerProviderEnums.LEMONADE
    DEFAULT_URL = "http://localhost:13305/v1"
    ENDPOINT = "/reranking"


class LiteLLMReranker(OpenAICompatibleReranker):
    """A LiteLLM proxy: ``model_name`` is a rerank model from the proxy's
    config (Cohere, Voyage, Jina, Bedrock, Azure AI, Infinity, ...)."""

    PROVIDER = RerankerProviderEnums.LITELLM
    DEFAULT_URL = "http://localhost:4000/v1"


class OpenRouterReranker(OpenAICompatibleReranker):
    """OpenRouter's rerank API, models named ``<vendor>/<model>``, e.g.
    cohere/rerank-v3.5."""

    PROVIDER = RerankerProviderEnums.OPENROUTER
    DEFAULT_URL = "https://openrouter.ai/api/v1"
    REQUIRES_API_KEY = True


class JinaReranker(OpenAICompatibleReranker):
    """Jina AI rerankers (jina-reranker-v2-base-multilingual,
    jina-reranker-m0, ...). Scores are 0-1 relevance."""

    PROVIDER = RerankerProviderEnums.JINA
    DEFAULT_URL = "https://api.jina.ai/v1"
    REQUIRES_API_KEY = True
    MAX_BATCH_SIZE = 1000

    def _body(self, query: str, documents: List[str]) -> dict:
        return {**super()._body(query, documents), "return_documents": False}


class HuggingFaceReranker(OpenAICompatibleReranker):
    """A Hugging Face Text Embeddings Inference (TEI) server or Inference
    Endpoint running a reranker (BAAI/bge-reranker-*, ...): ``POST /rerank``
    with ``{"query", "texts"}``. ``base_url`` is the server root and
    ``model_name`` a label for the model it runs. The token is optional.
    (HF Inference Providers have no rerank task, so a URL is required.)"""

    PROVIDER = RerankerProviderEnums.HUGGINGFACE
    MAX_BATCH_SIZE = 32  # TEI's default --max-client-batch-size

    def _body(self, query: str, documents: List[str]) -> dict:
        return {"query": query, "texts": documents, "truncate": True, "raw_scores": False}
