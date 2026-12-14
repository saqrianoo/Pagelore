import time
from typing import Optional

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from stores.llm.LLMInterface import LLMError, LLMInterface
from utils.telemetry import llm_purpose


class LLMNotConfiguredError(Exception):
    def __init__(self):
        super().__init__("No LLM is configured: set LLM_PROVIDER (and LLM_MODEL) and restart "
                         "the app.")


# A tiny JSON request that exercises the structured output path.
_CHECK_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                 "required": ["ok"]}
_CHECK_PROMPT = 'This is a connection test. Reply with {"ok": true}.'


class LLMController(BaseController):
    """Async facade over the shared LLM client created in the app lifespan
    (``None`` when LLM_PROVIDER is empty). The LLM serves Pagelore's own
    internal work; this controller only reports on it and tests it."""

    def __init__(self, llm_client: Optional[LLMInterface]):
        super().__init__()
        self.llm_client = llm_client

    def _client(self) -> LLMInterface:
        if self.llm_client is None:
            raise LLMNotConfiguredError()
        return self.llm_client

    async def get_model_info(self) -> dict:
        return await run_in_threadpool(self._client().info)

    def _check(self) -> dict:
        client = self._client()
        started = time.perf_counter()
        result = {**client.info(), "ok": False}
        try:
            # No max_tokens of its own: thinking models (qwen3, deepseek-r1)
            # spend hundreds of tokens before the reply, so a small cap made
            # the check fail on a healthy model. LLM_MAX_TOKENS applies.
            with llm_purpose("check"):
                response = client.generate_json(_CHECK_PROMPT, _CHECK_SCHEMA, temperature=None)
        except LLMError as e:
            result["error"] = self._mask(str(e), client)
        else:
            result.update(ok=response.data.get("ok") is True, attempts=response.attempts,
                          input_tokens=response.input_tokens,
                          output_tokens=response.output_tokens,
                          finish_reason=response.finish_reason)
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result

    @staticmethod
    def _mask(message: str, client: LLMInterface) -> str:
        """Error messages are returned to the caller: never with the key."""
        for name in ("api_key", "token"):
            secret = getattr(client, name, None)
            if secret and len(secret) >= 4:
                message = message.replace(secret, "***")
        return message[:2000]

    async def check(self) -> dict:
        """Send a one-line JSON request to the model: is it reachable, and
        does structured output work with the configured mode?"""
        return await run_in_threadpool(self._check)
