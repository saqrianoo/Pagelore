from enum import Enum


class RerankerProviderEnums(Enum):
    """The same provider names as the embedding providers. OPENAI,
    AZURE_OPENAI, MISTRAL, OLLAMA and LMSTUDIO are listed so a setting is
    understood, but they have no rerank API; the factory says which
    providers to use instead."""

    # Local (run in-process, no API key)
    SENTENCE_TRANSFORMERS = "SENTENCE_TRANSFORMERS"  # CrossEncoder models
    FASTEMBED = "FASTEMBED"                          # ONNX cross-encoders
    # Self-hosted servers
    OLLAMA = "OLLAMA"                                # no rerank API
    HUGGINGFACE = "HUGGINGFACE"                      # a TEI server / Inference Endpoint
    # Servers with a Cohere / Jina style POST /rerank
    OPENAI_COMPATIBLE = "OPENAI_COMPATIBLE"          # vLLM, llama.cpp, Infinity, Together, ...
    LOCALAI = "LOCALAI"
    LMSTUDIO = "LMSTUDIO"                            # no rerank API
    LEMONADE = "LEMONADE"
    LITELLM = "LITELLM"                              # LiteLLM proxy
    OPENROUTER = "OPENROUTER"
    # Hosted APIs
    OPENAI = "OPENAI"                                # no rerank API
    AZURE_OPENAI = "AZURE_OPENAI"                    # no rerank API
    COHERE = "COHERE"                                # also Cohere on Azure AI Foundry
    VOYAGE = "VOYAGE"
    GEMINI = "GEMINI"                                # Vertex AI Ranking API
    MISTRAL = "MISTRAL"                              # no rerank API
    JINA = "JINA"
    BEDROCK = "BEDROCK"                              # Amazon Rerank and Cohere Rerank
