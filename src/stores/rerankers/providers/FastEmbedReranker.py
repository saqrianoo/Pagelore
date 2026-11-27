from typing import List, Optional

from fastembed.rerank.cross_encoder import TextCrossEncoder

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerInterface


class FastEmbedReranker(RerankerInterface):
    """Qdrant's FastEmbed cross-encoders: ONNX models run in-process, no
    torch needed. See ``TextCrossEncoder.list_supported_models()`` for the
    model names (Xenova/ms-marco-MiniLM-*, BAAI/bge-reranker-base,
    jinaai/jina-reranker-v2-base-multilingual, ...)."""

    PROVIDER = RerankerProviderEnums.FASTEMBED
    MAX_BATCH_SIZE = 256

    def __init__(self, model_name: str, cache_dir: Optional[str] = None,
                       threads: Optional[int] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.cache_dir = cache_dir
        self.threads = threads
        self.client = None

    def connect(self):
        self.client = TextCrossEncoder(model_name=self.model_name, cache_dir=self.cache_dir,
                                       threads=self.threads)

    def disconnect(self):
        self.client = None

    def _rerank(self, query: str, documents: List[str]):
        return list(self.client.rerank(query, documents, batch_size=self.batch_size))
