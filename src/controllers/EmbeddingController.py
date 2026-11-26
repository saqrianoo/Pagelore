from typing import List

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from stores.embeddings.EmbeddingEnums import InputType
from stores.embeddings.EmbeddingInterface import EmbeddingInterface


class EmbeddingController(BaseController):
    """Async facade over the shared embedding client created in the app lifespan."""

    def __init__(self, embedding_client: EmbeddingInterface):
        super().__init__()
        self.embedding_client = embedding_client

    async def get_model_info(self) -> dict:
        return await run_in_threadpool(self.embedding_client.info)

    async def embed(self, texts: List[str],
                          input_type: InputType = InputType.DOCUMENT) -> List[List[float]]:
        embed = (self.embedding_client.embed_queries if input_type == InputType.QUERY
                 else self.embedding_client.embed_documents)
        return await run_in_threadpool(embed, texts)
