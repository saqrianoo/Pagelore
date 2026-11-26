import json
from typing import List, Optional

import boto3

from ..EmbeddingEnums import EmbeddingProviderEnums, InputType
from ..EmbeddingInterface import EmbeddingInterface


class BedrockProvider(EmbeddingInterface):
    """Embedding models on AWS Bedrock: Amazon Titan Text Embeddings (v1, v2)
    and Cohere Embed (v3, v4), including cross-region inference profile ids
    such as ``us.cohere.embed-v4:0``.

    Credentials come from the standard AWS chain (env vars, ~/.aws, IAM
    role, or AWS_BEARER_TOKEN_BEDROCK for a Bedrock API key).
    """

    PROVIDER = EmbeddingProviderEnums.BEDROCK
    MAX_BATCH_SIZE = 96
    SUPPORTS_DIMENSIONS = True  # Titan v2 and Cohere v4 only, checked below

    COHERE_INPUT_TYPES = {InputType.QUERY: "search_query", InputType.DOCUMENT: "search_document"}

    def __init__(self, model_name: str, region: Optional[str] = None,
                       endpoint_url: Optional[str] = None, **kwargs):
        super().__init__(model_name, **kwargs)
        self.region = region
        self.endpoint_url = endpoint_url
        self.client = None

        model = model_name.lower()
        if "amazon.titan-embed-text" in model:
            self.family = "titan"
            dimensions_ok = "v2" in model
        elif "cohere.embed" in model:
            self.family = "cohere"
            dimensions_ok = "v4" in model
        else:
            raise ValueError(
                f"Unsupported Bedrock embedding model '{model_name}'. "
                "Supported: amazon.titan-embed-text-v1/v2, cohere.embed-*."
            )
        if self.dimensions and not dimensions_ok:
            raise ValueError(f"'{model_name}' does not support EMBEDDING_DIMENSIONS.")

    def connect(self):
        self.client = boto3.client("bedrock-runtime", region_name=self.region,
                                   endpoint_url=self.endpoint_url)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _invoke(self, body: dict) -> dict:
        response = self.client.invoke_model(
            modelId=self.model_name,
            body=json.dumps(body),
            contentType="application/json",
            accept="application/json",
        )
        return json.loads(response["body"].read())

    def _embed(self, texts: List[str], input_type: InputType):
        if self.family == "titan":
            # Titan embeds one text per request and has no query/document option.
            vectors = []
            for text in texts:
                body = {"inputText": text}
                if self.dimensions:
                    body["dimensions"] = self.dimensions
                vectors.append(self._invoke(body)["embedding"])
            return vectors

        body = {
            "texts": texts,
            "input_type": self.COHERE_INPUT_TYPES[input_type],
            "embedding_types": ["float"],
            "truncate": "END",
        }
        if self.dimensions:
            body["output_dimension"] = self.dimensions
        embeddings = self._invoke(body)["embeddings"]
        return embeddings["float"] if isinstance(embeddings, dict) else embeddings
