import importlib

from .LLMEnums import LLMProviderEnums as P
from .LLMInterface import LLMInterface


# provider -> (module in .providers, class name, pip extra that installs its client)
_PROVIDERS = {
    P.OPENAI: ("OpenAILLM", "OpenAILLM", "openai"),
    P.AZURE_OPENAI: ("OpenAILLM", "AzureOpenAILLM", "openai"),
    P.OPENAI_COMPATIBLE: ("OpenAILLM", "OpenAICompatibleLLM", "openai"),
    P.VLLM: ("OpenAILLM", "VLLMLLM", "openai"),
    P.LLAMA_CPP: ("OpenAILLM", "LlamaCppLLM", "openai"),
    P.LOCALAI: ("OpenAILLM", "LocalAILLM", "openai"),
    P.LMSTUDIO: ("OpenAILLM", "LMStudioLLM", "openai"),
    P.LEMONADE: ("OpenAILLM", "LemonadeLLM", "openai"),
    P.LITELLM: ("OpenAILLM", "LiteLLMLLM", "openai"),
    P.OPENROUTER: ("OpenAILLM", "OpenRouterLLM", "openai"),
    P.GROQ: ("OpenAILLM", "GroqLLM", "openai"),
    P.DEEPSEEK: ("OpenAILLM", "DeepSeekLLM", "openai"),
    P.XAI: ("OpenAILLM", "XAILLM", "openai"),
    P.TOGETHER: ("OpenAILLM", "TogetherLLM", "openai"),
    P.FIREWORKS: ("OpenAILLM", "FireworksLLM", "openai"),
    P.CEREBRAS: ("OpenAILLM", "CerebrasLLM", "openai"),
    P.DEEPINFRA: ("OpenAILLM", "DeepInfraLLM", "openai"),
    P.NVIDIA: ("OpenAILLM", "NvidiaLLM", "openai"),
    P.ANTHROPIC: ("AnthropicLLM", "AnthropicLLM", "anthropic"),
    P.GEMINI: ("GeminiLLM", "GeminiLLM", "gemini"),
    P.MISTRAL: ("MistralLLM", "MistralLLM", "mistral"),
    P.COHERE: ("CohereLLM", "CohereLLM", "cohere"),
    P.OLLAMA: ("OllamaLLM", "OllamaLLM", "ollama"),
    P.BEDROCK: ("BedrockLLM", "BedrockLLM", "bedrock"),
    P.HUGGINGFACE: ("HuggingFaceLLM", "HuggingFaceLLM", "huggingface"),
}

_ALTERNATIVES = ("Run a model locally with OLLAMA, LMSTUDIO, LLAMA_CPP, VLLM or LOCALAI, or use "
                 "a hosted API (OPENAI, ANTHROPIC, GEMINI, MISTRAL, COHERE, BEDROCK, "
                 "OPENROUTER, GROQ, ...).")

# Embedding / rerank providers without chat models.
UNSUPPORTED = {
    P.SENTENCE_TRANSFORMERS: "SENTENCE_TRANSFORMERS runs embedding and rerank models only.",
    P.FASTEMBED: "FASTEMBED runs embedding and rerank models only.",
    P.VOYAGE: "Voyage AI has no chat models.",
    P.JINA: "Jina AI has no chat API.",
}

# Used when LLM_MODEL is empty: small, inexpensive models, as internal work
# (extraction, summaries) runs over every chunk. Providers missing here need
# an explicit model: the one a server runs, an Azure deployment, or a pick
# from a catalog that changes too often for a sensible default.
DEFAULT_MODELS = {
    P.OPENAI: "gpt-5-mini",
    P.ANTHROPIC: "claude-haiku-5-5",
    P.GEMINI: "gemini-2.5-flash",
    P.MISTRAL: "mistral-small-latest",
    P.COHERE: "command-a-03-2025",
    P.OLLAMA: "llama3.2",
    P.DEEPSEEK: "deepseek-chat",
    P.BEDROCK: "amazon.nova-lite-v1:0",
}


class LLMProviderFactory:
    def __init__(self, config):
        self.config = config

    def _model_name(self, provider: P) -> str:
        c = self.config
        if c.LLM_MODEL:
            return c.LLM_MODEL
        if c.LLM_URL and provider in (P.OPENAI, P.HUGGINGFACE):
            raise ValueError(f"Set LLM_MODEL to the model served at {c.LLM_URL}.")
        if provider not in DEFAULT_MODELS:
            raise ValueError(f"{provider.value} needs LLM_MODEL (the model name the server, "
                             "deployment or API serves).")
        return DEFAULT_MODELS[provider]

    def _build_kwargs(self, provider: P) -> dict:
        c = self.config
        url, api_key = c.LLM_URL or None, c.LLM_API_KEY or None
        timing = {"timeout": c.LLM_TIMEOUT}

        if provider == P.OLLAMA:
            return {"host": url, "api_key": api_key, **timing}

        if provider == P.AZURE_OPENAI:
            return {"api_key": api_key, "base_url": url, "max_retries": c.LLM_MAX_RETRIES,
                    "api_version": c.AZURE_OPENAI_API_VERSION, **timing}

        if provider in (P.OPENAI, P.ANTHROPIC, P.COHERE) or \
                _PROVIDERS[provider][0] == "OpenAILLM":
            return {"api_key": api_key, "base_url": url, "max_retries": c.LLM_MAX_RETRIES,
                    **timing}

        if provider == P.MISTRAL:
            return {"api_key": api_key, "base_url": url, **timing}

        if provider == P.GEMINI:
            if api_key and c.GOOGLE_CLOUD_PROJECT:
                raise ValueError("GEMINI: set LLM_API_KEY (Gemini API) or GOOGLE_CLOUD_PROJECT "
                                 "(Vertex AI with Google Cloud credentials), not both.")
            return {"api_key": api_key, "base_url": url,
                    "vertex_project": c.GOOGLE_CLOUD_PROJECT or None,
                    "vertex_location": c.GOOGLE_CLOUD_LOCATION or None, **timing}

        if provider == P.HUGGINGFACE:
            return {"token": api_key, "base_url": url,
                    "inference_provider": c.HUGGINGFACE_INFERENCE_PROVIDER or None, **timing}

        if provider == P.BEDROCK:
            if api_key:
                raise ValueError("BEDROCK uses AWS credentials, not LLM_API_KEY (for a Bedrock "
                                 "API key set AWS_BEARER_TOKEN_BEDROCK).")
            return {"region": c.AWS_REGION or None, "endpoint_url": url,
                    "max_retries": c.LLM_MAX_RETRIES, **timing}

        raise ValueError(f"No connection settings defined for {provider.value}")

    def create(self, provider: str) -> LLMInterface:
        try:
            provider_enum = P(str(provider).strip().upper())
        except ValueError:
            supported = [p.value for p in P if p not in UNSUPPORTED]
            raise ValueError(f"Unknown LLM provider '{provider}'. Supported: {supported}")

        if provider_enum in UNSUPPORTED:
            raise ValueError(f"LLM_PROVIDER={provider_enum.value}: "
                             f"{UNSUPPORTED[provider_enum]} {_ALTERNATIVES}")

        module_name, class_name, extra = _PROVIDERS[provider_enum]
        try:
            module = importlib.import_module(f".providers.{module_name}", package=__package__)
        except ImportError as e:
            raise ImportError(
                f"Client library for the {provider_enum.value} LLM is not installed ({e}). "
                f"Install it with: uv sync --extra {extra}"
            ) from e

        c = self.config
        provider_class = getattr(module, class_name)
        return provider_class(
            model_name=self._model_name(provider_enum),
            temperature=c.LLM_TEMPERATURE,
            max_tokens=c.LLM_MAX_TOKENS,
            structured_output=c.LLM_STRUCTURED_OUTPUT or None,
            **self._build_kwargs(provider_enum),
        )
