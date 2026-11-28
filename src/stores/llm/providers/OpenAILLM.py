"""OpenAI chat completions (``POST /v1/chat/completions``) and every server
or API that implements it, with the openai client."""
from typing import Optional

from openai import AzureOpenAI, OpenAI

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse
from ..chat_format import chat_completion_response, chat_messages, response_format


class OpenAILLM(LLMInterface):
    """OpenAI chat models (``base_url`` can still point at a compatible
    server; the named compatible providers below preset it)."""

    PROVIDER = P.OPENAI
    STRUCTURED_OUTPUT = S.SCHEMA
    # OpenAI's reasoning models take max_completion_tokens and reject
    # max_tokens; most compatible servers only know max_tokens.
    MAX_TOKENS_PARAM = "max_completion_tokens"

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                 base_url: Optional[str] = None, timeout: float = 120.0,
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

    def _generate(self, request: LLMRequest) -> LLMResponse:
        kwargs = {self.MAX_TOKENS_PARAM: request.max_tokens}
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        format_ = response_format(request)
        if format_ is not None:
            kwargs["response_format"] = format_
        response = self.client.chat.completions.create(
            model=self.model_name, messages=chat_messages(request), **kwargs)
        return chat_completion_response(response, self.model_name, self.provider_name)


class AzureOpenAILLM(OpenAILLM):
    """Azure OpenAI. ``model_name`` is the deployment name and ``base_url``
    the resource endpoint (https://<resource>.openai.azure.com)."""

    PROVIDER = P.AZURE_OPENAI

    def __init__(self, model_name: str, api_version: str = "2024-10-21", **kwargs):
        super().__init__(model_name, **kwargs)
        if not self.base_url:
            raise ValueError("AZURE_OPENAI needs the resource endpoint in LLM_URL.")
        self.api_version = api_version

    def connect(self):
        self.client = AzureOpenAI(api_key=self.api_key, azure_endpoint=self.base_url,
                                  api_version=self.api_version, timeout=self.timeout,
                                  max_retries=self.max_retries)


class OpenAICompatibleLLM(OpenAILLM):
    """Any server that implements OpenAI's ``POST /v1/chat/completions``:
    SGLang, Xinference, Text Generation WebUI, KoboldCpp, Jan, ... (the
    servers and APIs below preset their URL). ``base_url`` ends with
    ``/v1``, ``model_name`` is the model the server runs, and the API key is
    optional."""

    PROVIDER = P.OPENAI_COMPATIBLE
    MAX_TOKENS_PARAM = "max_tokens"
    DEFAULT_URL: Optional[str] = None
    REQUIRES_API_KEY = False

    def __init__(self, model_name: str, base_url: Optional[str] = None, **kwargs):
        super().__init__(model_name, base_url=base_url or self.DEFAULT_URL, **kwargs)
        if not self.base_url:
            raise ValueError(f"{self.PROVIDER.value} needs the server URL in LLM_URL "
                             "(e.g. http://localhost:8000/v1).")
        if self.REQUIRES_API_KEY and not self.api_key:
            raise ValueError(f"{self.PROVIDER.value} needs an API key (LLM_API_KEY).")


# ------------------------- self-hosted servers -------------------------

class VLLMLLM(OpenAICompatibleLLM):
    """vLLM (``vllm serve <model>``): JSON schema replies through its guided
    decoding."""

    PROVIDER = P.VLLM
    DEFAULT_URL = "http://localhost:8000/v1"


class LlamaCppLLM(OpenAICompatibleLLM):
    """llama.cpp's ``llama-server``: JSON schema replies through grammars."""

    PROVIDER = P.LLAMA_CPP
    DEFAULT_URL = "http://localhost:8080/v1"


class LocalAILLM(OpenAICompatibleLLM):
    """LocalAI (https://localai.io)."""

    PROVIDER = P.LOCALAI
    DEFAULT_URL = "http://localhost:8080/v1"
    STRUCTURED_OUTPUT = S.JSON


class LMStudioLLM(OpenAICompatibleLLM):
    """LM Studio's local server (https://lmstudio.ai). It supports JSON
    schema replies but not plain JSON mode."""

    PROVIDER = P.LMSTUDIO
    DEFAULT_URL = "http://localhost:1234/v1"
    STRUCTURED_MODES = frozenset({S.SCHEMA, S.PROMPT})


class LemonadeLLM(OpenAICompatibleLLM):
    """Lemonade Server (https://lemonade-server.ai). The API key is only
    needed if LEMONADE_API_KEY is set on the server."""

    PROVIDER = P.LEMONADE
    DEFAULT_URL = "http://localhost:13305/v1"
    STRUCTURED_OUTPUT = S.PROMPT


class LiteLLMLLM(OpenAICompatibleLLM):
    """A LiteLLM proxy (https://github.com/BerriAI/litellm): ``model_name``
    is a model from the proxy's config, which can route to 100+ providers.
    The API key is the proxy's master or virtual key, if it has one."""

    PROVIDER = P.LITELLM
    DEFAULT_URL = "http://localhost:4000/v1"


# ------------------------- hosted OpenAI-compatible APIs -------------------------

class HostedCompatibleLLM(OpenAICompatibleLLM):
    REQUIRES_API_KEY = True


class OpenRouterLLM(HostedCompatibleLLM):
    """OpenRouter (https://openrouter.ai), models named ``<vendor>/<model>``."""

    PROVIDER = P.OPENROUTER
    DEFAULT_URL = "https://openrouter.ai/api/v1"


class GroqLLM(HostedCompatibleLLM):
    """Groq (https://groq.com). JSON schema replies only on some models, so
    JSON mode by default."""

    PROVIDER = P.GROQ
    DEFAULT_URL = "https://api.groq.com/openai/v1"
    STRUCTURED_OUTPUT = S.JSON


class DeepSeekLLM(HostedCompatibleLLM):
    """DeepSeek (https://platform.deepseek.com): JSON mode, no JSON schema."""

    PROVIDER = P.DEEPSEEK
    DEFAULT_URL = "https://api.deepseek.com/v1"
    STRUCTURED_OUTPUT = S.JSON
    STRUCTURED_MODES = frozenset({S.JSON, S.PROMPT})


class XAILLM(HostedCompatibleLLM):
    """xAI Grok models (https://x.ai/api)."""

    PROVIDER = P.XAI
    DEFAULT_URL = "https://api.x.ai/v1"


class TogetherLLM(HostedCompatibleLLM):
    """Together AI (https://together.ai). JSON schema replies only on some
    models, so JSON mode by default."""

    PROVIDER = P.TOGETHER
    DEFAULT_URL = "https://api.together.xyz/v1"
    STRUCTURED_OUTPUT = S.JSON


class FireworksLLM(HostedCompatibleLLM):
    """Fireworks AI (https://fireworks.ai), models named
    ``accounts/fireworks/models/<model>``."""

    PROVIDER = P.FIREWORKS
    DEFAULT_URL = "https://api.fireworks.ai/inference/v1"


class CerebrasLLM(HostedCompatibleLLM):
    """Cerebras Inference (https://cerebras.ai)."""

    PROVIDER = P.CEREBRAS
    DEFAULT_URL = "https://api.cerebras.ai/v1"


class DeepInfraLLM(HostedCompatibleLLM):
    """DeepInfra (https://deepinfra.com)."""

    PROVIDER = P.DEEPINFRA
    DEFAULT_URL = "https://api.deepinfra.com/v1/openai"
    STRUCTURED_OUTPUT = S.JSON


class NvidiaLLM(OpenAICompatibleLLM):
    """NVIDIA NIM: the hosted API at build.nvidia.com (needs an ``nvapi-``
    key), or a self-hosted NIM container with LLM_URL (no key)."""

    PROVIDER = P.NVIDIA
    DEFAULT_URL = "https://integrate.api.nvidia.com/v1"
    STRUCTURED_OUTPUT = S.JSON

    def __init__(self, model_name: str, base_url: Optional[str] = None, **kwargs):
        super().__init__(model_name, base_url=base_url, **kwargs)
        if self.base_url == self.DEFAULT_URL and not self.api_key:
            raise ValueError("NVIDIA's hosted API needs an API key (LLM_API_KEY); set "
                             "LLM_URL for a self-hosted NIM.")
