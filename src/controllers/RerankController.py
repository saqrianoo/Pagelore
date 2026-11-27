from typing import List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from stores.rerankers.RerankerInterface import RerankerInterface


class RerankerNotConfiguredError(Exception):
    def __init__(self):
        super().__init__("No reranker is configured: set RERANKER_PROVIDER (and RERANKER_MODEL) "
                         "and restart the app.")


class RerankController(BaseController):
    """Async facade over the shared reranker client created in the app
    lifespan (``None`` when RERANKER_PROVIDER is empty)."""

    def __init__(self, reranker_client: Optional[RerankerInterface]):
        super().__init__()
        self.reranker_client = reranker_client

    def _client(self) -> RerankerInterface:
        if self.reranker_client is None:
            raise RerankerNotConfiguredError()
        return self.reranker_client

    async def get_model_info(self) -> dict:
        return await run_in_threadpool(self._client().info)

    async def rerank(self, query: str, documents: List[str],
                           top_n: Optional[int] = None) -> List[Tuple[int, float]]:
        return await run_in_threadpool(self._client().rerank, query, documents, top_n)
