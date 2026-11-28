from typing import Optional

import boto3
from botocore.config import Config

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse, normalize_finish


class BedrockLLM(LLMInterface):
    """Chat models on AWS Bedrock through the Converse API: Amazon Nova,
    Claude, Llama, Mistral, Cohere, DeepSeek, ... including cross-region
    inference profile ids such as ``us.amazon.nova-lite-v1:0``.

    Credentials come from the standard AWS chain (env vars, ~/.aws, IAM
    role, or AWS_BEARER_TOKEN_BEDROCK for a Bedrock API key). JSON replies
    are asked for in the prompt (Converse has no JSON mode).
    """

    PROVIDER = P.BEDROCK
    STRUCTURED_OUTPUT = S.PROMPT
    STRUCTURED_MODES = frozenset({S.PROMPT})

    FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
              "content_filtered": "content_filter", "guardrail_intervened": "content_filter",
              "model_context_window_exceeded": "length"}

    def __init__(self, model_name: str, region: Optional[str] = None,
                 endpoint_url: Optional[str] = None, timeout: float = 120.0,
                 max_retries: int = 2, **kwargs):
        super().__init__(model_name, **kwargs)
        self.region = region
        self.endpoint_url = endpoint_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.client = None

    def connect(self):
        config = Config(read_timeout=self.timeout,
                        retries={"max_attempts": self.max_retries + 1, "mode": "standard"})
        self.client = boto3.client("bedrock-runtime", region_name=self.region,
                                   endpoint_url=self.endpoint_url, config=config)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        inference = {"maxTokens": request.max_tokens}
        if request.temperature is not None:
            inference["temperature"] = request.temperature
        kwargs = {"system": [{"text": request.system}]} if request.system else {}
        response = self.client.converse(
            modelId=self.model_name,
            messages=[{"role": m.role, "content": [{"text": m.content}]}
                      for m in request.messages],
            inferenceConfig=inference,
            **kwargs,
        )
        content = response.get("output", {}).get("message", {}).get("content", [])
        usage = response.get("usage", {})
        return LLMResponse(
            # Reasoning models add reasoningContent blocks; only text is the reply.
            text="".join(block["text"] for block in content if "text" in block),
            model=self.model_name,
            finish_reason=normalize_finish(response.get("stopReason"), self.FINISH),
            input_tokens=usage.get("inputTokens"),
            output_tokens=usage.get("outputTokens"),
            raw=response,
        )
