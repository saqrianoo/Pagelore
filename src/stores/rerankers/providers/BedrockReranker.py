from typing import List, Optional

import boto3

from ..RerankerEnums import RerankerProviderEnums
from ..RerankerInterface import RerankerInterface, scores_from_results


class BedrockReranker(RerankerInterface):
    """Reranker models on AWS Bedrock through the Rerank API
    (bedrock-agent-runtime): amazon.rerank-v1:0 and cohere.rerank-v3-5:0,
    in the regions that offer them. ``model_name`` is a model id or a full
    model ARN. Scores are 0-1 relevance.

    Credentials come from the standard AWS chain (env vars, ~/.aws, IAM
    role)."""

    PROVIDER = RerankerProviderEnums.BEDROCK
    MAX_BATCH_SIZE = 1000

    def __init__(self, model_name: str, region: Optional[str] = None,
                       endpoint_url: Optional[str] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.region = region
        self.endpoint_url = endpoint_url
        self.client = None

    def connect(self):
        self.client = boto3.client("bedrock-agent-runtime", region_name=self.region,
                                   endpoint_url=self.endpoint_url)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    @property
    def model_arn(self) -> str:
        if self.model_name.startswith("arn:"):
            return self.model_name
        meta = self.client.meta
        return (f"arn:{getattr(meta, 'partition', None) or 'aws'}:bedrock:{meta.region_name}::"
                f"foundation-model/{self.model_name}")

    def _rerank(self, query: str, documents: List[str]):
        request = {
            "queries": [{"type": "TEXT", "textQuery": {"text": query}}],
            "sources": [{"type": "INLINE", "inlineDocumentSource": {
                "type": "TEXT", "textDocument": {"text": document}}} for document in documents],
            "rerankingConfiguration": {
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "numberOfResults": len(documents),
                    "modelConfiguration": {"modelArn": self.model_arn},
                },
            },
        }
        results = []
        while True:
            response = self.client.rerank(**request)
            results.extend(response.get("results", []))
            if not response.get("nextToken"):
                break
            request["nextToken"] = response["nextToken"]
        return scores_from_results(results, len(documents),
                                   score_keys=("relevanceScore",))
