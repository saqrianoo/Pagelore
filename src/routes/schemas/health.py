from typing import Dict, Literal, Optional

from pydantic import BaseModel, Field


class HealthCheck(BaseModel):
    ok: bool
    latency_ms: float = Field(description="How long the check took.")
    error: Optional[str] = Field(default=None, description="Why it failed: the error's "
                                                           "type, or a timeout.")


class HealthResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    app_name: str
    app_version: str
    checks: Dict[str, HealthCheck] = Field(
        description="`database` (Postgres) and `vector_db` (the configured vector DB).")
