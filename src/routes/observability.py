"""``GET /metrics`` for Prometheus, and the middleware that measures, logs
and traces every HTTP request."""
import hmac
import logging
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest
from prometheus_client.openmetrics import exposition as openmetrics

from utils import metrics, tracing
from utils.config import get_settings
from utils.logs import new_request_id, request_id_var

access_logger = logging.getLogger("pagelore.access")
logger = logging.getLogger("pagelore.http")

METRICS_PATH = "/metrics"
# Polled all the time: logged at DEBUG, not INFO.
QUIET_PATHS = frozenset({METRICS_PATH, "/api/v1/", "/api/v1/health"})

metrics_router = APIRouter()


@metrics_router.get(METRICS_PATH, include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """The metrics in Prometheus' text format. 404 when METRICS_ENABLED is
    false; with METRICS_TOKEN set, it needs ``Authorization: Bearer <token>``.
    Synchronous: reading the job queue from Postgres blocks."""
    settings = get_settings()
    if not settings.METRICS_ENABLED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if settings.METRICS_TOKEN:
        sent = request.headers.get("authorization", "")
        scheme, _, token = sent.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
                token.strip().encode(), settings.METRICS_TOKEN.encode()):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="The metrics need `Authorization: Bearer <METRICS_TOKEN>`.",
                                headers={"WWW-Authenticate": "Bearer"})
    # OpenMetrics when the scraper asks for it (Prometheus does): it carries
    # the exemplars (trace ids) of the latency histograms.
    if "application/openmetrics-text" in request.headers.get("accept", ""):
        return Response(openmetrics.generate_latest(REGISTRY),
                        media_type=openmetrics.CONTENT_TYPE_LATEST)
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


def route_of(scope: dict) -> str:
    """The route template (``/api/v1/projects/{project_id}/retrieve``), so
    ids don't make a series each; ``unmatched`` for paths no route has."""
    route = scope.get("route")
    path = getattr(route, "path_format", None) or getattr(route, "path", None)
    if path:
        return path
    if scope.get("endpoint") is not None:  # a plain Starlette route (/mcp, /docs)
        return scope.get("path", "unmatched")
    return "unmatched"


def _principal(scope: dict) -> dict:
    principal = (scope.get("state") or {}).get("principal")
    if principal is None:
        return {}
    out = {"auth": principal.kind}
    if principal.key_id is not None:
        out["api_key_id"] = principal.key_id
    if principal.user_id is not None:
        out["user_id"] = principal.user_id
    return out


class ObservabilityMiddleware:
    """For every HTTP request: a request id (kept from ``X-Request-ID``
    when valid, returned in the response's), a server span, the
    pagelore_http_* metrics and one access log line (WARNING when it took
    over LOG_SLOW_REQUEST_SECONDS or failed with a 5xx)."""

    def __init__(self, app, settings=None):
        self.app = app
        # Read once: building the settings costs milliseconds.
        self.settings = settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.settings is None:
            self.settings = get_settings()
        settings = self.settings
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        headers = {key.decode("latin-1").lower(): value.decode("latin-1")
                   for key, value in scope.get("headers") or []}
        request_id = new_request_id(headers.get("x-request-id"))
        token = request_id_var.set(request_id)
        response = {"status": 500, "bytes": 0}

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
                message = {**message, "headers": [
                    *[(k, v) for k, v in message.get("headers", [])
                      if k.lower() != b"x-request-id"],
                    (b"x-request-id", request_id.encode("latin-1"))]}
            elif message["type"] == "http.response.body":
                response["bytes"] += len(message.get("body", b""))
            await send(message)

        metrics.HTTP_IN_PROGRESS.labels(method=method).inc()
        started = time.perf_counter()
        error: Optional[BaseException] = None
        with tracing.server_span(f"{method} {path}", headers, {
                "http.request.method": method, "url.path": path,
                "user_agent.original": headers.get("user-agent"),
                "pagelore.request_id": request_id}) as current:
            try:
                await self.app(scope, receive, send_with_id)
            except BaseException as raised:
                error = raised
                raise
            finally:
                elapsed = time.perf_counter() - started
                route = route_of(scope)
                code = response["status"]
                metrics.HTTP_IN_PROGRESS.labels(method=method).dec()
                metrics.HTTP_REQUESTS.labels(method=method, route=route, status=str(code)).inc()
                metrics.HTTP_DURATION.labels(method=method, route=route).observe(
                    elapsed, exemplar=tracing.exemplar())
                if error is not None and not isinstance(error, Exception):
                    pass  # cancelled (client gone, shutdown): not an app error
                elif error is not None:
                    metrics.HTTP_EXCEPTIONS.labels(route=route,
                                                   exception=type(error).__name__).inc()
                if current is not None:
                    current.update_name(f"{method} {route}")
                    tracing.set_attributes(current, {"http.route": route,
                                                     "http.response.status_code": code})
                    if error is not None and isinstance(error, Exception):
                        tracing.mark_error(current, error)
                    elif code >= 500:
                        from opentelemetry.trace import Status, StatusCode
                        current.set_status(Status(StatusCode.ERROR))
                self._log(settings, method, path, route, code, elapsed, response["bytes"],
                          scope, headers, error)
                request_id_var.reset(token)

    @staticmethod
    def _log(settings, method, path, route, code, elapsed, size, scope, headers, error):
        if not settings.LOG_ACCESS and error is None and code < 500:
            return
        client = scope.get("client")
        fields = {
            "http_method": method, "http_path": path, "http_route": route,
            "http_status": code, "duration_ms": round(elapsed * 1000, 1),
            "response_bytes": size,
            "client_ip": headers.get("x-forwarded-for", "").split(",")[0].strip()
                         or (client[0] if client else None),
            "user_agent": headers.get("user-agent"),
            **_principal(scope),
        }
        message = f"{method} {path} {code} {elapsed * 1000:.0f}ms"
        if error is not None and isinstance(error, Exception):
            logger.error(f"{message}: unhandled {type(error).__name__}: {error}",
                         exc_info=error, extra=fields)
        elif code >= 500 or elapsed >= settings.LOG_SLOW_REQUEST_SECONDS:
            access_logger.warning(message + (" (slow)" if code < 500 else ""), extra=fields)
        elif path in QUIET_PATHS:
            access_logger.debug(message, extra=fields)
        else:
            access_logger.info(message, extra=fields)
