from typing import List, Optional

import numpy as np
from sentence_transformers import CrossEncoder

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerError, RerankerInterface


class SentenceTransformersReranker(RerankerInterface):
    """Any sentence-transformers CrossEncoder model, run in-process (CPU,
    CUDA or MPS): ms-marco cross-encoders, BAAI/bge-reranker-*,
    mixedbread-ai/mxbai-rerank-*, jinaai/jina-reranker-* (with
    RERANKER_TRUST_REMOTE_CODE), ... Models download from the Hugging Face
    Hub on first use. Scores are what the model outputs (logits for some)."""

    PROVIDER = RerankerProviderEnums.SENTENCE_TRANSFORMERS
    MAX_BATCH_SIZE = 256

    def __init__(self, model_name: str, device: Optional[str] = None,
                       cache_folder: Optional[str] = None,
                       trust_remote_code: bool = False,
                       token: Optional[str] = None,
                       max_length: Optional[int] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        if max_length is not None and max_length <= 0:
            raise ValueError("RERANKER_MAX_LENGTH must be a positive integer.")
        self.device = device
        self.cache_folder = cache_folder
        self.trust_remote_code = trust_remote_code
        self.token = token
        self.max_length = max_length
        self.client = None

    def connect(self):
        self.client = CrossEncoder(
            self.model_name,
            device=self.device,
            cache_folder=self.cache_folder,
            trust_remote_code=self.trust_remote_code,
            token=self.token,
            max_length=self.max_length,
        )

    def disconnect(self):
        self.client = None

    def _rerank(self, query: str, documents: List[str]):
        scores = np.asarray(self.client.predict(
            [(query, document) for document in documents],
            batch_size=self.batch_size, show_progress_bar=False, convert_to_numpy=True))
        if scores.ndim == 2 and scores.shape[1] == 1:
            scores = scores[:, 0]
        if scores.ndim != 1:
            raise RerankerError(f"'{self.model_name}' outputs {scores.shape[-1]} labels per "
                                "pair; a reranker outputs one relevance score.")
        return scores.tolist()
