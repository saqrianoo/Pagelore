from typing import Optional

import anthropic

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse, closed_schema, normalize_finish


class AnthropicLLM(LLMInterface):
    """Claude models through the Anthropic API. ``base_url`` points it at an
    Anthropic-compatible endpoint (a LiteLLM proxy, a gateway, ...).

    JSON schema replies use structured outputs (``output_config.format``);
    there is no plain JSON mode. The temperature is sent only when set:
    recent models fix their own sampling."""

    PROVIDER = P.ANTHROPIC
    STRUCTURED_OUTPUT = S.SCHEMA
    STRUCTURED_MODES = frozenset({S.SCHEMA, S.PROMPT})

    FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
              "refusal": "refusal", "model_context_window_exceeded": "length"}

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
        # No key here: the client reads ANTHROPIC_API_KEY.
        self.client = anthropic.Anthropic(api_key=self.api_key, base_url=self.base_url,
                                          timeout=self.timeout, max_retries=self.max_retries)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        kwargs = {}
        if request.system and request.cache_system:
            # Prompt caching: later calls with the same system prompt read it
            # from the cache (prompts below the model's minimum are not cached).
            kwargs["system"] = [{"type": "text", "text": request.system,
                                 "cache_control": {"type": "ephemeral"}}]
        elif request.system:
            kwargs["system"] = request.system
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.json_mode == S.SCHEMA:
            kwargs["output_config"] = {"format": {"type": "json_schema",
                                                  "schema": closed_schema(request.json_schema)}}
        response = self.client.messages.create(
            model=self.model_name,
            max_tokens=request.max_tokens,
            messages=[{"role": m.role, "content": m.content} for m in request.messages],
            **kwargs,
        )
        usage = getattr(response, "usage", None)
        return LLMResponse(
            text="".join(block.text for block in response.content
                         if getattr(block, "type", None) == "text"),
            model=getattr(response, "model", None) or self.model_name,
            finish_reason=normalize_finish(response.stop_reason, self.FINISH),
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            raw=response,
        )
