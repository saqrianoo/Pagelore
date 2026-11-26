from typing import List, Optional

from google import genai
from google.genai import types

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class GeminiProvider(EmbeddingInterface):
    """Google embeddings through the Gemini API (API key) or Vertex AI
    (``vertex_project`` + ``vertex_location``, Google Cloud credentials).
    Uses the RETRIEVAL_QUERY / RETRIEVAL_DOCUMENT task types."""

    PROVIDER = EmbeddingProviderEnums.GEMINI
    MAX_BATCH_SIZE = 100
    SUPPORTS_DIMENSIONS = True  # output_dimensionality (gemini-embedding-001: 128-3072)

    TASK_TYPES = {InputType.QUERY: "RETRIEVAL_QUERY", InputType.DOCUMENT: "RETRIEVAL_DOCUMENT"}

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None,
                       vertex_project: Optional[str] = None,
                       vertex_location: Optional[str] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.vertex_project = vertex_project
        self.vertex_location = vertex_location
        self.client = None

    def connect(self):
        http_options = types.HttpOptions(base_url=self.base_url) if self.base_url else None
        if self.vertex_project:
            self.client = genai.Client(vertexai=True, project=self.vertex_project,
                                       location=self.vertex_location or "us-central1",
                                       http_options=http_options)
        else:
            self.client = genai.Client(api_key=self.api_key, http_options=http_options)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _embed(self, texts: List[str], input_type: InputType):
        response = self.client.models.embed_content(
            model=self.model_name,
            contents=texts,
            config=types.EmbedContentConfig(
                task_type=self.TASK_TYPES[input_type],
                output_dimensionality=self.dimensions,
            ),
        )
        return [embedding.values for embedding in response.embeddings]
