from typing import List, Optional

import voyageai

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerInterface, scores_from_results


class VoyageReranker(RerankerInterface):
    """Voyage AI rerankers (rerank-2.5, rerank-2.5-lite, ...). Documents
    longer than the model's context are truncated. Scores are 0-1 relevance."""

    PROVIDER = RerankerProviderEnums.VOYAGE
    MAX_BATCH_SIZE = 1000

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                       base_url: Optional[str] = None, timeout: float = 60.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        self.client = voyageai.Client(api_key=self.api_key, max_retries=2,
                                      timeout=self.timeout, base_url=self.base_url)

    def disconnect(self):
        self.client = None

    def _rerank(self, query: str, documents: List[str]):
        response = self.client.rerank(query, documents, model=self.model_name, truncation=True)
        return scores_from_results(response.results, len(documents))
