from typing import Optional

from google import genai
from google.genai import types

from ..LLMEnums import LLMProviderEnums as P, StructuredOutput as S
from ..LLMInterface import LLMInterface, LLMRequest, LLMResponse, normalize_finish


class GeminiLLM(LLMInterface):
    """Gemini models through the Gemini API (API key) or Vertex AI
    (``vertex_project`` + ``vertex_location``, Google Cloud credentials).

    Thinking models count their thinking in ``max_output_tokens``."""

    PROVIDER = P.GEMINI
    STRUCTURED_OUTPUT = S.SCHEMA

    FINISH = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter",
              "PROHIBITED_CONTENT": "content_filter", "BLOCKLIST": "content_filter",
              "SPII": "content_filter", "RECITATION": "content_filter"}

    def __init__(self, model_name: str, api_key: Optional[str] = None,
                 base_url: Optional[str] = None, vertex_project: Optional[str] = None,
                 vertex_location: Optional[str] = None, timeout: float = 120.0, **kwargs):
        super().__init__(model_name, **kwargs)
        self.api_key = api_key
        self.base_url = base_url
        self.vertex_project = vertex_project
        self.vertex_location = vertex_location
        self.timeout = timeout
        self.client = None

    def connect(self):
        http_options = types.HttpOptions(base_url=self.base_url,
                                         timeout=int(self.timeout * 1000))
        if self.vertex_project:
            self.client = genai.Client(vertexai=True, project=self.vertex_project,
                                       location=self.vertex_location or "us-central1",
                                       http_options=http_options)
        else:
            self.client = genai.Client(api_key=self.api_key, http_options=http_options)

    def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = None

    def _generate(self, request: LLMRequest) -> LLMResponse:
        config = {"max_output_tokens": request.max_tokens}
        if request.system:
            config["system_instruction"] = request.system
        if request.temperature is not None:
            config["temperature"] = request.temperature
        if request.json_mode is not None:
            config["response_mime_type"] = "application/json"
        if request.json_mode == S.SCHEMA:
            config["response_json_schema"] = request.json_schema
        contents = [types.Content(role="model" if m.role == "assistant" else "user",
                                  parts=[types.Part(text=m.content)])
                    for m in request.messages]
        response = self.client.models.generate_content(
            model=self.model_name, contents=contents,
            config=types.GenerateContentConfig(**config))

        candidates = response.candidates or []
        finish = candidates[0].finish_reason if candidates else None
        if finish is None and getattr(response, "prompt_feedback", None) is not None:
            finish = "SAFETY"  # the prompt itself was blocked
        usage = response.usage_metadata
        return LLMResponse(
            text=response.text or "",
            model=self.model_name,
            finish_reason=normalize_finish(finish, self.FINISH),
            input_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
            raw=response,
        )
