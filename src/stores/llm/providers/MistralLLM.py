from typing import Optional

from mistralai.client import Mistral

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse
from ..chat_format import chat_completion_response, chat_messages, response_format


class MistralLLM(LLMInterface):
    """Mistral AI chat models (mistral-small-latest, mistral-large-latest,
    ...). ``base_url`` points it at a self-deployed Mistral endpoint."""

    PROVIDER = P.MISTRAL
    STRUCTURED_OUTPUT = S.SCHEMA

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                 base_url: Optional[str] = None, timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.client = None

    def connect(self):
        self.client = Mistral(api_key=self.api_key, server_url=self.base_url,
                              timeout_ms=int(self.timeout * 1000))

    def disconnect(self):
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        kwargs = {"max_tokens": request.max_tokens}
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        format_ = response_format(request)
        if format_ is not None:
            kwargs["response_format"] = format_
        response = self.client.chat.complete(model=self.model_name,
                                             messages=chat_messages(request), **kwargs)
        return chat_completion_response(response, self.model_name, self.provider_name)
