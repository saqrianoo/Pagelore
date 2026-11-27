import importlib

from .RerankerEnums import RerankerProviderEnums as P
from .RerankerInterface import RerankerInterface


# provider -> (module in .providers, class name, pip extra that installs its client)
_PROVIDERS = {
    P.SENTENCE_TRANSFORMERS: ("SentenceTransformersReranker", "SentenceTransformersReranker",
                              "sentence-transformers"),
    P.FASTEMBED: ("FastEmbedReranker", "FastEmbedReranker", "fastembed"),
    P.COHERE: ("CohereReranker", "CohereReranker", "cohere"),
    P.VOYAGE: ("VoyageReranker", "VoyageReranker", "voyage"),
    P.JINA: ("HTTPReranker", "JinaReranker", "jina"),
    P.HUGGINGFACE: ("HTTPReranker", "HuggingFaceReranker", "rerank-http"),
    P.OPENAI_COMPATIBLE: ("HTTPReranker", "OpenAICompatibleReranker", "rerank-http"),
    P.LOCALAI: ("HTTPReranker", "LocalAIReranker", "rerank-http"),
    P.LEMONADE: ("HTTPReranker", "LemonadeReranker", "rerank-http"),
    P.LITELLM: ("HTTPReranker", "LiteLLMReranker", "rerank-http"),
    P.OPENROUTER: ("HTTPReranker", "OpenRouterReranker", "rerank-http"),
    P.BEDROCK: ("BedrockReranker", "BedrockReranker", "bedrock"),
    P.GEMINI: ("GeminiReranker", "GeminiReranker", "gemini"),
}

_ALTERNATIVES = ("Use a local reranker (SENTENCE_TRANSFORMERS, FASTEMBED), a rerank API "
                 "(COHERE, VOYAGE, JINA, BEDROCK, GEMINI, OPENROUTER) or a server with a "
                 "rerank endpoint (OPENAI_COMPATIBLE, LOCALAI, LEMONADE, LITELLM, HUGGINGFACE).")

# Providers with embeddings but no rerank API.
UNSUPPORTED = {
    P.OPENAI: "OpenAI has no rerank API.",
    P.AZURE_OPENAI: "Azure OpenAI has no rerank API; for Cohere Rerank deployed on Azure AI "
                    "Foundry use COHERE with RERANKER_URL set to the deployment endpoint.",
    P.MISTRAL: "Mistral has no rerank API.",
    P.OLLAMA: "Ollama has no rerank API; serve the reranker with llama.cpp "
              "(llama-server --reranking) or LocalAI and use OPENAI_COMPATIBLE or LOCALAI.",
    P.LMSTUDIO: "LM Studio has no rerank API.",
}

# Used when RERANKER_MODEL is empty. Providers missing here need an explicit
# model: the one a server runs (OPENAI_COMPATIBLE, LOCALAI, LEMONADE,
# LITELLM, HUGGINGFACE).
DEFAULT_MODELS = {
    P.SENTENCE_TRANSFORMERS: "cross-encoder/ms-marco-MiniLM-L6-v2",
    P.FASTEMBED: "Xenova/ms-marco-MiniLM-L-6-v2",
    P.COHERE: "rerank-v3.5",
    P.VOYAGE: "rerank-2.5",
    P.JINA: "jina-reranker-v2-base-multilingual",
    P.OPENROUTER: "cohere/rerank-v3.5",
    P.BEDROCK: "amazon.rerank-v1:0",
    P.GEMINI: "semantic-ranker-default@latest",
}


class RerankerProviderFactory:
    def __init__(self, config):
        self.config = config

    def _model_name(self, provider: P) -> str:
        if self.config.RERANKER_MODEL:
            return self.config.RERANKER_MODEL
        if provider not in DEFAULT_MODELS:
            raise ValueError(f"{provider.value} needs RERANKER_MODEL (the reranker model the "
                             "server runs).")
        return DEFAULT_MODELS[provider]

    def _build_kwargs(self, provider: P) -> dict:
        c = self.config
        url, api_key = c.RERANKER_URL or None, c.RERANKER_API_KEY or None

        if provider == P.SENTENCE_TRANSFORMERS:
            return {"device": c.RERANKER_DEVICE or None, "token": api_key,
                    "trust_remote_code": c.RERANKER_TRUST_REMOTE_CODE,
                    "max_length": c.RERANKER_MAX_LENGTH}

        if provider == P.FASTEMBED:
            return {}

        if provider in (P.COHERE, P.VOYAGE, P.JINA, P.HUGGINGFACE, P.OPENAI_COMPATIBLE,
                        P.LOCALAI, P.LEMONADE, P.LITELLM, P.OPENROUTER):
            return {"api_key": api_key, "base_url": url}

        if provider == P.BEDROCK:
            return {"region": c.AWS_REGION or None, "endpoint_url": url}

        if provider == P.GEMINI:
            return {"api_key": api_key, "base_url": url,
                    "project": c.GOOGLE_CLOUD_PROJECT or None}

        raise ValueError(f"No connection settings defined for {provider.value}")

    def create(self, provider: str) -> RerankerInterface:
        try:
            provider_enum = P(str(provider).strip().upper())
        except ValueError:
            supported = [p.value for p in P if p not in UNSUPPORTED]
            raise ValueError(f"Unknown reranker provider '{provider}'. Supported: {supported}")

        if provider_enum in UNSUPPORTED:
            raise ValueError(f"RERANKER_PROVIDER={provider_enum.value}: "
                             f"{UNSUPPORTED[provider_enum]} {_ALTERNATIVES}")

        module_name, class_name, extra = _PROVIDERS[provider_enum]
        try:
            module = importlib.import_module(f".providers.{module_name}", package=__package__)
        except ImportError as e:
            raise ImportError(
                f"Client library for the {provider_enum.value} reranker is not installed ({e}). "
                f"Install it with: uv sync --extra {extra}"
            ) from e

        provider_class = getattr(module, class_name)
        return provider_class(
            model_name=self._model_name(provider_enum),
            batch_size=self.config.RERANKER_BATCH_SIZE,
            **self._build_kwargs(provider_enum),
        )
