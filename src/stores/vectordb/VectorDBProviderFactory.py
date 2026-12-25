import importlib
import os

from .VectorDBEnums import VectorDBEnums
from .VectorDBInterface import VectorDBInterface
from controllers import BaseController


# provider -> (module in .providers, class name, pip extra that installs its client)
_PROVIDERS = {
    VectorDBEnums.QDRANT: ("QdrantDBProvider", "QdrantDBProvider", None),
    VectorDBEnums.CHROMA: ("ChromaDBProvider", "ChromaDBProvider", "chroma"),
    VectorDBEnums.PINECONE: ("PineconeDBProvider", "PineconeDBProvider", "pinecone"),
    VectorDBEnums.WEAVIATE: ("WeaviateDBProvider", "WeaviateDBProvider", "weaviate"),
    VectorDBEnums.MILVUS: ("MilvusDBProvider", "MilvusDBProvider", "milvus"),
    VectorDBEnums.PGVECTOR: ("PGVectorDBProvider", "PGVectorDBProvider", "pgvector"),
    VectorDBEnums.FAISS: ("FaissDBProvider", "FaissDBProvider", "faiss"),
    VectorDBEnums.LANCEDB: ("LanceDBProvider", "LanceDBProvider", "lancedb"),
    VectorDBEnums.ELASTICSEARCH: ("ElasticsearchDBProvider", "ElasticsearchDBProvider", "elasticsearch"),
}


class VectorDBProviderFactory:
    def __init__(self, config):
        self.config = config
        self.base_controller = BaseController()

    def _local_path(self, provider: VectorDBEnums) -> str:
        # Each embedded provider gets its own folder so switching providers never collides.
        return self.base_controller.get_database_path(
            db_name=os.path.join(self.config.VECTOR_DB_PATH, provider.value.lower())
        )

    def _build_kwargs(self, provider: VectorDBEnums) -> dict:
        c = self.config
        url, api_key = c.VECTOR_DB_URL or None, c.VECTOR_DB_API_KEY or None

        if provider == VectorDBEnums.QDRANT and url:
            return {"url": url, "api_key": api_key, "hnsw_ef": c.QDRANT_HNSW_EF,
                    "quantization_bits": c.QDRANT_QUANTIZATION_BITS}

        if provider in (VectorDBEnums.QDRANT, VectorDBEnums.CHROMA):
            if url:
                return {"url": url, "api_key": api_key}
            return {"db_path": self._local_path(provider)}

        if provider == VectorDBEnums.MILVUS:
            if url:
                return {"uri": url, "token": api_key}
            return {"uri": os.path.join(self._local_path(provider), "milvus.db")}

        if provider == VectorDBEnums.LANCEDB:
            if url:
                return {"uri": url, "api_key": api_key}
            return {"uri": self._local_path(provider)}

        if provider == VectorDBEnums.FAISS:
            return {"db_path": self._local_path(provider)}

        if provider == VectorDBEnums.PINECONE:
            return {"api_key": api_key, "cloud": c.PINECONE_CLOUD, "region": c.PINECONE_REGION}

        if provider == VectorDBEnums.WEAVIATE:
            return {"url": url, "api_key": api_key}

        if provider == VectorDBEnums.PGVECTOR:
            return {"url": url}

        if provider == VectorDBEnums.ELASTICSEARCH:
            return {"url": url, "api_key": api_key}

        raise ValueError(f"No connection settings defined for {provider.value}")

    def create(self, provider: str) -> VectorDBInterface:
        try:
            provider_enum = VectorDBEnums(str(provider).upper())
        except ValueError:
            supported = [p.value for p in VectorDBEnums]
            raise ValueError(f"Unknown vector DB provider '{provider}'. Supported: {supported}")

        module_name, class_name, extra = _PROVIDERS[provider_enum]

        try:
            module = importlib.import_module(f".providers.{module_name}", package=__package__)
        except ImportError as e:
            hint = f" Install it with: uv sync --extra {extra}" if extra else ""
            raise ImportError(
                f"Client library for {provider_enum.value} is not installed ({e}).{hint}"
            ) from e

        provider_class = getattr(module, class_name)
        return provider_class(
            distance_method=self.config.VECTOR_DB_DISTANCE_METHOD,
            **self._build_kwargs(provider_enum),
        )
