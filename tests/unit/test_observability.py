"""Metrics, logs and traces: the helpers, the HTTP middleware and /metrics
(no database, no network)."""
import asyncio
import contextvars
import io
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from routes.observability import ObservabilityMiddleware, metrics_router, route_of
from utils import metrics, tracing
from utils.logs import (ContextFilter, JsonFormatter, TextFormatter, configure_logging,
                        new_request_id, request_id_var)
from utils.telemetry import ContextThreadPoolExecutor, llm_purpose, llm_purpose_var, stage


def sample(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ------------------------- tracing -------------------------

@pytest.fixture
def spans():
    """Tracing on, into memory; the finished spans."""
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    shutdown = tracing.setup_tracing(SimpleNamespace(
        TRACING_ENABLED=True, TRACING_SERVICE_NAME="pagelore-tests", APP_VERSION="0.0.0",
        TRACING_SAMPLE_RATIO=1.0, TRACING_OTLP_ENDPOINT=None), exporter=exporter)
    try:
        yield exporter.get_finished_spans
    finally:
        shutdown()
    assert not tracing.enabled()


def test_tracing_is_off_by_default():
    assert tracing.setup_tracing(SimpleNamespace(TRACING_ENABLED=False))() is None
    with tracing.span("nothing", {"a": 1}) as current:
        assert current is None
    assert tracing.current_ids() == (None, None)
    assert tracing.start_span("x") is None


def test_spans_nest_and_record_errors(spans):
    with tracing.span("outer", {"n": 1, "skip": None, "obj": {"a": 1}, "list": [1, 2]}):
        trace_id, span_id = tracing.current_ids()
        assert len(trace_id) == 32 and len(span_id) == 16
        with pytest.raises(ValueError):
            with tracing.span("inner") as inner:
                tracing.mark_error(inner, ValueError("bad"))
                raise ValueError("bad")
    inner, outer = spans()
    assert inner.parent.span_id == outer.context.span_id
    assert inner.status.status_code.name == "ERROR"
    assert dict(outer.attributes) == {"n": 1, "obj": "{'a': 1}", "list": (1, 2)}
    assert outer.resource.attributes["service.name"] == "pagelore-tests"


def test_server_span_continues_the_callers_trace(spans):
    caller_trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    headers = {"traceparent": f"00-{caller_trace}-00f067aa0ba902b7-01"}
    with tracing.server_span("GET /x", headers):
        pass
    (server,) = spans()
    assert format(server.context.trace_id, "032x") == caller_trace
    assert server.kind.name == "SERVER"


def test_threads_keep_the_trace_and_context(spans):
    seen = {}
    with tracing.span("parent"), llm_purpose("graph"):
        token = request_id_var.set("req-1")
        try:
            with ContextThreadPoolExecutor(2) as pool:
                def work():
                    seen.update(purpose=llm_purpose_var.get(), request=request_id_var.get())
                    with tracing.span("child"):
                        pass
                pool.submit(work).result()
        finally:
            request_id_var.reset(token)
    child, parent = spans()
    assert child.parent.span_id == parent.context.span_id
    assert seen == {"purpose": "graph", "request": "req-1"}
    assert llm_purpose_var.get() == "other"


# ------------------------- stages -------------------------

def test_stage_times_into_histogram_and_timings():
    timings = {}
    before = sample("pagelore_retrieval_stage_duration_seconds_count", stage="embed")
    for _ in range(2):
        with stage(metrics.RETRIEVAL_STAGE, "embed", timings):
            pass
    with pytest.raises(RuntimeError):
        with stage(metrics.RETRIEVAL_STAGE, "rerank", timings):
            raise RuntimeError("down")
    assert sample("pagelore_retrieval_stage_duration_seconds_count", stage="embed") == before + 2
    assert set(timings) == {"embed", "rerank"} and all(v >= 0 for v in timings.values())


# ------------------------- logs -------------------------

def record(message="hello", **extra):
    entry = logging.LogRecord("pagelore.test", logging.INFO, __file__, 1, message, None, None)
    for key, value in extra.items():
        setattr(entry, key, value)
    ContextFilter().filter(entry)
    return entry


def test_json_logs_carry_the_context_and_extras():
    token = request_id_var.set("abc123")
    try:
        entry = record(duration_ms=12.5, timings_ms={"embed": 3.0})
    finally:
        request_id_var.reset(token)
    line = json.loads(JsonFormatter().format(entry))
    assert line["message"] == "hello" and line["level"] == "info"
    assert line["logger"] == "pagelore.test" and line["request_id"] == "abc123"
    assert line["duration_ms"] == 12.5 and line["timings_ms"] == {"embed": 3.0}
    assert line["time"].endswith("Z") and "job_id" not in line


def test_json_logs_have_the_exception():
    try:
        raise KeyError("missing")
    except KeyError:
        import sys
        entry = record("failed")
        entry.exc_info = sys.exc_info()
    line = json.loads(JsonFormatter().format(entry))
    assert line["error_type"] == "KeyError" and "Traceback" in line["exception"]


def test_text_logs_append_the_context():
    entry = record(job_id=7, loader="pdf")
    line = TextFormatter().format(entry)
    assert line.endswith("pagelore.test: hello [job_id=7 loader=pdf]")


def test_configure_logging_replaces_its_handler():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        stream = io.StringIO()
        configure_logging(SimpleNamespace(LOG_LEVEL="info", LOG_FORMAT="json"))
        configure_logging(SimpleNamespace(LOG_LEVEL="info", LOG_FORMAT="json"), stream=stream)
        assert len([h for h in root.handlers if getattr(h, "_pagelore", False)]) == 1
        logging.getLogger("uvicorn.error").info("from uvicorn")
        logging.getLogger("httpx").info("chatty")
        lines = [json.loads(line) for line in stream.getvalue().splitlines()]
        assert [line["message"] for line in lines] == ["from uvicorn"]
        assert logging.getLogger("uvicorn.access").disabled
    finally:
        for handler in [h for h in root.handlers if getattr(h, "_pagelore", False)]:
            root.removeHandler(handler)
        for handler in saved[0]:
            if handler not in root.handlers:
                root.addHandler(handler)
        root.setLevel(saved[1])
        logging.getLogger("uvicorn.access").disabled = False


@pytest.mark.parametrize("incoming, kept", [
    ("abc-123", True), ("trace:1.2_3", True), ("a" * 128, True),
    ("", False), (None, False), ("a" * 129, False), ("bad id", False), ("x\ny", False)])
def test_request_ids(incoming, kept):
    request_id = new_request_id(incoming)
    assert (request_id == incoming) is kept
    assert request_id and len(request_id) <= 128


# ------------------------- HTTP middleware and /metrics -------------------------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    monkeypatch.setenv("METRICS_ENABLED", "true")
    app = FastAPI()

    @app.get("/items/{item_id}")
    def item(item_id: int):
        logging.getLogger("pagelore.test").info("in the route")
        # The route (in a worker thread) sees the request id its logs get.
        return {"id": item_id, "request_id": request_id_var.get()}

    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    app.include_router(metrics_router)
    app.add_middleware(ObservabilityMiddleware, settings=SimpleNamespace(
        LOG_ACCESS=True, LOG_SLOW_REQUEST_SECONDS=5.0))
    return TestClient(app, raise_server_exceptions=False)


def test_requests_are_counted_by_route_template(client, caplog):
    labels = {"method": "GET", "route": "/items/{item_id}"}
    before = sample("pagelore_http_requests_total", status="200", **labels)
    caplog.set_level(logging.DEBUG)
    for item_id in (1, 2, 3):
        response = client.get(f"/items/{item_id}")
        assert response.status_code == 200
    assert sample("pagelore_http_requests_total", status="200", **labels) == before + 3
    assert sample("pagelore_http_request_duration_seconds_count", **labels) >= 3
    assert sample("pagelore_http_requests_in_progress", method="GET") == 0
    access = [r for r in caplog.records if r.name == "pagelore.access"]
    assert access[-1].http_route == "/items/{item_id}" and access[-1].http_status == 200
    assert access[-1].http_path == "/items/3" and access[-1].levelno == logging.INFO


def test_request_id_is_kept_or_made(client):
    response = client.get("/items/1", headers={"X-Request-ID": "my-req-1"})
    assert response.headers["x-request-id"] == "my-req-1"
    assert response.json()["request_id"] == "my-req-1"
    made = client.get("/items/1", headers={"X-Request-ID": "not valid!"})
    assert made.headers["x-request-id"] not in ("", "not valid!")
    assert made.json()["request_id"] == made.headers["x-request-id"]
    assert request_id_var.get() is None


def test_unmatched_paths_and_errors(client, caplog):
    before = sample("pagelore_http_requests_total", method="GET", route="unmatched",
                    status="404")
    assert client.get("/nowhere/42").status_code == 404
    assert sample("pagelore_http_requests_total", method="GET", route="unmatched",
                  status="404") == before + 1
    caplog.set_level(logging.INFO)
    errors = sample("pagelore_http_exceptions_total", route="/boom", exception="RuntimeError")
    assert client.get("/boom").status_code == 500
    assert sample("pagelore_http_exceptions_total", route="/boom",
                  exception="RuntimeError") == errors + 1
    failed = [r for r in caplog.records if r.name == "pagelore.http"]
    assert failed and failed[-1].levelno == logging.ERROR and failed[-1].exc_info


def test_metrics_endpoint(client, monkeypatch):
    client.get("/items/1")
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert 'pagelore_http_requests_total{method="GET",route="/items/{item_id}",status="200"}' \
        in response.text

    monkeypatch.setenv("METRICS_TOKEN", "s3cret-token")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics",
                      headers={"Authorization": "Bearer s3cret-token"}).status_code == 200

    monkeypatch.setenv("METRICS_ENABLED", "false")
    assert client.get("/metrics").status_code == 404


def test_route_of():
    assert route_of({}) == "unmatched"
    assert route_of({"route": SimpleNamespace(path_format="/a/{id}")}) == "/a/{id}"
    assert route_of({"endpoint": object(), "path": "/mcp"}) == "/mcp"


def test_requests_get_a_server_span(client, spans):
    client.get("/items/5", headers={"X-Request-ID": "span-req"})
    server = [s for s in spans() if s.kind.name == "SERVER"][-1]
    assert server.name == "GET /items/{item_id}"
    assert server.attributes["http.route"] == "/items/{item_id}"
    assert server.attributes["http.response.status_code"] == 200
    assert server.attributes["pagelore.request_id"] == "span-req"


def test_latency_exemplars_link_to_traces(client, spans):
    client.get("/items/6")
    server = [s for s in spans() if s.kind.name == "SERVER"][-1]
    trace_id = format(server.context.trace_id, "032x")
    scrape = client.get("/metrics", headers={"Accept": "application/openmetrics-text"})
    assert scrape.headers["content-type"].startswith("application/openmetrics-text")
    assert f'# {{trace_id="{trace_id}"}}' in scrape.text
    assert "trace_id" not in client.get("/metrics").text  # the classic format has none


# ------------------------- providers -------------------------

def test_vector_db_operations_are_timed(tmp_path):
    from stores.vectordb.VectorDBInterface import TIMED_OPERATIONS, backend_name
    from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider

    assert backend_name(QdrantDBProvider) == "qdrant"
    db = QdrantDBProvider(distance_method="cosine", db_path=str(tmp_path / "qdrant"))
    db.connect()
    try:
        labels = {"backend": "qdrant", "operation": "is_collection_existed"}
        before = sample("pagelore_vectordb_requests_total", outcome="ok", **labels)
        assert db.is_collection_existed("nothing") is False
        assert sample("pagelore_vectordb_requests_total", outcome="ok", **labels) == before + 1
        assert sample("pagelore_vectordb_duration_seconds_count", **labels) >= 1
    finally:
        db.disconnect()
    assert "search_by_vector" in TIMED_OPERATIONS


def test_loader_failures_are_counted(tmp_path):
    from stores.loaders.LoaderFactory import LoaderFactory

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4 not really a pdf")
    factory = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="native", DOCLING_FALLBACK=True))
    failures = sum(s.value for metric in REGISTRY.collect()
                   if metric.name == "pagelore_loader_failures"
                   for s in metric.samples if s.labels.get("extension") == "pdf"
                   and s.name.endswith("_total"))
    with pytest.raises(Exception):
        factory.load(str(broken), "broken.pdf", "native")
    after = sum(s.value for metric in REGISTRY.collect()
                if metric.name == "pagelore_loader_failures"
                for s in metric.samples if s.labels.get("extension") == "pdf"
                and s.name.endswith("_total"))
    assert after == failures + 1

    text = tmp_path / "notes.txt"
    text.write_text("hello")
    labels = {"loader": "TEXT", "extension": "txt", "outcome": "extracted"}
    before = sample("pagelore_loader_documents_total", **labels)
    factory.load(str(text), "notes.txt", "native")
    assert sample("pagelore_loader_documents_total", **labels) == before + 1


def test_mcp_tools_are_counted():
    from routes.mcp_server import observed

    async def ok_tool(x: int) -> dict:
        return {"x": x}

    async def failing_tool() -> dict:
        raise RuntimeError("down")

    ok, failing = observed(ok_tool), observed(failing_tool)
    assert ok.__name__ == "ok_tool" and ok.__wrapped__ is ok_tool
    before = sample("pagelore_mcp_tool_calls_total", tool="ok_tool", outcome="ok")
    assert asyncio.run(ok(x=2)) == {"x": 2}
    with pytest.raises(RuntimeError):
        asyncio.run(failing())
    assert sample("pagelore_mcp_tool_calls_total", tool="ok_tool", outcome="ok") == before + 1
    assert sample("pagelore_mcp_tool_calls_total", tool="failing_tool", outcome="error") >= 1


def test_database_down_is_reported():
    """No Postgres at that address: pagelore_db_up is 0, nothing else is read."""
    from sqlalchemy import create_engine

    engine = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none_test",
                           connect_args={"connect_timeout": 1})
    families = {m.name: m for m in metrics.DatabaseCollector(engine, ttl=0).collect()}
    assert families["pagelore_db_up"].samples[0].value == 0
    assert "pagelore_jobs" not in families


# ------------------------- helpers -------------------------

@pytest.mark.parametrize("statement, operation", [
    ("SELECT 1", "SELECT"), ("  insert into x", "INSERT"), ("WITH a AS (...) SELECT", "WITH"),
    ("VACUUM", "OTHER"), ("", "OTHER")])
def test_sql_operation(statement, operation):
    assert metrics.sql_operation(statement) == operation


def test_context_vars_do_not_leak_between_tasks():
    seen = []

    def read():
        seen.append(llm_purpose_var.get())

    with llm_purpose("evaluation"):
        context = contextvars.copy_context()
    context.run(read)
    read()
    assert seen == ["evaluation", "other"]
