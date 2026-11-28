"""Request and response shapes shared by the providers that use OpenAI's
chat completions format (OpenAI and compatible servers, Mistral, Hugging
Face, Cohere's messages)."""
from typing import Any, Optional

from .LLMEnums import StructuredOutput as S
from .LLMInterface import LLMError, LLMRequest, LLMResponse, normalize_finish


def message_text(content: Any) -> str:
    """A message's text: a string, or a list of text parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        text = part.get("text") if isinstance(part, dict) else getattr(part, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


def chat_messages(request: LLMRequest) -> list:
    system = [{"role": "system", "content": request.system}] if request.system else []
    return system + [{"role": m.role, "content": m.content} for m in request.messages]


def response_format(request: LLMRequest) -> Optional[dict]:
    """OpenAI's ``response_format`` for a JSON reply (also used by Mistral,
    Hugging Face and most compatible servers)."""
    if request.json_mode == S.SCHEMA:
        return {"type": "json_schema",
                "json_schema": {"name": "response", "schema": request.json_schema}}
    if request.json_mode == S.JSON:
        return {"type": "json_object"}
    return None


def chat_completion_response(response: Any, model: str, provider: str) -> LLMResponse:
    """An ``LLMResponse`` from an OpenAI-shaped chat completion."""
    choices = getattr(response, "choices", None)
    if not choices:
        raise LLMError(f"{provider} returned no choices: {str(response)[:300]}")
    choice = choices[0]
    usage = getattr(response, "usage", None)
    return LLMResponse(
        text=message_text(getattr(choice.message, "content", None)),
        model=getattr(response, "model", None) or model,
        finish_reason=normalize_finish(getattr(choice, "finish_reason", None),
                                       {"model_length": "length"}),
        input_tokens=getattr(usage, "prompt_tokens", None),
        output_tokens=getattr(usage, "completion_tokens", None),
        raw=response,
    )
