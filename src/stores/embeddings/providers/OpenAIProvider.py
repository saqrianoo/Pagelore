from typing import List, Optional

from openai import AzureOpenAI, OpenAI

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class OpenAIProvider(EmbeddingInterface):
    """OpenAI embeddings (``base_url`` can still point at a compatible
    server; the named OpenAI-compatible providers below preset it).

    The API has no query/document option; use the prefix settings for models
    that expect one (e5, bge, nomic, ...)."""

    PROVIDER = EmbeddingProviderEnums.OPENAI
    MAX_BATCH_SIZE = 2048
    SUPPORTS_DIMENSIONS = True  # text-embedding-3-*; servers may reject it

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0,
                       max_retries: int = 2, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.client = None

    def connect(self):
        # Local OpenAI-compatible servers usually need no key, but the SDK requires one.
        api_key = self.api_key or ("not-needed" if self.base_url else None)
        self.client = OpenAI(api_key=api_key, base_url=self.base_url,
                             timeout=self.timeout, max_retries=self.max_retries)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        kwargs = {"dimensions": self.dimensions} if self.dimensions else {}
        response = self.client.embeddings.create(
            model=self.model_name, input=texts, encoding_format="float", **kwargs,
        )
        items = list(response.data)
        # Some compatible servers omit `index`; their items are then in input order.
        if all(getattr(item, "index", None) is not None for item in items):
            items.sort(key=lambda item: item.index)
        return [item.embedding for item in items]


class OpenAICompatibleProvider(OpenAIProvider):
    """Any server that implements OpenAI's ``POST /v1/embeddings``: vLLM,
    llama.cpp server, Text Generation WebUI, Xinference, Together, Fireworks,
    DeepInfra, NVIDIA NIM, ... ``base_url`` ends with ``/v1``, ``model_name``
    is the model the server runs, and the API key is optional."""

    PROVIDER = EmbeddingProviderEnums.OPENAI_COMPATIBLE
    # Local servers embed on CPU/GPU in one request: keep requests moderate.
    MAX_BATCH_SIZE = 256
    DEFAULT_URL: Optional[str] = None
    REQUIRES_API_KEY = False

    def __init__(self, model_name: str, base_url: Optional[str] = None,
                       timeout: float = 120.0, **kwargs):
        super().__init__(model_name, base_url=base_url or self.DEFAULT_URL,
                         timeout=timeout, **kwargs)
        if not self.base_url:
            raise ValueError(f"{self.PROVIDER.value} needs the server URL in EMBEDDING_URL "
                             "(e.g. http://localhost:8000/v1).")
        if self.REQUIRES_API_KEY and not self.api_key:
            raise ValueError(f"{self.PROVIDER.value} needs an API key (EMBEDDING_API_KEY).")


class LocalAIProvider(OpenAICompatibleProvider):
    """LocalAI (https://localai.io). Any embedding model it serves."""

    PROVIDER = EmbeddingProviderEnums.LOCALAI
    DEFAULT_URL = "http://localhost:8080/v1"


class LMStudioProvider(OpenAICompatibleProvider):
    """LM Studio's local server (https://lmstudio.ai). Load an embedding
    model (e.g. text-embedding-nomic-embed-text-v1.5) and start the server."""

    PROVIDER = EmbeddingProviderEnums.LMSTUDIO
    DEFAULT_URL = "http://localhost:1234/v1"


class LemonadeProvider(OpenAICompatibleProvider):
    """Lemonade Server (https://lemonade-server.ai), embedding models with the
    llamacpp / flm recipes. The API key is only needed if LEMONADE_API_KEY is
    set on the server."""

    PROVIDER = EmbeddingProviderEnums.LEMONADE
    DEFAULT_URL = "http://localhost:13305/v1"
    SUPPORTS_DIMENSIONS = False  # not part of Lemonade's embeddings API


class LiteLLMProvider(OpenAICompatibleProvider):
    """A LiteLLM proxy (https://github.com/BerriAI/litellm): ``model_name`` is
    a model name from the proxy's config, which can route to 100+ providers.
    The API key is the proxy's master or virtual key, if it has one."""

    PROVIDER = EmbeddingProviderEnums.LITELLM
    DEFAULT_URL = "http://localhost:4000/v1"


class OpenRouterProvider(OpenAICompatibleProvider):
    """OpenRouter's embeddings API (https://openrouter.ai), models named
    ``<vendor>/<model>``, e.g. openai/text-embedding-3-small."""

    PROVIDER = EmbeddingProviderEnums.OPENROUTER
    DEFAULT_URL = "https://openrouter.ai/api/v1"
    REQUIRES_API_KEY = True
    MAX_BATCH_SIZE = 2048


class AzureOpenAIProvider(OpenAIProvider):
    """Azure OpenAI. ``model_name`` is the deployment name and ``base_url``
    the resource endpoint (https://<resource>.openai.azure.com)."""

    PROVIDER = EmbeddingProviderEnums.AZURE_OPENAI

    def __init__(self, model_name: str, api_version: str = "2024-10-21", **kwargs):
        super().__init__(model_name, **kwargs)
        if not self.base_url:
            raise ValueError("AZURE_OPENAI needs the resource endpoint in EMBEDDING_URL.")
        self.api_version = api_version

    def connect(self):
        self.client = AzureOpenAI(
            api_key=self.api_key,
            azure_endpoint=self.base_url,
            api_version=self.api_version,
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
