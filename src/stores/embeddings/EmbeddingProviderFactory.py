import importlib

from .EmbeddingEnums import EmbeddingProviderEnums as P
from .EmbeddingInterface import EmbeddingInterface


# provider -> (module in .providers, class name, pip extra that installs its client)
_PROVIDERS = {
    P.SENTENCE_TRANSFORMERS: ("SentenceTransformersProvider", "SentenceTransformersProvider", "sentence-transformers"),
    P.FASTEMBED: ("FastEmbedProvider", "FastEmbedProvider", "fastembed"),
    P.OLLAMA: ("OllamaProvider", "OllamaProvider", "ollama"),
    P.OPENAI: ("OpenAIProvider", "OpenAIProvider", "openai"),
    P.AZURE_OPENAI: ("OpenAIProvider", "AzureOpenAIProvider", "openai"),
    P.OPENAI_COMPATIBLE: ("OpenAIProvider", "OpenAICompatibleProvider", "openai"),
    P.LOCALAI: ("OpenAIProvider", "LocalAIProvider", "openai"),
    P.LMSTUDIO: ("OpenAIProvider", "LMStudioProvider", "openai"),
    P.LEMONADE: ("OpenAIProvider", "LemonadeProvider", "openai"),
    P.LITELLM: ("OpenAIProvider", "LiteLLMProvider", "openai"),
    P.OPENROUTER: ("OpenAIProvider", "OpenRouterProvider", "openai"),
    P.COHERE: ("CohereProvider", "CohereProvider", "cohere"),
    P.VOYAGE: ("VoyageProvider", "VoyageProvider", "voyage"),
    P.GEMINI: ("GeminiProvider", "GeminiProvider", "gemini"),
    P.MISTRAL: ("MistralProvider", "MistralProvider", "mistral"),
    P.JINA: ("JinaProvider", "JinaProvider", "jina"),
    P.HUGGINGFACE: ("HuggingFaceProvider", "HuggingFaceProvider", "huggingface"),
    P.BEDROCK: ("BedrockProvider", "BedrockProvider", "bedrock"),
}

# Used when EMBEDDING_MODEL is empty. Providers missing here need an explicit
# model: an Azure deployment name, or the model a local / proxy server runs
# (OpenAI-compatible servers, LocalAI, LM Studio, Lemonade, LiteLLM).
DEFAULT_MODELS = {
    P.SENTENCE_TRANSFORMERS: "sentence-transformers/all-MiniLM-L6-v2",
    P.FASTEMBED: "BAAI/bge-small-en-v1.5",
    P.OLLAMA: "nomic-embed-text",
    P.OPENAI: "text-embedding-3-small",
    P.OPENROUTER: "openai/text-embedding-3-small",
    P.COHERE: "embed-v4.0",
    P.VOYAGE: "voyage-3.5",
    P.GEMINI: "gemini-embedding-001",
    P.MISTRAL: "mistral-embed",
    P.JINA: "jina-embeddings-v3",
    P.HUGGINGFACE: "sentence-transformers/all-MiniLM-L6-v2",
    P.BEDROCK: "amazon.titan-embed-text-v2:0",
}


class EmbeddingProviderFactory:
    def __init__(self, config):
        self.config = config

    def _model_name(self, provider: P) -> str:
        c = self.config
        if c.EMBEDDING_MODEL:
            return c.EMBEDDING_MODEL
        if c.EMBEDDING_URL and provider in (P.OPENAI, P.HUGGINGFACE):
            raise ValueError(
                f"Set EMBEDDING_MODEL to the model served at {c.EMBEDDING_URL}; it is "
                "recorded with every collection so its vectors are never mixed."
            )
        if provider not in DEFAULT_MODELS:
            raise ValueError(f"{provider.value} needs EMBEDDING_MODEL (the model name the server or deployment serves).")
        return DEFAULT_MODELS[provider]

    def _build_kwargs(self, provider: P) -> dict:
        c = self.config
        url, api_key = c.EMBEDDING_URL or None, c.EMBEDDING_API_KEY or None

        if provider == P.SENTENCE_TRANSFORMERS:
            return {"device": c.EMBEDDING_DEVICE or None, "token": api_key,
                    "trust_remote_code": c.EMBEDDING_TRUST_REMOTE_CODE}

        if provider == P.FASTEMBED:
            return {}

        if provider == P.OLLAMA:
            return {"host": url, "api_key": api_key}

        if provider in (P.OPENAI, P.OPENAI_COMPATIBLE, P.LOCALAI, P.LMSTUDIO, P.LEMONADE,
                        P.LITELLM, P.OPENROUTER, P.COHERE, P.VOYAGE, P.MISTRAL, P.JINA):
            return {"api_key": api_key, "base_url": url}

        if provider == P.AZURE_OPENAI:
            return {"api_key": api_key, "base_url": url,
                    "api_version": c.AZURE_OPENAI_API_VERSION}

        if provider == P.GEMINI:
            return {"api_key": api_key, "base_url": url,
                    "vertex_project": c.GOOGLE_CLOUD_PROJECT or None,
                    "vertex_location": c.GOOGLE_CLOUD_LOCATION or None}

        if provider == P.HUGGINGFACE:
            return {"token": api_key, "base_url": url,
                    "inference_provider": c.HUGGINGFACE_INFERENCE_PROVIDER or None}

        if provider == P.BEDROCK:
            return {"region": c.AWS_REGION or None, "endpoint_url": url}

        raise ValueError(f"No connection settings defined for {provider.value}")

    def create(self, provider: str) -> EmbeddingInterface:
        try:
            provider_enum = P(str(provider).upper())
        except ValueError:
            supported = [p.value for p in P]
            raise ValueError(f"Unknown embedding provider '{provider}'. Supported: {supported}")

        module_name, class_name, extra = _PROVIDERS[provider_enum]

        try:
            module = importlib.import_module(f".providers.{module_name}", package=__package__)
        except ImportError as e:
            raise ImportError(
                f"Client library for {provider_enum.value} is not installed ({e}). "
                f"Install it with: uv sync --extra {extra}"
            ) from e

        c = self.config
        provider_class = getattr(module, class_name)
        return provider_class(
            model_name=self._model_name(provider_enum),
            dimensions=c.EMBEDDING_DIMENSIONS,
            batch_size=c.EMBEDDING_BATCH_SIZE,
            query_prefix=c.EMBEDDING_QUERY_PREFIX,
            document_prefix=c.EMBEDDING_DOCUMENT_PREFIX,
            normalize=c.EMBEDDING_NORMALIZE,
            **self._build_kwargs(provider_enum),
        )
