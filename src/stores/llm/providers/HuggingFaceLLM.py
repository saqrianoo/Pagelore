from typing import Optional

from huggingface_hub import InferenceClient

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse
from ..chat_format import chat_completion_response, chat_messages, response_format


class HuggingFaceLLM(LLMInterface):
    """Chat models through Hugging Face: HF Inference Providers with the
    model id (``inference_provider`` picks one, default auto), or a Text
    Generation Inference (TGI) server / Inference Endpoint when ``base_url``
    is set. Support for JSON replies differs between providers, so the
    prompt asks for them unless LLM_STRUCTURED_OUTPUT says otherwise."""

    PROVIDER = P.HUGGINGFACE
    STRUCTURED_OUTPUT = S.PROMPT

    def __init__(self, model_name: str, token: Optional[str] = None,
                 base_url: Optional[str] = None, inference_provider: Optional[str] = None,
                 timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.token = token
        self.base_url = base_url
        self.inference_provider = inference_provider
        self.timeout = timeout
        self.client = None

    def connect(self):
        if self.base_url:
            self.client = InferenceClient(base_url=self.base_url, token=self.token,
                                          timeout=self.timeout)
        else:
            self.client = InferenceClient(model=self.model_name, token=self.token,
                                          provider=self.inference_provider,
                                          timeout=self.timeout)

    def disconnect(self):
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        kwargs = {"max_tokens": request.max_tokens}
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        format_ = response_format(request)
        if format_ is not None:
            kwargs["response_format"] = format_
        if not self.base_url:
            kwargs["model"] = self.model_name
        response = self.client.chat_completion(messages=chat_messages(request), **kwargs)
        return chat_completion_response(response, self.model_name, self.provider_name)
