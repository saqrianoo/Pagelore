from typing import Optional

import cohere

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse, normalize_finish
from ..chat_format import chat_messages, message_text


class CohereLLM(LLMInterface):
    """Cohere Command models (command-a-03-2025, command-r7b-12-2024, ...).
    With ``base_url`` it also calls Cohere models deployed on Azure AI
    Foundry or another Cohere-compatible endpoint."""

    PROVIDER = P.COHERE
    STRUCTURED_OUTPUT = S.SCHEMA

    FINISH = {"COMPLETE": "stop", "STOP_SEQUENCE": "stop", "MAX_TOKENS": "length"}

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                 base_url: Optional[str] = None, timeout: float = 120.0,
                 max_retries: int = 2, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.client = None

    def connect(self):
        kwargs = {"base_url": self.base_url} if self.base_url else {}
        self.client = cohere.ClientV2(api_key=self.api_key, timeout=self.timeout,
                                      max_retries=self.max_retries, **kwargs)

    def disconnect(self):
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        kwargs = {"max_tokens": request.max_tokens}
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.json_mode == S.SCHEMA:
            kwargs["response_format"] = {"type": "json_object",
                                         "json_schema": request.json_schema}
        elif request.json_mode == S.JSON:
            kwargs["response_format"] = {"type": "json_object"}
        response = self.client.chat(model=self.model_name, messages=chat_messages(request),
                                    **kwargs)
        # Reasoning models add "thinking" items; only "text" items are the reply.
        content = getattr(response.message, "content", None) or []
        tokens = getattr(getattr(response, "usage", None), "tokens", None)
        return LLMResponse(
            text=message_text([item for item in content
                               if getattr(item, "type", "text") == "text"]),
            model=self.model_name,
            finish_reason=normalize_finish(response.finish_reason, self.FINISH),
            input_tokens=_int(getattr(tokens, "input_tokens", None)),
            output_tokens=_int(getattr(tokens, "output_tokens", None)),
            raw=response,
        )


def _int(value) -> Optional[int]:
    return int(value) if value is not None else None
