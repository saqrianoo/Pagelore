from typing import Optional

import ollama

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse, normalize_finish
from ..chat_format import chat_messages


class OllamaLLM(LLMInterface):
    """A chat model served by Ollama (local, remote, or Ollama Cloud with an
    API key). Pull the model first: ``ollama pull llama3.2``. JSON schema
    replies use Ollama's ``format``."""

    PROVIDER = P.OLLAMA
    STRUCTURED_OUTPUT = S.SCHEMA

    def __init__(self, model_name: str, host: Optional[str] = None,
                 api_key: Optional[str] = None, timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.host = host
        self.api_key = api_key
        self.timeout = timeout
        self.client = None

    def connect(self):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else None
        self.client = ollama.Client(host=self.host, headers=headers, timeout=self.timeout)

    def disconnect(self):
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        options = {"num_predict": request.max_tokens}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        kwargs = {}
        if request.json_mode == S.SCHEMA:
            kwargs["format"] = request.json_schema
        elif request.json_mode == S.JSON:
            kwargs["format"] = "json"
        response = self.client.chat(model=self.model_name, messages=chat_messages(request),
                                    options=options, **kwargs)
        return LLMResponse(
            text=response.message.content or "",
            model=getattr(response, "model", None) or self.model_name,
            finish_reason=normalize_finish(response.done_reason),
            input_tokens=response.prompt_eval_count,
            output_tokens=response.eval_count,
            raw=response,
        )
