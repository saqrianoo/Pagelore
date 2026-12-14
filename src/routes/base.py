import logging

from fastapi import APIRouter, Depends, Response

from controllers import HealthController
from utils import metrics
from utils.config import get_settings, Settings
from .dependencies import get_health_controller
from .schemas.health import HealthResponse

base_router = APIRouter(
    prefix="/api/v1",
    tags=["api_v1"]
)


@base_router.get("/")
async def welcome(app_settings: Settings = Depends(get_settings)):
    """The app's name and version. Public, and touches nothing else: use it
    as a liveness check."""

    app_name = app_settings.APP_NAME
    app_version = app_settings.APP_VERSION

    return {
        "app_name": app_name,
        "app_version": app_version
    }


@base_router.get(
    "/health", response_model=HealthResponse, response_model_exclude_none=True,
    responses={503: {"model": HealthResponse,
                     "description": "Postgres or the vector DB can't be reached."}})
async def health(response: Response, app_settings: Settings = Depends(get_settings),
                 controller: HealthController = Depends(get_health_controller)):
    """Readiness: checks that Postgres and the vector DB answer (each within
    5 seconds). 200 when both do, 503 otherwise. Public (no API key)."""
    checks = await controller.check()
    ready = all(check["ok"] for check in checks.values())
    for component, check in checks.items():
        metrics.HEALTH_CHECK.labels(component=component).set(1 if check["ok"] else 0)
    if not ready:
        response.status_code = 503
        logging.getLogger("pagelore.health").warning(
            "Health check failed: " + ", ".join(c for c, check in checks.items()
                                                if not check["ok"]),
            extra={"checks": {c: bool(check["ok"]) for c, check in checks.items()}})
    return {"status": "ok" if ready else "unavailable",
            "app_name": app_settings.APP_NAME, "app_version": app_settings.APP_VERSION,
            "checks": checks}
