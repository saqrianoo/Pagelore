from typing import List, Optional

import numpy as np
from huggingface_hub import InferenceClient

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class HuggingFaceProvider(EmbeddingInterface):
    """Feature extraction through Hugging Face: a Text Embeddings Inference
    (TEI) server or Inference Endpoint when ``base_url`` is set, else HF
    Inference Providers with the model id. With a TEI server,
    ``model_name`` is the label recorded for the collections; set it to the
    model the server runs.

    Use the prefix settings for models that expect query/passage prefixes."""

    PROVIDER = EmbeddingProviderEnums.HUGGINGFACE
    MAX_BATCH_SIZE = 32  # TEI's default --max-client-batch-size
    SUPPORTS_DIMENSIONS = True  # TEI, Matryoshka models

    def __init__(self, model_name: str, token: Optional[str] = None,
                       base_url: Optional[str] = None,
                       inference_provider: Optional[str] = None,
                       timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.token = token
        self.base_url = base_url
        self.inference_provider = inference_provider
        self.timeout = timeout
        self.client = None

    def connect(self):
        if self.base_url:
            self.client = InferenceClient(base_url=self.base_url, token=self.token,
                                          timeout=self.timeout)
        else:
            self.client = InferenceClient(model=self.model_name, token=self.token,
                                          provider=self.inference_provider,
                                          timeout=self.timeout)

    def disconnect(self):
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        kwargs = {"dimensions": self.dimensions} if self.dimensions else {}
        vectors = np.asarray(self.client.feature_extraction(texts, truncate=True, **kwargs))
        if vectors.ndim != 2:
            raise ValueError(
                f"'{self.model_name}' returned token embeddings (shape {vectors.shape}); "
                "use a sentence-embedding model."
            )
        return vectors.tolist()
