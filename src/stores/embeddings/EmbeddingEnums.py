from enum import Enum


class EmbeddingProviderEnums(Enum):
    # Local (run in-process, no API key)
    SENTENCE_TRANSFORMERS = "SENTENCE_TRANSFORMERS"
    FASTEMBED = "FASTEMBED"
    # Self-hosted servers
    OLLAMA = "OLLAMA"
    HUGGINGFACE = "HUGGINGFACE"      # HF Inference Providers or a TEI server
    # OpenAI-compatible /v1/embeddings servers (same client, preset defaults)
    OPENAI_COMPATIBLE = "OPENAI_COMPATIBLE"  # any other: vLLM, llama.cpp, Together, ...
    LOCALAI = "LOCALAI"
    LMSTUDIO = "LMSTUDIO"
    LEMONADE = "LEMONADE"
    LITELLM = "LITELLM"                      # LiteLLM proxy
    OPENROUTER = "OPENROUTER"
    # Hosted APIs
    OPENAI = "OPENAI"
    AZURE_OPENAI = "AZURE_OPENAI"
    COHERE = "COHERE"
    VOYAGE = "VOYAGE"
    GEMINI = "GEMINI"                # Gemini API or Vertex AI
    MISTRAL = "MISTRAL"
    JINA = "JINA"
    BEDROCK = "BEDROCK"              # Amazon Titan and Cohere models on AWS Bedrock


class InputType(Enum):
    """Retrieval models embed a search query differently from the passages
    it should find; each provider maps this to its own option."""

    QUERY = "query"
    DOCUMENT = "document"
