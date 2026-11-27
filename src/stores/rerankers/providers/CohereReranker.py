from typing import List, Optional

import cohere

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerInterface, scores_from_results


class CohereReranker(RerankerInterface):
    """Cohere Rerank (rerank-v3.5, rerank-multilingual-v3.0, ...). With
    ``base_url`` it also calls Cohere Rerank deployed on Azure AI Foundry or
    another Cohere-compatible endpoint. Scores are 0-1 relevance."""

    PROVIDER = RerankerProviderEnums.COHERE
    MAX_BATCH_SIZE = 1000

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        kwargs = {"base_url": self.base_url} if self.base_url else {}
        self.client = cohere.ClientV2(api_key=self.api_key, timeout=self.timeout,
                                      max_retries=2, **kwargs)

    def disconnect(self):
        self.client = None

    def _rerank(self, query: str, documents: List[str]):
        response = self.client.rerank(model=self.model_name, query=query, documents=documents,
                                      top_n=len(documents))
        return scores_from_results(response.results, len(documents))
