"""Optional OpenTelemetry tracing (TRACING_ENABLED=true, ``uv sync --extra
tracing``): a span for each HTTP request, background job, search and
ingestion stage, provider call (embedding, reranker, LLM, vector DB) and SQL
statement, sent over OTLP (gRPC) to Tempo, Jaeger, an OpenTelemetry
Collector, ...

Off (the default), or without the extra, every function here does nothing,
cheaply. The tracer provider is Pagelore's own (not the global one), so
starting and stopping the app again, as the tests do, is safe. A request
carrying a W3C ``traceparent`` header continues the caller's trace.
"""
import logging
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Tuple

logger = logging.getLogger("pagelore.tracing")

_tracer = None
_provider = None


class TracingNotInstalledError(ImportError):
    pass


def enabled() -> bool:
    return _tracer is not None


def setup_tracing(settings, exporter=None) -> Callable[[], None]:
    """Start tracing when TRACING_ENABLED (``exporter``: tests pass an
    in-memory one); the function that flushes and stops it."""
    global _tracer, _provider
    if not getattr(settings, "TRACING_ENABLED", False):
        return lambda: None
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError as error:
        raise TracingNotInstalledError(
            f"TRACING_ENABLED=true needs the tracing extra ({error}): uv sync --extra tracing, "
            "or PAGELORE_EXTRAS=...,tracing for the Docker image.") from None

    resource = Resource.create({
        "service.name": settings.TRACING_SERVICE_NAME or "pagelore",
        "service.version": str(getattr(settings, "APP_VERSION", "") or ""),
    })
    ratio = min(1.0, max(0.0, float(settings.TRACING_SAMPLE_RATIO)))
    provider = TracerProvider(resource=resource, sampler=ParentBased(TraceIdRatioBased(ratio)))
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        endpoint = settings.TRACING_OTLP_ENDPOINT or None  # else OTEL_EXPORTER_OTLP_ENDPOINT
        insecure = endpoint.startswith("http://") if endpoint else None
        provider.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint, insecure=insecure)))
        where = endpoint or "OTEL_EXPORTER_OTLP_ENDPOINT (default localhost:4317)"
    else:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        where = type(exporter).__name__
    _provider = provider
    _tracer = provider.get_tracer("pagelore", str(getattr(settings, "APP_VERSION", "") or ""))
    logger.info("Tracing on: spans go to %s (sampled: %g)", where, ratio)

    def shutdown() -> None:
        global _tracer, _provider
        if _provider is provider:
            _tracer = None
            _provider = None
        try:
            provider.shutdown()
        except Exception as error:  # the collector is gone, ...
            logger.warning("Tracing: could not flush the last spans: %s", error)
    return shutdown


def _clean(attributes: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Span attributes may only be str, bool, int, float (or lists of them)."""
    out = {}
    for key, value in (attributes or {}).items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            out[key] = value
        elif isinstance(value, (list, tuple)) and all(
                isinstance(v, (str, bool, int, float)) for v in value):
            out[key] = list(value)
        else:
            out[key] = str(value)
    return out


@contextmanager
def span(name: str, attributes: Optional[Mapping[str, Any]] = None,
         kind: str = "internal") -> Iterator[Any]:
    """A child of the current span (or a new trace). Yields the span, or None
    when tracing is off. An exception is recorded on it and re-raised."""
    tracer = _tracer
    if tracer is None:
        yield None
        return
    from opentelemetry.trace import SpanKind
    with tracer.start_as_current_span(name, kind=getattr(SpanKind, kind.upper()),
                                      attributes=_clean(attributes)) as current:
        yield current


@contextmanager
def server_span(name: str, headers: Mapping[str, str],
                attributes: Optional[Mapping[str, Any]] = None) -> Iterator[Any]:
    """The span of an incoming request, continuing the caller's trace when
    ``headers`` carry a ``traceparent``."""
    tracer = _tracer
    if tracer is None:
        yield None
        return
    from opentelemetry import propagate
    from opentelemetry.trace import SpanKind
    context = propagate.extract(dict(headers))
    with tracer.start_as_current_span(name, context=context, kind=SpanKind.SERVER,
                                      attributes=_clean(attributes)) as current:
        yield current


def start_span(name: str, attributes: Optional[Mapping[str, Any]] = None,
               kind: str = "client"):
    """A child of the current span, not made current: end it yourself (SQL
    statements, whose start and end are separate events). None when off."""
    tracer = _tracer
    if tracer is None:
        return None
    from opentelemetry.trace import SpanKind
    return tracer.start_span(name, kind=getattr(SpanKind, kind.upper()),
                             attributes=_clean(attributes))


def set_attributes(current, attributes: Mapping[str, Any]) -> None:
    if current is not None:
        current.set_attributes(_clean(attributes))


def mark_error(current, error: BaseException) -> None:
    if current is None:
        return
    from opentelemetry.trace import Status, StatusCode
    current.record_exception(error)
    current.set_status(Status(StatusCode.ERROR, f"{type(error).__name__}: {error}"[:200]))


def exemplar() -> Optional[Dict[str, str]]:
    """``{"trace_id": ...}`` of the current sampled span, for a histogram
    observation (Grafana links the point to its trace); None otherwise."""
    if _tracer is None:
        return None
    from opentelemetry import trace
    context = trace.get_current_span().get_span_context()
    if not context.is_valid or not context.trace_flags.sampled:
        return None
    return {"trace_id": format(context.trace_id, "032x")}


def current_ids() -> Tuple[Optional[str], Optional[str]]:
    """The current trace and span ids (hex), for the logs; (None, None)
    when tracing is off or nothing is being traced."""
    if _tracer is None:
        return None, None
    from opentelemetry import trace
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None, None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")
