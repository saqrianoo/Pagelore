from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List, Optional

class Settings(BaseSettings):
    # ========================= App Config =========================
    APP_NAME: str
    APP_VERSION: str

    # ========================= Vector DB Config =========================
    # One of: QDRANT, CHROMA, PINECONE, WEAVIATE, MILVUS, PGVECTOR, FAISS, LANCEDB, ELASTICSEARCH
    VECTOR_DB_BACKEND: str = "QDRANT"
    # Folder (under src/assets/database) for embedded providers when no URL is set
    VECTOR_DB_PATH: str = "vector_db"
    # cosine | dot
    VECTOR_DB_DISTANCE_METHOD: str = "cosine"
    # Server / cloud connection (leave empty to use embedded mode where supported)
    VECTOR_DB_URL: Optional[str] = None
    VECTOR_DB_API_KEY: Optional[str] = None
    # Pinecone serverless index location
    PINECONE_CLOUD: str = "aws"
    PINECONE_REGION: str = "us-east-1"

    # ========================= Embedding Config =========================
    # One of: SENTENCE_TRANSFORMERS, FASTEMBED, OLLAMA, OPENAI, AZURE_OPENAI, GEMINI,
    # COHERE, VOYAGE, MISTRAL, JINA, HUGGINGFACE, BEDROCK, OPENROUTER, LOCALAI,
    # LMSTUDIO, LEMONADE, LITELLM, OPENAI_COMPATIBLE
    EMBEDDING_PROVIDER: str = "SENTENCE_TRANSFORMERS"
    # Empty = the provider's default model
    EMBEDDING_MODEL: Optional[str] = None
    # Shorter vectors for models that support it (Matryoshka / output dimension)
    EMBEDDING_DIMENSIONS: Optional[int] = None
    EMBEDDING_API_KEY: Optional[str] = None
    # Server / endpoint (Ollama host, OpenAI-compatible base URL, TEI, Azure endpoint, ...)
    EMBEDDING_URL: Optional[str] = None
    # Texts per request (capped by each provider's limit)
    EMBEDDING_BATCH_SIZE: Optional[int] = None
    # Prepended to texts, for models that expect them and have no native option
    EMBEDDING_QUERY_PREFIX: str = ""
    EMBEDDING_DOCUMENT_PREFIX: str = ""
    # L2-normalize vectors (needed for the dot distance method)
    EMBEDDING_NORMALIZE: bool = True
    # Provider-specific
    EMBEDDING_DEVICE: Optional[str] = None                # sentence-transformers: cpu | cuda | mps
    EMBEDDING_TRUST_REMOTE_CODE: bool = False             # sentence-transformers
    AZURE_OPENAI_API_VERSION: str = "2024-10-21"
    GOOGLE_CLOUD_PROJECT: Optional[str] = None            # Gemini on Vertex AI
    GOOGLE_CLOUD_LOCATION: Optional[str] = None
    HUGGINGFACE_INFERENCE_PROVIDER: Optional[str] = None  # e.g. hf-inference
    AWS_REGION: Optional[str] = None                      # Bedrock

    # ========================= Metadata DB Config =========================
    # Postgres database that records each collection's embedding model (and,
    # later, documents and chunks). Docker Compose runs it; see docker/.
    POSTGRES_USERNAME: str
    POSTGRES_PASSWORD: str
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_MAIN_DATABASE: str = "pagelore"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        # `KEY=` in .env means "use the default", not an empty string.
        env_ignore_empty=True,
    )


def get_settings() -> Settings:
    return Settings()
