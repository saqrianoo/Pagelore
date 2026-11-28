from typing import Optional

from pydantic import BaseModel, Field


class LLMModelResponse(BaseModel):
    provider: str
    model: str
    max_tokens: int = Field(description="Most tokens per reply (LLM_MAX_TOKENS).")
    temperature: Optional[float] = Field(None, description="Empty: the model's default.")
    structured_output: str = Field(description="How JSON replies are enforced: schema, json "
                                               "or prompt.")


class LLMCheckResponse(LLMModelResponse):
    ok: bool = Field(description="The model replied with the expected JSON.")
    latency_ms: float
    attempts: Optional[int] = Field(None, description="Calls it took to get valid JSON.")
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    finish_reason: Optional[str] = None
    error: Optional[str] = Field(None, description="Why the check failed.")
