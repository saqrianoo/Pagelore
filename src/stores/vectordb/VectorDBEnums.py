from enum import Enum

class VectorDBEnums(Enum):
    QDRANT = "QDRANT"
    CHROMA = "CHROMA"
    PINECONE = "PINECONE"
    WEAVIATE = "WEAVIATE"
    MILVUS = "MILVUS"
    PGVECTOR = "PGVECTOR"
    FAISS = "FAISS"
    LANCEDB = "LANCEDB"
    ELASTICSEARCH = "ELASTICSEARCH"

class DistanceMethodEnums(Enum):
    COSINE = "cosine"
    DOT = "dot"
