from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Type, Union
import copy
import json
import logging
import re
import time

from pydantic import BaseModel, ValidationError

from utils import metrics, tracing
from utils.telemetry import llm_purpose_var
from .LLMEnums import LLMProviderEnums, StructuredOutput


# Failures that say nothing about the structured output mode: the server was
# not reached, timed out, refused the key or limited the rate.
_UNRELATED_NAMES = ("Connect", "Timeout", "Transport", "Authentication", "PermissionDenied",
                    "RateLimit")
_UNRELATED_STATUS = {401, 403, 407, 408, 429, 502, 503, 504}


def _unrelated_to_output(error: BaseException) -> bool:
    """True when ``error`` (or one it was raised from) is a connection,
    timeout, auth or rate-limit failure, so a hint about the structured
    output mode would mislead."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, (ConnectionError, TimeoutError)):
            return True
        if any(part in cls.__name__ for cls in type(error).__mro__ for part in _UNRELATED_NAMES):
            return True
        status = getattr(error, "status_code", None) or getattr(error, "status", None) \
            or getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(status, int) and status in _UNRELATED_STATUS:
            return True
        error = error.__cause__ or error.__context__
    return False


class LLMError(RuntimeError):
    """The model failed (unreachable, rejected the request, returned no
    usable reply). Input mistakes raise ValueError instead."""


# Replies cut at max_tokens, blocked, or refused.
FINISH_LENGTH = "length"
FINISH_STOP = "stop"
FINISH_CONTENT_FILTER = "content_filter"
FINISH_REFUSAL = "refusal"

DEFAULT_MAX_TOKENS = 4096
ROLES = ("user", "assistant")

# Reasoning models served by Ollama, vLLM, llama.cpp, ... can put their
# reasoning in the reply between these tags.
_llm_logger = logging.getLogger("pagelore.llm")
_THINKING = re.compile(r"<(think|thinking|reasoning)>.*?</\1>\s*", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


@dataclass
class Message:
    role: str  # "user" or "assistant"
    content: str


@dataclass
class LLMRequest:
    """One call, as each provider receives it."""

    messages: List[Message]
    system: Optional[str] = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: Optional[float] = None
    # Set for a JSON reply: the schema, and how the provider should enforce
    # it (SCHEMA or JSON; None means the prompt alone asks for it).
    json_schema: Optional[dict] = None
    json_mode: Optional[StructuredOutput] = None
    # The system prompt is a long prefix reused across calls (a document):
    # providers with explicit prompt caching (Anthropic) mark it cacheable.
    # Others cache repeated prefixes on their own or not at all.
    cache_system: bool = False


@dataclass
class LLMResponse:
    text: str
    model: str
    # stop | length | content_filter | refusal, or the provider's own value.
    finish_reason: Optional[str] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    # generate_json: the parsed reply (a model instance when a Pydantic
    # model was given) and how many calls it took.
    data: Any = None
    attempts: int = 1
    raw: Any = field(default=None, repr=False)


def strip_thinking(text: str) -> str:
    return _THINKING.sub("", text or "").strip()


def parse_json(text: str) -> Any:
    """The JSON value in a reply: the whole text, a ```json fenced block, or
    the first object / array in it. Raises ValueError when there is none."""
    text = strip_thinking(text)
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char in "{[":
            try:
                return decoder.raw_decode(text, start)[0]
            except ValueError:
                continue
    raise ValueError("the reply holds no JSON value")


def closed_schema(schema: dict) -> dict:
    """A copy of ``schema`` with ``additionalProperties: false`` on every
    object that does not say otherwise, as strict structured-output modes
    require."""
    schema = copy.deepcopy(schema)

    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                node.setdefault("additionalProperties", False)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(schema)
    return schema


def _json_instruction(schema: dict, mode: StructuredOutput) -> str:
    if mode == StructuredOutput.SCHEMA:
        return "Reply with JSON only."
    return ("Reply with a single JSON value only, no other text, matching this JSON "
            f"schema:\n{json.dumps(schema, ensure_ascii=False)}")


Schema = Union[dict, Type[BaseModel]]
Prompt = Union[str, Sequence[Union[Message, dict]]]


class LLMInterface(ABC):
    """Common contract every LLM provider implements.

    Subclasses implement ``_generate`` for one ``LLMRequest``. The base class
    validates input, wraps failures in ``LLMError``, removes reasoning
    sections from replies and, for ``generate_json``, asks for and validates
    JSON. Calls are sync, like the rest of Pagelore.
    """

    PROVIDER: LLMProviderEnums
    # The structured output mode used unless LLM_STRUCTURED_OUTPUT says
    # otherwise, and the modes the provider supports.
    STRUCTURED_OUTPUT = StructuredOutput.SCHEMA
    STRUCTURED_MODES: FrozenSet[StructuredOutput] = frozenset(StructuredOutput)

    def __init__(self, model_name: str, temperature: Optional[float] = None,
                 max_tokens: Optional[int] = None, structured_output: Optional[str] = None,
                 json_retries: int = 1):
        if not model_name:
            raise ValueError(f"{self.PROVIDER.value} needs a model name (LLM_MODEL).")
        if temperature is not None and not 0 <= temperature <= 2:
            raise ValueError("LLM_TEMPERATURE must be between 0 and 2.")
        if max_tokens is not None and max_tokens <= 0:
            raise ValueError("LLM_MAX_TOKENS must be a positive integer.")
        self.model_name = model_name
        self.temperature = temperature
        self.max_tokens = max_tokens or DEFAULT_MAX_TOKENS
        self.structured_output = self._structured_mode(structured_output)
        self.json_retries = max(0, json_retries)
        self.logger = logging.getLogger(self.__class__.__name__)

    def _structured_mode(self, value: Optional[str]) -> StructuredOutput:
        if not value:
            return self.STRUCTURED_OUTPUT
        modes = sorted(m.value for m in self.STRUCTURED_MODES)
        try:
            mode = StructuredOutput(str(value).strip().lower())
        except ValueError:
            raise ValueError(f"Unknown LLM_STRUCTURED_OUTPUT '{value}'. "
                             f"Supported by {self.PROVIDER.value}: {modes}") from None
        if mode not in self.STRUCTURED_MODES:
            raise ValueError(f"{self.PROVIDER.value} does not support "
                             f"LLM_STRUCTURED_OUTPUT={mode.value}; use one of {modes}.")
        return mode

    @property
    def provider_name(self) -> str:
        return self.PROVIDER.value

    # ------------------------- lifecycle -------------------------

    def connect(self):
        """Create the client. Called once at startup."""

    def disconnect(self):
        """Release the client."""

    # ------------------------- provider hook -------------------------

    @abstractmethod
    def _generate(self, request: LLMRequest) -> LLMResponse:
        """Call the model once and return its reply."""

    # ------------------------- public API -------------------------

    def _request(self, prompt: Prompt, system: Optional[str], max_tokens: Optional[int],
                 temperature: Optional[float], cache_system: bool = False) -> LLMRequest:
        if isinstance(prompt, str):
            messages = [Message("user", prompt)]
        elif isinstance(prompt, (list, tuple)):
            messages = []
            for item in prompt:
                if isinstance(item, dict):
                    item = Message(item.get("role"), item.get("content"))
                if not isinstance(item, Message):
                    raise ValueError("Messages must be Message objects or {role, content} dicts.")
                if item.role == "system":  # folded into the system prompt
                    system = f"{system}\n\n{item.content}" if system else item.content
                    continue
                messages.append(item)
        else:
            raise ValueError("The prompt must be a string or a list of messages.")
        if not messages:
            raise ValueError("The prompt needs at least one user message.")
        for message in messages:
            if message.role not in ROLES:
                raise ValueError(f"Unknown message role '{message.role}'; use user or assistant.")
            if not isinstance(message.content, str) or not message.content.strip():
                raise ValueError("Every message must contain text.")
        if messages[-1].role != "user":
            raise ValueError("The last message must be from the user.")
        if max_tokens is not None and max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer.")
        if temperature is not None and not 0 <= temperature <= 2:
            raise ValueError("temperature must be between 0 and 2.")
        return LLMRequest(
            messages=messages,
            system=system.strip() if system and system.strip() else None,
            max_tokens=max_tokens or self.max_tokens,
            temperature=self.temperature if temperature is None else temperature,
            cache_system=bool(cache_system and system and system.strip()),
        )

    def _call(self, request: LLMRequest) -> LLMResponse:
        labels = {"provider": self.provider_name, "model": self.model_name,
                  "purpose": llm_purpose_var.get()}
        started = time.perf_counter()
        with tracing.span("llm", {"pagelore.provider": self.provider_name,
                                  "pagelore.model": self.model_name,
                                  "pagelore.purpose": labels["purpose"],
                                  "pagelore.json": request.json_mode is not None}) as current:
            try:
                response = self._call_provider(request)
            except Exception as error:
                self._observe(labels, started, None, error, current)
                raise
            self._observe(labels, started, response, None, current)
            return response

    def _call_provider(self, request: LLMRequest) -> LLMResponse:
        # Input was validated, so anything raised here (including a
        # ValueError from a client library) is a provider failure.
        try:
            response = self._generate(request)
        except LLMError:
            raise
        except Exception as e:
            hint = ""
            if request.json_mode is not None and not _unrelated_to_output(e):
                hint = (f" (if the model or server does not support structured output "
                        f"'{request.json_mode.value}', set LLM_STRUCTURED_OUTPUT=json or prompt)")
            raise LLMError(f"{self.provider_name} model '{self.model_name}' failed: {e}{hint}") from e
        if not isinstance(response, LLMResponse) or not isinstance(response.text, str):
            raise LLMError(f"{self.provider_name} returned no reply.")
        response.text = strip_thinking(response.text)
        return response

    @staticmethod
    def _observe(labels: dict, started: float, response: Optional["LLMResponse"],
                 error: Optional[BaseException], current) -> None:
        elapsed = time.perf_counter() - started
        metrics.LLM_REQUESTS.labels(**labels, outcome=metrics.outcome_of(error)).inc()
        metrics.LLM_DURATION.labels(**labels).observe(elapsed)
        tokens = {}
        if response is not None:
            for direction, value in (("input", response.input_tokens),
                                     ("output", response.output_tokens)):
                if value:
                    metrics.LLM_TOKENS.labels(**labels, direction=direction).inc(value)
                    tokens[f"{direction}_tokens"] = value
            tracing.set_attributes(current, {
                "gen_ai.usage.input_tokens": response.input_tokens,
                "gen_ai.usage.output_tokens": response.output_tokens,
                "gen_ai.response.finish_reasons": response.finish_reason})
        else:
            tracing.mark_error(current, error)
        _llm_logger.debug("LLM %s '%s' (%s) answered in %.0fms%s", labels["provider"],
                          labels["model"], labels["purpose"], elapsed * 1000,
                          f": {type(error).__name__}" if error else "",
                          extra={"provider": labels["provider"], "purpose": labels["purpose"],
                                 "duration_ms": round(elapsed * 1000, 1), **tokens})

    def generate(self, prompt: Prompt, *, system: Optional[str] = None,
                 max_tokens: Optional[int] = None, temperature: Optional[float] = None,
                 cache_system: bool = False) -> LLMResponse:
        """The model's text reply to ``prompt`` (a user message, or a list of
        user / assistant messages ending with a user message).
        ``cache_system`` marks a long system prompt reused across calls as
        cacheable where the provider needs that said."""
        response = self._call(self._request(prompt, system, max_tokens, temperature,
                                            cache_system))
        if not response.text:
            raise LLMError(self._empty_reason(response))
        return response

    def generate_json(self, prompt: Prompt, schema: Schema, *, system: Optional[str] = None,
                      max_tokens: Optional[int] = None, temperature: Optional[float] = None,
                      cache_system: bool = False) -> LLMResponse:
        """A JSON reply matching ``schema`` (a JSON schema dict or a Pydantic
        model class), parsed into ``response.data``: a model instance for a
        Pydantic model. An invalid reply is sent back once (``json_retries``)
        with the error, then raises LLMError."""
        model = schema if isinstance(schema, type) and issubclass(schema, BaseModel) else None
        json_schema = model.model_json_schema() if model else schema
        if not isinstance(json_schema, dict) or not json_schema:
            raise ValueError("schema must be a JSON schema dict or a Pydantic model class.")

        mode = self.structured_output
        instruction = _json_instruction(json_schema, mode)
        request = self._request(prompt, system, max_tokens, temperature, cache_system)
        request = replace(
            request,
            system=f"{request.system}\n\n{instruction}" if request.system else instruction,
            json_schema=json_schema,
            json_mode=None if mode == StructuredOutput.PROMPT else mode,
        )

        input_tokens = output_tokens = 0
        for attempt in range(1, self.json_retries + 2):
            response = self._call(request)
            input_tokens += response.input_tokens or 0
            output_tokens += response.output_tokens or 0
            try:
                if not response.text:
                    raise ValueError(self._empty_reason(response))
                data = parse_json(response.text)
                if model is not None:
                    data = model.model_validate(data)
                elif json_schema.get("type") == "object" and not isinstance(data, dict):
                    raise ValueError("the reply is not a JSON object")
                elif json_schema.get("type") == "array" and not isinstance(data, list):
                    raise ValueError("the reply is not a JSON array")
            except (ValueError, ValidationError) as e:
                error = str(e).strip()[:1000]
                if response.finish_reason == FINISH_LENGTH:
                    error = f"{error} (the reply was cut at max_tokens={request.max_tokens})"
                if attempt > self.json_retries:
                    raise LLMError(f"{self.provider_name} model '{self.model_name}' did not "
                                   f"return valid JSON after {attempt} attempt(s): {error}")
                self.logger.info(f"Invalid JSON from the LLM (attempt {attempt}): {error}")
                retry = [Message("assistant", response.text or "(empty)"),
                         Message("user", f"That reply is not valid: {error}\nReply again "
                                         "with only the corrected JSON.")]
                request = replace(request, messages=request.messages + retry)
                continue
            response.data = data
            response.attempts = attempt
            response.input_tokens = input_tokens or response.input_tokens
            response.output_tokens = output_tokens or response.output_tokens
            return response
        raise AssertionError("unreachable")

    def _empty_reason(self, response: LLMResponse) -> str:
        reason = {FINISH_LENGTH: "the reply was cut at max_tokens before any text (reasoning "
                                 "models spend tokens thinking; raise LLM_MAX_TOKENS)",
                  FINISH_CONTENT_FILTER: "the reply was blocked by the provider's content filter",
                  FINISH_REFUSAL: "the model refused"}.get(response.finish_reason)
        return f"{self.provider_name} returned an empty reply" + (f": {reason}" if reason else "")

    def info(self) -> Dict[str, Any]:
        return {"provider": self.provider_name, "model": self.model_name,
                "max_tokens": self.max_tokens, "temperature": self.temperature,
                "structured_output": self.structured_output.value}


def normalize_finish(value: Any, mapping: Optional[Dict[str, str]] = None) -> Optional[str]:
    """A provider's stop reason as stop / length / content_filter / refusal
    when it means one of those, else its own value in lowercase."""
    if value is None:
        return None
    name = getattr(value, "name", None) or getattr(value, "value", None) or value
    text = str(name).strip()
    if mapping and text in mapping:
        return mapping[text]
    return text.lower() or None
