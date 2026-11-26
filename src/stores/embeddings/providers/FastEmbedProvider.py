from typing import List, Optional

from fastembed import TextEmbedding

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class FastEmbedProvider(EmbeddingInterface):
    """Qdrant's FastEmbed: ONNX models run in-process, no torch needed.
    See ``TextEmbedding.list_supported_models()`` for the model names."""

    PROVIDER = EmbeddingProviderEnums.FASTEMBED
    MAX_BATCH_SIZE = 256

    def __init__(self, model_name: str, cache_dir: Optional[str] = None,
                       threads: Optional[int] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.cache_dir = cache_dir
        self.threads = threads
        self.client = None

    def connect(self):
        self.client = TextEmbedding(
            model_name=self.model_name, cache_dir=self.cache_dir, threads=self.threads,
        )

    def disconnect(self):
        self.client = None

    def _model_dimension(self) -> Optional[int]:
        return self.client.embedding_size

    def _embed(self, texts: List[str], input_type: InputType):
        if input_type == InputType.QUERY:
            vectors = self.client.query_embed(texts)
        else:
            vectors = self.client.passage_embed(texts, batch_size=self.batch_size)
        return [v.tolist() for v in vectors]
