# Observability

`/api/v1/health` says whether Pagelore can reach its databases. To see what
it is doing (how busy it is, how long each search stage takes, which
loaders fail, how long jobs wait), Pagelore also has:

- **Metrics** for Prometheus at `GET /metrics`.
- **Logs**: one line per request, search, document and job, with a request
  id, as text or JSON.
- **Traces** (optional): OpenTelemetry spans for every request and job,
  down to each search stage, model call, vector DB operation and SQL
  statement.
- **Stage timings** in every search response (`stats.timings_ms`).

The Docker Compose file has an `observability` profile that runs
Prometheus, Grafana (with 13 dashboards), Loki, Tempo and Grafana Alloy next
to Pagelore.

## Run the monitoring stack

```bash
cp docker/env/.env.example.grafana docker/env/.env.grafana
cp docker/env/.env.example.postgres-exporter docker/env/.env.postgres-exporter
# In docker/env/.env.app: LOG_FORMAT=json and TRACING_ENABLED=true
docker compose -f docker/docker-compose.yml --profile observability up -d --build
```

| Service | Address | |
|---|---|---|
| Grafana | <http://localhost:3000> | Dashboards. Sign in with `GF_SECURITY_ADMIN_USER` / `GF_SECURITY_ADMIN_PASSWORD` of `env/.env.grafana` |
| Prometheus | <http://localhost:9090> | Metrics and alerts (`/alerts`) |
| Alloy | <http://localhost:12345> | Log collection pipeline |
| Tempo | `localhost:4317` | OTLP gRPC, for Pagelore running on the host |
| Loki | (compose network only) | Logs |
| postgres-exporter | (compose network only) | Postgres server metrics |

Every port listens on `127.0.0.1` only; change one with `GRAFANA_HOST_PORT`,
`PROMETHEUS_HOST_PORT`, `ALLOY_HOST_PORT` or `TEMPO_OTLP_HOST_PORT` (in the
shell or `docker/.env`). Without `--profile observability`, none of these
services start.

What each one does:

- **Prometheus** scrapes Pagelore's `/metrics`, Qdrant's `/metrics`,
  postgres-exporter and the monitoring services every 15 seconds, keeps 15
  days (`PROMETHEUS_RETENTION`), and evaluates the alert rules of
  `docker/prometheus/rules/pagelore.yml`.
- **Alloy** reads the logs of this Compose project's containers from Docker
  and sends them to **Loki** (kept 7 days). Pagelore's JSON lines get the
  labels `level` and `logger`, and `request_id`, `trace_id`, `span_id`,
  `job_id` as structured metadata.
- **Tempo** stores the traces (14 days) and turns them into span metrics
  and a service graph in Prometheus.
- **Grafana** has the three as data sources, linked: a log line's
  `trace_id` opens its trace, a span opens its logs, and the dots
  (exemplars) on latency panels open the trace of that request.

Pagelore running on the host with uv can use the same stack: set
`TRACING_OTLP_ENDPOINT=http://localhost:4317` in `src/.env`, and uncomment
the `pagelore-host` job in `docker/prometheus/prometheus.yml`.

## Dashboards

All are in the **Pagelore** folder, tagged `pagelore`, and linked to each
other (top right). The `instance` variable picks one app container when
several run.

| Dashboard | Shows |
|---|---|
| Overview | Up, version, uptime, request rate, errors, latency, searches, the job queue, documents, chunks, every scrape target |
| API | Requests by route template, method and status; latency per route; 4xx and 5xx by route; unhandled exceptions; refused API keys; slow requests |
| Retrieval | Searches by mode and outcome; latency; **average time per search by stage**, share of time per stage, p95 per stage; options used; results and candidates per search |
| Ingestion & loaders | Documents indexed and failed; time per stage (load, chunk, context, embed, write); failures by stage and error; chunks per document; files by loader and type; loader failures |
| Background jobs | Queue depth by kind and status, oldest job, waiting time, run time, outcomes, worker threads, jobs recovered after a crash |
| Embeddings & reranker | Calls, latency, texts and documents per second, errors, per model |
| LLM | Calls and latency by purpose (query_transform, chunk_context, graph, evaluation, check), tokens, failures |
| Vector DB & Qdrant | Each vector DB operation's rate, latency and errors; Qdrant's collections, vectors, REST and gRPC traffic, memory |
| Postgres | Pagelore's statements (by type), pool and errors; the server's connections, transactions, cache hit ratio, rows, locks, largest tables, sequential scans |
| Knowledge graph | Chunks extracted and failed, batch time, entities and relations, LLM tokens of builds, graph ranking in searches |
| MCP & authentication | MCP tool calls, latency and errors; requests refused by reason |
| Logs | Every container's logs with filters: service, level, logger, text, request id, trace id |
| Traces | Slow and failed requests, recent searches and jobs, span metrics, the service graph |

The dashboards are generated: edit `docker/grafana/build_dashboards.py` and
run it (`python docker/grafana/build_dashboards.py`) rather than editing the
JSON. Changes made in Grafana's UI are not saved to the files.

## Metrics

`GET /metrics` serves Prometheus' text format (OpenMetrics, with exemplars,
when the scraper asks for it). It is outside `/api/v1` and does not use API
keys. When the port is reachable from outside, set `METRICS_TOKEN`: scrapes
then need `Authorization: Bearer <token>` (in Prometheus: the commented
`authorization` block of `docker/prometheus/prometheus.yml`). Or block
`/metrics` at the proxy.

Every metric starts with `pagelore_`. Labels hold only small, fixed sets of
values: route templates (`/api/v1/projects/{project_id}/retrieve`), stages,
provider and model names, error types. Never ids, queries or file names.

| Metric | Labels | |
|---|---|---|
| `pagelore_http_requests_total` | `method`, `route`, `status` | Requests (`route="unmatched"` for paths no route has) |
| `pagelore_http_request_duration_seconds` | `method`, `route` | Histogram |
| `pagelore_http_requests_in_progress` | `method` | |
| `pagelore_http_exceptions_total` | `route`, `exception` | Unhandled exceptions (500) |
| `pagelore_auth_failures_total` | `reason` | `missing_key`, `invalid_key`, `insufficient_scope`, `project_denied`, `user_key_denied` |
| `pagelore_retrieval_requests_total` | `mode`, `outcome` | Searches: `results`, `empty` or `error` |
| `pagelore_retrieval_duration_seconds` | `mode` | Whole search |
| `pagelore_retrieval_stage_duration_seconds` | `stage` | `prepare`, `access`, `transform`, `embed`, `vector_search`, `keyword_search`, `fetch_chunks`, `rank`, `graph`, `parents`, `rerank`, `select`, `assemble` |
| `pagelore_retrieval_results`, `pagelore_retrieval_candidates` | `mode` | Histograms of counts per search |
| `pagelore_retrieval_features_total` | `feature` | `rerank`, `query_transform`, `graph`, `parents`, `diversity`, `filters`, `neighbors` |
| `pagelore_embedding_requests_total` | `provider`, `model`, `input_type`, `outcome` | Calls to the embedding model (`input_type`: `query` or `document`) |
| `pagelore_embedding_duration_seconds`, `pagelore_embedding_texts_total` | `provider`, `model`, `input_type` | |
| `pagelore_rerank_requests_total` | `provider`, `model`, `outcome` | |
| `pagelore_rerank_duration_seconds`, `pagelore_rerank_documents_total` | `provider`, `model` | |
| `pagelore_llm_requests_total` | `provider`, `model`, `purpose`, `outcome` | `purpose`: `query_transform`, `chunk_context`, `graph`, `evaluation`, `check`, `other` |
| `pagelore_llm_duration_seconds` | `provider`, `model`, `purpose` | |
| `pagelore_llm_tokens_total` | `provider`, `model`, `purpose`, `direction` | `input` or `output` |
| `pagelore_vectordb_requests_total` | `backend`, `operation`, `outcome` | Every vector DB operation (`search_by_vector`, `insert_many`, ...) |
| `pagelore_vectordb_duration_seconds` | `backend`, `operation` | |
| `pagelore_loader_documents_total` | `loader`, `extension`, `outcome` | Files read: `extracted` or `failed` |
| `pagelore_loader_failures_total` | `loader`, `extension`, `error` | |
| `pagelore_loader_duration_seconds` | `loader` | |
| `pagelore_ingestion_documents_total` | `outcome` | `indexed` or `failed` |
| `pagelore_ingestion_failures_total` | `stage`, `error` | |
| `pagelore_ingestion_stage_duration_seconds` | `stage` | `load`, `chunk`, `context`, `embed`, `write` |
| `pagelore_ingestion_duration_seconds`, `pagelore_ingestion_chunks` | | Per document |
| `pagelore_jobs_started_total` | `kind` | Background jobs this process started |
| `pagelore_jobs_finished_total` | `kind`, `status` | `succeeded`, `failed`, `cancelled`, `requeued`, `lost` |
| `pagelore_job_duration_seconds`, `pagelore_job_queue_wait_seconds` | `kind` | Run time; time queued before the first run |
| `pagelore_jobs_running` | `kind` | In this process |
| `pagelore_job_worker_threads` | | `JOB_WORKERS` |
| `pagelore_jobs_recovered_total` | `status` | Jobs whose worker died, requeued or failed |
| `pagelore_graph_extraction_duration_seconds` | `extractor` | Per batch of chunks |
| `pagelore_graph_chunks_total` | `extractor`, `outcome` | |
| `pagelore_graph_extracted_total` | `extractor`, `kind` | `entity` or `relation` |
| `pagelore_db_query_duration_seconds` | `operation` | Every SQL statement (`SELECT`, `INSERT`, ...) |
| `pagelore_db_errors_total` | `error` | |
| `pagelore_mcp_tool_calls_total` | `tool`, `outcome` | |
| `pagelore_mcp_tool_duration_seconds` | `tool` | |
| `pagelore_health_check_ok` | `component` | The last `/health` result (1 or 0) |
| `pagelore_build_info` | `version`, `python`, `vectordb_backend`, `embedding_provider`, `embedding_model`, `reranker`, `llm`, `auth_enabled` | Always 1 |
| `pagelore_start_time_seconds` | | |

Read from Postgres at each scrape (cached 15 seconds), so they cover every
process and survive restarts:

| Metric | Labels | |
|---|---|---|
| `pagelore_jobs` | `kind`, `status` | Jobs queued and running, and finished in the last day: **the queue depth** |
| `pagelore_jobs_oldest_age_seconds` | `kind`, `status` | Oldest queued job (since queued) and running job (since started) |
| `pagelore_documents`, `pagelore_chunks` | `status` | Stored documents and their chunks |
| `pagelore_projects` | | |
| `pagelore_db_pool_connections` | `state` | `size`, `checked_out`, `idle`, `overflow` |
| `pagelore_db_up` | | 0 when Postgres can't be read |

Counters and histograms are per process: run one Uvicorn worker per
container (as the image does) and let Prometheus scrape each container.

### Alerts

`docker/prometheus/rules/pagelore.yml` has rules for: Pagelore down, over
5% of requests failing, p95 search time over 2 seconds, Postgres
unreachable, a failing health check, a job queued over 15 minutes, failed
jobs, over 20% of documents failing, failing model or vector DB calls. They
show in Prometheus (`/alerts`) and in Grafana; add an Alertmanager to send
them.

## Stage timings in responses

Every search response has `stats.timings_ms`: milliseconds spent in each
stage, for that request.

```json
"stats": {
  "candidates": 24,
  "timings_ms": {"prepare": 2.1, "access": 0.0, "embed": 18.4, "vector_search": 6.2,
                 "keyword_search": 3.9, "fetch_chunks": 1.7, "rank": 0.3,
                 "parents": 1.1, "rerank": 142.5, "select": 0.2, "assemble": 0.8},
  "took_ms": 178.9
}
```

Only the stages the search ran are listed. A stage run more than once (one
vector search per query with `query_transform`) adds up.

## Logs

Pagelore logs through one handler, Uvicorn's lines included:

| Setting | Default | |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG` adds a line per embedding, rerank, LLM and vector DB call |
| `LOG_FORMAT` | `text` | `json`: one object per line (`docker/env/.env.example.app` uses it) |
| `LOG_ACCESS` | `true` | One line per request |
| `LOG_SLOW_REQUEST_SECONDS` | `5` | Slower requests are logged as warnings |
| `LOG_QUERY_TEXT` | `false` | Put the query text in search logs. Off: only its length (queries may hold personal data) |

What is logged:

| Logger | |
|---|---|
| `pagelore.access` | Each request: method, path, route, status, duration, response size, client IP, API key id. Health checks and `/metrics` at DEBUG |
| `pagelore.http` | Unhandled exceptions, with the traceback |
| `pagelore.retrieval` | Each search: mode, results, candidates, stage timings |
| `pagelore.ingest`, `pagelore.loaders` | Each document: loader, chunks, strategy, stage timings; failures with the stage and error |
| `pagelore.jobs` | Each job start and end, with its outcome and duration; crash recovery |
| `pagelore.graph` | Graph builds, a line per batch at DEBUG |
| `pagelore.auth` | Refused requests (the key's id when known, never the key) |
| `pagelore.mcp` | Each MCP tool call and its outcome (not its arguments) |
| `pagelore.embedding`, `pagelore.rerank`, `pagelore.llm`, `pagelore.vectordb` | Each call, at DEBUG |

Every line made while handling a request carries its `request_id`; lines of
a background job carry its `job_id`; with tracing, `trace_id` and `span_id`
too. A JSON line:

```json
{"time": "2026-12-14T10:21:07.412Z", "level": "info", "logger": "pagelore.retrieval",
 "message": "Search (hybrid): 5 results from 24 candidates in 178.9 ms",
 "request_id": "6f1c0e5a9b2d4c3e8f7a1b2c3d4e5f60",
 "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736", "span_id": "00f067aa0ba902b7",
 "mode": "hybrid", "top_k": 5, "project_ids": [3], "features": ["rerank"],
 "query_chars": 31, "results": 5, "candidates": 24, "duration_ms": 178.9,
 "timings_ms": {"embed": 18.4, "vector_search": 6.2, "rerank": 142.5}}
```

### Request ids

Send `X-Request-ID` (letters, digits, `.`, `_`, `:`, `-`, up to 128) and
Pagelore uses it; otherwise it makes one. Either way the response carries
it in `X-Request-ID`, so a client can report it and you can find every log
line of that request.

## Tracing

Tracing needs the `tracing` extra (in the Docker image by default):

```bash
uv sync --extra tracing
```

| Setting | Default | |
|---|---|---|
| `TRACING_ENABLED` | `false` | Send spans |
| `TRACING_OTLP_ENDPOINT` | empty | OTLP gRPC endpoint, e.g. `http://tempo:4317`. Empty: `OTEL_EXPORTER_OTLP_ENDPOINT`, else `localhost:4317` |
| `TRACING_SERVICE_NAME` | `pagelore` | `service.name` of the spans |
| `TRACING_SAMPLE_RATIO` | `1.0` | Share of traces kept. A request whose `traceparent` is sampled is always kept |

A request's trace:

```text
POST /api/v1/projects/{project_id}/retrieve      (server span)
└─ retrieval
   ├─ retrieval.prepare          ─ db SELECT
   ├─ retrieval.embed            ─ embedding
   ├─ retrieval.vector_search    ─ vectordb.search_by_vector
   ├─ retrieval.keyword_search   ─ db SELECT
   ├─ retrieval.fetch_chunks     ─ db SELECT
   ├─ retrieval.rerank           ─ rerank
   └─ retrieval.assemble         ─ db SELECT
```

A document's ingestion is an `ingest.document` span with a child per stage
(`ingest.load`, `ingest.chunk`, `ingest.context` with its `llm` calls,
`ingest.embed`, `ingest.write` with the vector DB and SQL calls); a background job is a trace of its own
(`job.run`), with each document inside. Pagelore continues the caller's
trace when the request has a W3C `traceparent` header. Spans of the
threads a request starts (contextual chunks, graph extraction, evaluation)
stay in its trace.

Any OTLP backend works (Jaeger, Grafana Tempo, Honeycomb, an OpenTelemetry
Collector, ...).
