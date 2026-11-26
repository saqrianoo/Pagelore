from typing import List, Optional

from sentence_transformers import SentenceTransformer

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class SentenceTransformersProvider(EmbeddingInterface):
    """Any sentence-transformers model, run in-process (CPU, CUDA or MPS).
    Models download from the Hugging Face Hub on first use.

    Uses the model's own query/document prompts when it defines them
    (``encode_query`` / ``encode_document``), so only set
    EMBEDDING_QUERY_PREFIX / EMBEDDING_DOCUMENT_PREFIX for models that don't.
    """

    PROVIDER = EmbeddingProviderEnums.SENTENCE_TRANSFORMERS
    MAX_BATCH_SIZE = 256
    SUPPORTS_DIMENSIONS = True  # truncate_dim, for Matryoshka models

    def __init__(self, model_name: str, device: Optional[str] = None,
                       cache_folder: Optional[str] = None,
                       trust_remote_code: bool = False,
                       token: Optional[str] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.device = device
        self.cache_folder = cache_folder
        self.trust_remote_code = trust_remote_code
        self.token = token
        self.client = None

    def connect(self):
        self.client = SentenceTransformer(
            self.model_name,
            device=self.device,
            cache_folder=self.cache_folder,
            trust_remote_code=self.trust_remote_code,
            token=self.token,
            truncate_dim=self.dimensions,
        )

    def disconnect(self):
        self.client = None

    def _model_dimension(self) -> Optional[int]:
        get_size = (getattr(self.client, "get_embedding_dimension", None)
                    or self.client.get_sentence_embedding_dimension)
        return get_size()

    def _embed(self, texts: List[str], input_type: InputType):
        encode = (self.client.encode_query if input_type == InputType.QUERY
                  else self.client.encode_document)
        return encode(texts, batch_size=self.batch_size, convert_to_numpy=True).tolist()
