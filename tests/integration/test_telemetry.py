"""Metrics, logs and stage timings of real requests: ingestion, retrieval,
background jobs and the gauges read from Postgres."""
import logging

import pytest
from prometheus_client import REGISTRY

from utils import metrics
from utils.telemetry import instrument_engine

STAGES = {"prepare", "access", "embed", "vector_search", "keyword_search", "fetch_chunks",
          "rank", "select", "assemble"}


def sample(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def total(name, **labels):
    """The sum of ``name``'s samples whose labels include ``labels``."""
    return sum(s.value for metric in REGISTRY.collect() for s in metric.samples
               if s.name == name and labels.items() <= s.labels.items())


@pytest.fixture
def pid(api):
    return api.create_project("observed")["project_id"]


def test_retrieval_reports_its_stages(api, pid, caplog):
    api.upload_one(pid, "notes.txt")
    api.upload_one(pid, "guide.md")
    before = sample("pagelore_retrieval_requests_total", mode="hybrid", outcome="results")
    embed = sample("pagelore_retrieval_stage_duration_seconds_count", stage="embed")
    caplog.set_level(logging.INFO, logger="pagelore.retrieval")

    response = api.retrieve(pid, query="chunking search quality", mode="hybrid", top_k=3)

    timings = response["stats"]["timings_ms"]
    assert STAGES <= set(timings), timings
    assert all(value >= 0 for value in timings.values())
    assert sum(timings.values()) <= response["stats"]["took_ms"] + 1
    assert sample("pagelore_retrieval_requests_total", mode="hybrid",
                  outcome="results") == before + 1
    assert sample("pagelore_retrieval_stage_duration_seconds_count", stage="embed") == embed + 1
    assert sample("pagelore_retrieval_results_count", mode="hybrid") >= 1

    (line,) = [r for r in caplog.records if r.name == "pagelore.retrieval"]
    assert line.mode == "hybrid" and line.results == len(response["results"])
    assert line.query_chars == len("chunking search quality")
    assert not hasattr(line, "query")  # LOG_QUERY_TEXT is off
    assert line.timings_ms == timings


def test_failed_and_empty_searches_are_counted(api, pid):
    api.upload_one(pid, "notes.txt")
    empty = sample("pagelore_retrieval_requests_total", mode="keyword", outcome="empty")
    api.retrieve(pid, query="zebra xylophone", mode="keyword")
    assert sample("pagelore_retrieval_requests_total", mode="keyword",
                  outcome="empty") == empty + 1

    errors = sample("pagelore_retrieval_requests_total", mode="vector", outcome="error")
    api.retrieve(pid + 1000, query="anything", expect=404)
    assert sample("pagelore_retrieval_requests_total", mode="vector",
                  outcome="error") == errors + 1


def test_ingestion_and_loader_metrics(api, pid, caplog):
    indexed = sample("pagelore_ingestion_documents_total", outcome="indexed")
    failed = sample("pagelore_ingestion_documents_total", outcome="failed")
    embed = sample("pagelore_ingestion_stage_duration_seconds_count", stage="embed")
    caplog.set_level(logging.INFO)

    api.upload_one(pid, "notes.txt")
    result = api.upload(pid, raw=[("broken.pdf", b"%PDF-1.4 broken")])["results"][0]
    assert result["status"] == "failed"

    assert sample("pagelore_ingestion_documents_total", outcome="indexed") == indexed + 1
    assert sample("pagelore_ingestion_documents_total", outcome="failed") == failed + 1
    assert sample("pagelore_ingestion_stage_duration_seconds_count", stage="embed") == embed + 1
    assert sample("pagelore_loader_documents_total", loader="TEXT", extension="txt",
                  outcome="extracted") >= 1
    assert total("pagelore_loader_failures_total", extension="pdf") >= 1
    assert total("pagelore_embedding_requests_total", model="hash-64", input_type="document",
                 outcome="ok") >= 1
    assert total("pagelore_vectordb_requests_total", backend="qdrant",
                 operation="insert_many", outcome="ok") >= 1

    done = [r for r in caplog.records if getattr(r, "timings_ms", None) is not None
            and r.name != "pagelore.retrieval"]
    assert any(r.levelno == logging.INFO and "load" in r.timings_ms for r in done)
    assert any(r.levelno == logging.WARNING for r in done)


def test_job_metrics(api, pid):
    started = sample("pagelore_jobs_started_total", kind="upload")
    succeeded = sample("pagelore_jobs_finished_total", kind="upload", status="succeeded")
    waits = sample("pagelore_job_queue_wait_seconds_count", kind="upload")
    upload = api.upload(pid, raw=[("a.md", b"# A\n\nSome text about apples.")],
                        background=True)
    job_id = upload["job_id"]
    assert job_id

    collector = metrics.DatabaseCollector(api.env.engine, ttl=0)
    queued = {(m.name, tuple(s.labels.items())): s.value for m in collector.collect()
              for s in m.samples}
    assert queued[("pagelore_jobs", (("kind", "upload"), ("status", "queued")))] == 1
    assert queued[("pagelore_jobs_oldest_age_seconds",
                   (("kind", "upload"), ("status", "queued")))] >= 0
    assert queued[("pagelore_db_up", ())] == 1

    assert api.run_jobs() == [job_id]
    assert sample("pagelore_jobs_started_total", kind="upload") == started + 1
    assert sample("pagelore_jobs_finished_total", kind="upload",
                  status="succeeded") == succeeded + 1
    assert sample("pagelore_job_queue_wait_seconds_count", kind="upload") == waits + 1
    assert sample("pagelore_jobs_running", kind="upload") == 0

    after = {(m.name, tuple(s.labels.items())): s.value for m in collector.collect()
             for s in m.samples}
    assert after[("pagelore_jobs", (("kind", "upload"), ("status", "succeeded")))] == 1
    assert after[("pagelore_documents", (("status", "indexed"),))] == 1
    assert after[("pagelore_chunks", (("status", "indexed"),))] >= 1
    assert after[("pagelore_projects", ())] == 1
    assert ("pagelore_db_pool_connections", (("state", "size"),)) in after


def test_metrics_endpoint_with_the_database(api, pid, monkeypatch):
    instrument_engine(api.env.engine)  # as the app's lifespan does
    unregister = metrics.register_collector(metrics.DatabaseCollector(api.env.engine, ttl=0))
    try:
        api.upload_one(pid, "notes.txt")
        response = api.client.get("/metrics", headers={"X-Request-ID": "scrape-1"})
        assert response.status_code == 200
        assert response.headers["x-request-id"] == "scrape-1"
        body = response.text
        for line in ('pagelore_documents{status="indexed"} 1.0', "pagelore_projects 1.0",
                     "pagelore_db_up 1.0",
                     'pagelore_http_requests_total{method="POST",'
                     'route="/api/v1/projects/{project_id}/documents",status="200"}',
                     'pagelore_db_query_duration_seconds_count{operation="SELECT"}'):
            assert line in body, line
    finally:
        unregister()
    assert "pagelore_documents{" not in api.client.get("/metrics").text



def test_a_search_is_one_trace(api, pid):
    pytest.importorskip("opentelemetry.sdk")
    from types import SimpleNamespace

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from utils import tracing

    api.upload_one(pid, "notes.txt")
    instrument_engine(api.env.engine)
    exporter = InMemorySpanExporter()
    shutdown = tracing.setup_tracing(SimpleNamespace(
        TRACING_ENABLED=True, TRACING_SERVICE_NAME="pagelore-tests", APP_VERSION="0.0.0",
        TRACING_SAMPLE_RATIO=1.0, TRACING_OTLP_ENDPOINT=None), exporter=exporter)
    try:
        api.retrieve(pid, query="chunking search quality", mode="hybrid")
    finally:
        shutdown()
    spans = exporter.get_finished_spans()
    by_id = {s.context.span_id: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1

    def parent_name(span):
        return by_id[span.parent.span_id].name if span.parent else None

    names = {s.name: s for s in spans}
    assert names["POST /api/v1/projects/{project_id}/retrieve"].kind.name == "SERVER"
    assert parent_name(names["retrieval"]) == "POST /api/v1/projects/{project_id}/retrieve"
    assert parent_name(names["retrieval.embed"]) == "retrieval"
    assert parent_name(names["embedding"]) == "retrieval.embed"
    assert parent_name(names["vectordb.search_by_vector"]) == "retrieval.vector_search"
    assert any(s.name == "db SELECT" and parent_name(s) == "retrieval.keyword_search"
               for s in spans)
