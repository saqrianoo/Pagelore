"""Helpers that time a piece of work for the metrics, the trace and the
response at once, and keep the request / job / trace context in threads."""
import contextvars
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

from . import metrics, tracing

# What the LLM is being called for (a metrics label): query_transform,
# chunk_context, graph, evaluation, api; "other" when nobody said.
llm_purpose_var: contextvars.ContextVar[str] = contextvars.ContextVar("llm_purpose",
                                                                      default="other")


@contextmanager
def llm_purpose(purpose: str) -> Iterator[None]:
    token = llm_purpose_var.set(purpose)
    try:
        yield
    finally:
        llm_purpose_var.reset(token)


@contextmanager
def stage(histogram, name: str, timings: Optional[Dict[str, float]] = None,
          span_prefix: str = "", attributes: Optional[Dict[str, Any]] = None,
          **labels) -> Iterator[Any]:
    """Time a stage: observed in ``histogram`` (label ``stage=name`` plus
    ``labels``), a span ``<span_prefix><name>``, and added (in ms) to
    ``timings[name]`` (a stage run several times adds up). Yields the span
    (None when tracing is off)."""
    started = time.perf_counter()
    with tracing.span(f"{span_prefix}{name}", attributes) as current:
        try:
            yield current
        finally:
            elapsed = time.perf_counter() - started
            histogram.labels(stage=name, **labels).observe(elapsed,
                                                           exemplar=tracing.exemplar())
            if timings is not None:
                timings[name] = round(timings.get(name, 0.0) + elapsed * 1000, 1)


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """A thread pool whose tasks run in a copy of the submitting thread's
    context: the request id, job id, trace and LLM purpose follow them."""

    def submit(self, fn, /, *args, **kwargs):
        context = contextvars.copy_context()
        return super().submit(context.run, fn, *args, **kwargs)


# ------------------------- SQL statements -------------------------

def instrument_engine(engine) -> None:
    """Time every SQL statement on ``engine`` (pagelore_db_query_duration_seconds)
    and, with tracing, give it a span."""
    from sqlalchemy import event

    if getattr(engine, "_pagelore_instrumented", False):
        return
    engine._pagelore_instrumented = True

    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, executemany):
        operation = metrics.sql_operation(statement)
        conn.info.setdefault("_pagelore_started", []).append(
            (time.perf_counter(), operation,
             tracing.start_span(f"db {operation}", {
                 "db.system": "postgresql", "db.operation": operation,
                 "db.statement": statement[:1000]})))

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cursor, statement, parameters, context, executemany):
        stack = conn.info.get("_pagelore_started")
        if not stack:
            return
        started, operation, current = stack.pop()
        metrics.DB_QUERY_DURATION.labels(operation=operation).observe(
            time.perf_counter() - started)
        if current is not None:
            current.end()

    @event.listens_for(engine, "handle_error")
    def failed(exception_context):
        error = exception_context.original_exception
        metrics.DB_ERRORS.labels(error=type(error).__name__).inc()
        conn = exception_context.connection
        stack = conn.info.get("_pagelore_started") if conn is not None else None
        if stack:
            _, _, current = stack.pop()
            if current is not None:
                tracing.mark_error(current, error)
                current.end()
