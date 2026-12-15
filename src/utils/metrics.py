"""Prometheus metrics: what every part of Pagelore records, served at
``/metrics`` (``routes/observability.py``).

Every metric starts with ``pagelore_``. Labels hold only small, fixed sets
of values (routes as templates, provider and model names, stages, error
types), never ids, queries or file names, so the number of series stays
small. One process, one set of numbers: run one Uvicorn worker per container
and let Prometheus scrape each container.

Besides the counters and histograms below, ``DatabaseCollector`` reads, at
each scrape, the connection pool and (cached for a few seconds) the job
queue and the number of projects, documents and chunks from Postgres.
"""
import logging
import platform
import threading
import time
from typing import Callable, Dict, Iterable, Optional

from prometheus_client import REGISTRY, Counter, Gauge, Histogram, Info
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

logger = logging.getLogger("pagelore.metrics")

# Seconds.
FAST_BUCKETS = (0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
REQUEST_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0,
                   120.0)
STAGE_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
                 30.0, 60.0)
SLOW_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0,
                1800.0, 3600.0)
# Numbers of things (results, chunks, texts, ...).
COUNT_BUCKETS = (0, 1, 2, 3, 5, 10, 20, 50, 100, 200, 500, 1000, 5000)

# ------------------------- HTTP -------------------------

HTTP_REQUESTS = Counter(
    "pagelore_http_requests_total", "HTTP requests, by method, route template and status.",
    ["method", "route", "status"])
HTTP_DURATION = Histogram(
    "pagelore_http_request_duration_seconds", "Time to answer an HTTP request.",
    ["method", "route"], buckets=REQUEST_BUCKETS)
HTTP_IN_PROGRESS = Gauge(
    "pagelore_http_requests_in_progress", "HTTP requests being answered.", ["method"])
HTTP_EXCEPTIONS = Counter(
    "pagelore_http_exceptions_total", "Requests that ended in an unhandled exception (500).",
    ["route", "exception"])

# ------------------------- authentication -------------------------

AUTH_FAILURES = Counter(
    "pagelore_auth_failures_total",
    "Requests refused by API key checks: missing_key, invalid_key, insufficient_scope, "
    "project_denied.", ["reason"])

# ------------------------- retrieval -------------------------

RETRIEVAL_REQUESTS = Counter(
    "pagelore_retrieval_requests_total",
    "Searches, by mode and outcome (results, empty, error).", ["mode", "outcome"])
RETRIEVAL_DURATION = Histogram(
    "pagelore_retrieval_duration_seconds", "Time of a whole search.", ["mode"],
    buckets=REQUEST_BUCKETS)
RETRIEVAL_STAGE = Histogram(
    "pagelore_retrieval_stage_duration_seconds",
    "Time of each search stage: prepare, access, transform, embed, vector_search, "
    "keyword_search, fetch_chunks, rank, graph, parents, rerank, select, assemble.",
    ["stage"], buckets=STAGE_BUCKETS)
RETRIEVAL_RESULTS = Histogram(
    "pagelore_retrieval_results", "Results returned by a search.", ["mode"],
    buckets=COUNT_BUCKETS)
RETRIEVAL_CANDIDATES = Histogram(
    "pagelore_retrieval_candidates", "Candidates the indexes returned for a search.", ["mode"],
    buckets=COUNT_BUCKETS)
RETRIEVAL_FEATURES = Counter(
    "pagelore_retrieval_features_total",
    "Searches using an option: rerank, query_transform, graph, parents, diversity, filters, "
    "neighbors.",
    ["feature"])

# ------------------------- providers -------------------------

EMBEDDING_REQUESTS = Counter(
    "pagelore_embedding_requests_total", "Calls to the embedding model (one per batch).",
    ["provider", "model", "input_type", "outcome"])
EMBEDDING_DURATION = Histogram(
    "pagelore_embedding_duration_seconds", "Time of one embedding batch.",
    ["provider", "model", "input_type"], buckets=STAGE_BUCKETS)
EMBEDDING_TEXTS = Counter(
    "pagelore_embedding_texts_total", "Texts embedded.", ["provider", "model", "input_type"])

RERANK_REQUESTS = Counter(
    "pagelore_rerank_requests_total", "Calls to the reranker (one per batch).",
    ["provider", "model", "outcome"])
RERANK_DURATION = Histogram(
    "pagelore_rerank_duration_seconds", "Time of one reranker batch.", ["provider", "model"],
    buckets=STAGE_BUCKETS)
RERANK_DOCUMENTS = Counter(
    "pagelore_rerank_documents_total", "Passages scored by the reranker.", ["provider", "model"])

LLM_REQUESTS = Counter(
    "pagelore_llm_requests_total",
    "Calls to the LLM, by purpose (query_transform, chunk_context, graph, evaluation, api, "
    "other) and outcome.", ["provider", "model", "purpose", "outcome"])
LLM_DURATION = Histogram(
    "pagelore_llm_duration_seconds", "Time of one LLM call.", ["provider", "model", "purpose"],
    buckets=SLOW_BUCKETS)
LLM_TOKENS = Counter(
    "pagelore_llm_tokens_total", "Tokens the LLM read (input) and wrote (output).",
    ["provider", "model", "purpose", "direction"])

VECTORDB_REQUESTS = Counter(
    "pagelore_vectordb_requests_total", "Vector DB operations, by backend and outcome.",
    ["backend", "operation", "outcome"])
VECTORDB_DURATION = Histogram(
    "pagelore_vectordb_duration_seconds", "Time of one vector DB operation.",
    ["backend", "operation"], buckets=STAGE_BUCKETS)

# ------------------------- ingestion -------------------------

LOADER_DOCUMENTS = Counter(
    "pagelore_loader_documents_total", "Files extracted, by loader, file type and outcome.",
    ["loader", "extension", "outcome"])
LOADER_FAILURES = Counter(
    "pagelore_loader_failures_total", "Files a loader could not extract, by error type.",
    ["loader", "extension", "error"])
LOADER_DURATION = Histogram(
    "pagelore_loader_duration_seconds", "Time to extract a file's text.", ["loader"],
    buckets=SLOW_BUCKETS)

INGEST_DOCUMENTS = Counter(
    "pagelore_ingestion_documents_total", "Documents processed, by outcome (indexed, failed).",
    ["outcome"])
INGEST_FAILURES = Counter(
    "pagelore_ingestion_failures_total",
    "Documents that failed, by stage (load, chunk, context, embed, write) and error type.",
    ["stage", "error"])
INGEST_STAGE = Histogram(
    "pagelore_ingestion_stage_duration_seconds",
    "Time of each ingestion stage: load, chunk, context, embed, write.", ["stage"],
    buckets=SLOW_BUCKETS)
INGEST_DURATION = Histogram(
    "pagelore_ingestion_duration_seconds", "Time to process one document.",
    buckets=SLOW_BUCKETS)
INGEST_CHUNKS = Histogram(
    "pagelore_ingestion_chunks", "Chunks per processed document.", buckets=COUNT_BUCKETS)

# ------------------------- jobs -------------------------

JOBS_STARTED = Counter(
    "pagelore_jobs_started_total", "Background jobs this process started.", ["kind"])
JOBS_FINISHED = Counter(
    "pagelore_jobs_finished_total",
    "Background jobs this process ended, by status (succeeded, failed, cancelled, requeued, "
    "lost).", ["kind", "status"])
JOB_DURATION = Histogram(
    "pagelore_job_duration_seconds", "Time a job ran in this process.", ["kind"],
    buckets=SLOW_BUCKETS)
JOB_WAIT = Histogram(
    "pagelore_job_queue_wait_seconds", "Time a job waited in the queue before its first run.",
    ["kind"], buckets=SLOW_BUCKETS)
JOBS_RUNNING = Gauge(
    "pagelore_jobs_running", "Jobs running in this process.", ["kind"])
JOB_WORKERS = Gauge(
    "pagelore_job_worker_threads", "Job worker threads in this process (JOB_WORKERS).")
JOBS_RECOVERED = Counter(
    "pagelore_jobs_recovered_total",
    "Jobs whose worker died (no heartbeat), requeued or failed.", ["status"])

# ------------------------- knowledge graph -------------------------

GRAPH_BATCH_DURATION = Histogram(
    "pagelore_graph_extraction_duration_seconds", "Time to extract one batch of chunks.",
    ["extractor"], buckets=SLOW_BUCKETS)
GRAPH_CHUNKS = Counter(
    "pagelore_graph_chunks_total", "Chunks the graph extractor read, by outcome.",
    ["extractor", "outcome"])
GRAPH_ITEMS = Counter(
    "pagelore_graph_extracted_total", "Entities and relations extracted.",
    ["extractor", "kind"])

# ------------------------- Postgres -------------------------

DB_QUERY_DURATION = Histogram(
    "pagelore_db_query_duration_seconds", "Time of one SQL statement on the metadata DB.",
    ["operation"], buckets=FAST_BUCKETS)
DB_ERRORS = Counter(
    "pagelore_db_errors_total", "SQL statements that raised, by error type.", ["error"])

# ------------------------- MCP -------------------------

MCP_TOOL_CALLS = Counter(
    "pagelore_mcp_tool_calls_total", "MCP tool calls, by tool and outcome.", ["tool", "outcome"])
MCP_TOOL_DURATION = Histogram(
    "pagelore_mcp_tool_duration_seconds", "Time of one MCP tool call.", ["tool"],
    buckets=REQUEST_BUCKETS)

# ------------------------- the app -------------------------

BUILD_INFO = Info("pagelore_build", "Version and configured providers.")
HEALTH_CHECK = Gauge(
    "pagelore_health_check_ok", "Last /health result per component (1 ok, 0 failing).",
    ["component"])
STARTED_AT = Gauge("pagelore_start_time_seconds", "When the app started (Unix time).")


def outcome_of(error: Optional[BaseException]) -> str:
    return "ok" if error is None else "error"


def error_name(error: BaseException) -> str:
    return type(error).__name__


def set_build_info(settings, embedding=None, reranker=None, llm=None) -> None:
    BUILD_INFO.info({
        "version": str(getattr(settings, "APP_VERSION", "") or ""),
        "python": platform.python_version(),
        "vectordb_backend": str(getattr(settings, "VECTOR_DB_BACKEND", "") or "").lower(),
        "embedding_provider": getattr(embedding, "provider_name", "") or "",
        "embedding_model": getattr(embedding, "model_name", "") or "",
        "reranker": f"{reranker.provider_name}:{reranker.model_name}" if reranker else "",
        "llm": f"{llm.provider_name}:{llm.model_name}" if llm else "",
        "auth_enabled": str(bool(getattr(settings, "AUTH_ENABLED", False))).lower(),
    })
    STARTED_AT.set(time.time())


def sql_operation(statement: str) -> str:
    """SELECT, INSERT, UPDATE, DELETE, ... (the statement's first word)."""
    word = (statement or "").lstrip().split(None, 1)
    operation = word[0].upper() if word else ""
    return operation if operation in {"SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "BEGIN",
                                      "COMMIT", "ROLLBACK", "CREATE", "ALTER", "DROP"} \
        else "OTHER"


# ------------------------- read from Postgres at scrape time -------------------------

JOBS_SQL = """
SELECT kind, status, count(*) AS n,
       extract(epoch FROM now() - min(CASE WHEN status = 'running'
                                           THEN coalesce(started_at, created_at)
                                           ELSE created_at END)) AS oldest
FROM jobs WHERE status IN ('queued', 'running') OR finished_at > now() - interval '1 day'
GROUP BY kind, status
"""
DOCUMENTS_SQL = """
SELECT status, count(*) AS n, coalesce(sum(chunk_count), 0) AS chunks
FROM documents GROUP BY status
"""
PROJECTS_SQL = "SELECT count(*) FROM projects"


class DatabaseCollector(Collector):
    """Gauges read from the metadata DB when Prometheus scrapes: the
    connection pool (``engine.pool``), and (cached for ``ttl`` seconds, so
    frequent scrapes cost little) the job queue and the projects, documents
    and chunks stored. ``pagelore_db_up`` is 0 when Postgres can't be read."""

    def __init__(self, engine, ttl: float = 15.0,
                 clock: Callable[[], float] = time.monotonic):
        self.engine = engine
        self.ttl = ttl
        self.clock = clock
        self._lock = threading.Lock()
        self._cached_at: Optional[float] = None
        self._cached: Optional[dict] = None
        self._up = 1

    def describe(self):
        return []  # collected lazily; the registry doesn't need names up front

    def _read(self) -> Optional[dict]:
        with self._lock:
            now = self.clock()
            if self._cached_at is not None and now - self._cached_at < self.ttl:
                return self._cached
            try:
                from sqlalchemy import text
                with self.engine.connect() as connection:
                    jobs = connection.execute(text(JOBS_SQL)).all()
                    documents = connection.execute(text(DOCUMENTS_SQL)).all()
                    projects = connection.execute(text(PROJECTS_SQL)).scalar_one()
                self._cached = {"jobs": jobs, "documents": documents, "projects": projects}
                self._up = 1
            except Exception as error:
                logger.warning("Metrics: could not read Postgres: %s", error)
                self._cached = None
                self._up = 0
            self._cached_at = now
            return self._cached

    def collect(self) -> Iterable[GaugeMetricFamily]:
        yield from self._pool()
        data = self._read()
        up = GaugeMetricFamily("pagelore_db_up", "1 when the metrics could read Postgres.")
        up.add_metric([], self._up)
        yield up
        if data is None:
            return
        jobs = GaugeMetricFamily(
            "pagelore_jobs", "Background jobs in the queue (queued, running) and finished in "
            "the last day, by kind and status.", labels=["kind", "status"])
        oldest = GaugeMetricFamily(
            "pagelore_jobs_oldest_age_seconds",
            "Oldest queued job (since it was queued) or running job (since it started).",
            labels=["kind", "status"])
        for row in data["jobs"]:
            jobs.add_metric([row.kind, row.status], row.n)
            if row.status in ("queued", "running"):
                oldest.add_metric([row.kind, row.status], float(row.oldest or 0))
        yield jobs
        yield oldest
        documents = GaugeMetricFamily("pagelore_documents", "Documents stored, by status.",
                                      labels=["status"])
        chunks = GaugeMetricFamily("pagelore_chunks", "Chunks of the stored documents, by "
                                   "document status.", labels=["status"])
        for row in data["documents"]:
            documents.add_metric([row.status], row.n)
            chunks.add_metric([row.status], float(row.chunks))
        yield documents
        yield chunks
        projects = GaugeMetricFamily("pagelore_projects", "Projects stored.")
        projects.add_metric([], data["projects"])
        yield projects

    def _pool(self) -> Iterable[GaugeMetricFamily]:
        pool = getattr(self.engine, "pool", None)
        family = GaugeMetricFamily(
            "pagelore_db_pool_connections",
            "Metadata DB connection pool: size, checked_out (in use), idle and overflow.",
            labels=["state"])
        values: Dict[str, float] = {}
        for state, method in (("size", "size"), ("checked_out", "checkedout"),
                              ("idle", "checkedin"), ("overflow", "overflow")):
            read = getattr(pool, method, None)
            if callable(read):
                try:
                    values[state] = float(read())
                except Exception:
                    continue
        for state, value in values.items():
            family.add_metric([state], value)
        yield family


def register_collector(collector: Collector, registry=REGISTRY) -> Callable[[], None]:
    """Register ``collector``; the function that unregisters it."""
    registry.register(collector)

    def unregister() -> None:
        try:
            registry.unregister(collector)
        except KeyError:
            pass
    return unregister
