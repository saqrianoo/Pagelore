from enum import Enum


class LLMProviderEnums(Enum):
    """Chat / completion models Pagelore can call for its own internal work
    (extracting entities, contextualizing chunks, building a glossary, ...);
    Pagelore does not answer questions with them."""

    # Self-hosted servers
    OLLAMA = "OLLAMA"
    HUGGINGFACE = "HUGGINGFACE"              # HF Inference Providers, a TGI server or an Endpoint
    # OpenAI-compatible /v1/chat/completions servers (same client, preset defaults)
    OPENAI_COMPATIBLE = "OPENAI_COMPATIBLE"  # any other: SGLang, Xinference, Text Gen WebUI, ...
    VLLM = "VLLM"
    LLAMA_CPP = "LLAMA_CPP"                  # llama.cpp llama-server
    LOCALAI = "LOCALAI"
    LMSTUDIO = "LMSTUDIO"
    LEMONADE = "LEMONADE"
    LITELLM = "LITELLM"                      # LiteLLM proxy
    # Hosted OpenAI-compatible APIs
    OPENROUTER = "OPENROUTER"
    GROQ = "GROQ"
    DEEPSEEK = "DEEPSEEK"
    XAI = "XAI"
    TOGETHER = "TOGETHER"
    FIREWORKS = "FIREWORKS"
    CEREBRAS = "CEREBRAS"
    DEEPINFRA = "DEEPINFRA"
    NVIDIA = "NVIDIA"                        # NVIDIA NIM (build.nvidia.com or self-hosted)
    # Hosted APIs with their own client
    OPENAI = "OPENAI"
    AZURE_OPENAI = "AZURE_OPENAI"
    ANTHROPIC = "ANTHROPIC"                  # Claude; also Anthropic-compatible endpoints
    GEMINI = "GEMINI"                        # Gemini API or Vertex AI
    MISTRAL = "MISTRAL"
    COHERE = "COHERE"
    BEDROCK = "BEDROCK"                      # any model with the Converse API on AWS Bedrock
    # Embedding / rerank-only providers, listed so the setting is understood
    SENTENCE_TRANSFORMERS = "SENTENCE_TRANSFORMERS"
    FASTEMBED = "FASTEMBED"
    VOYAGE = "VOYAGE"
    JINA = "JINA"


class StructuredOutput(Enum):
    """How a JSON reply is asked for. Every mode validates the reply (and
    asks again once if it is not valid), so they differ only in how much the
    provider itself enforces."""

    SCHEMA = "schema"  # the provider constrains the reply to the JSON schema
    JSON = "json"      # the provider guarantees JSON; the schema is in the prompt
    PROMPT = "prompt"  # only the prompt asks for it (works with any model)
