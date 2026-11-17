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

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True
    )


def get_settings() -> Settings:
    return Settings()
