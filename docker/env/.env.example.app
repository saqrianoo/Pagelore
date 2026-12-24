# Environment of the fastapi container. Copy to docker/env/.env.app.
# Every option is documented in src/.env.example; add any of them here.
# Hosts are service names on the compose network, not localhost.

# ========================= App Config =========================
APP_NAME="pagelore"
APP_VERSION="0.2.0"

# ========================= Authentication =========================
# Requests need an API key when this is true; ADMIN_API_KEY (32+ characters)
# creates the first keys. See src/.env.example.
AUTH_ENABLED=false
ADMIN_API_KEY=

# ========================= MCP server =========================
# /mcp for AI agents. With AUTH_ENABLED=false only localhost may call it:
# list other host names (e.g. a service name) in MCP_ALLOWED_HOSTS.
MCP_ENABLED=true
MCP_ALLOWED_HOSTS=

# ========================= Observability =========================
# JSON logs for Loki (Alloy turns level, logger, request_id, trace_id and
# job_id into labels and metadata); text is easier to read with docker logs.
LOG_LEVEL="INFO"
LOG_FORMAT="json"
# Prometheus scrapes /metrics over the compose network. Port 8000 is
# published, so set a token when the host is reachable from outside (and
# give it to Prometheus: docker/prometheus/prometheus.yml).
METRICS_ENABLED=true
METRICS_TOKEN=
# Traces to the Tempo of the observability profile (the image needs the
# tracing extra, in PAGELORE_EXTRAS by default).
TRACING_ENABLED=false
TRACING_OTLP_ENDPOINT=http://tempo:4317
TRACING_SAMPLE_RATIO=1.0

# ========================= Metadata DB Config =========================
# Same credentials as docker/env/.env.postgres
POSTGRES_USERNAME="admin"
POSTGRES_PASSWORD="admin"
POSTGRES_HOST="postgres"
POSTGRES_PORT=5432
POSTGRES_MAIN_DATABASE="pagelore"

# ========================= Vector DB Config =========================
# The compose Qdrant server. For PGVECTOR, reuse the Postgres above:
#   VECTOR_DB_BACKEND="PGVECTOR"
#   VECTOR_DB_URL="postgresql://admin:admin@postgres:5432/pagelore"
VECTOR_DB_BACKEND="QDRANT"
VECTOR_DB_URL="http://qdrant:6333"
VECTOR_DB_DISTANCE_METHOD="cosine"

# ========================= Embedding Config =========================
# The provider's extra must be in the image (PAGELORE_EXTRAS, see docker-compose.yml).
EMBEDDING_PROVIDER="SENTENCE_TRANSFORMERS"
EMBEDDING_MODEL=
EMBEDDING_API_KEY=
# Servers on the host machine are reached through host.docker.internal:
#   OLLAMA    EMBEDDING_URL="http://host.docker.internal:11434"
#   LMSTUDIO  EMBEDDING_URL="http://host.docker.internal:1234/v1"
EMBEDDING_URL=

# ========================= Reranker Config =========================
# Empty = no reranker; see src/.env.example for the providers (their extra
# must be in the image too).
RERANKER_PROVIDER=
RERANKER_MODEL=
RERANKER_API_KEY=
RERANKER_URL=
RERANK_BY_DEFAULT=false

# ========================= LLM Config =========================
# Optional LLM for internal work (never question answering). Empty = none;
# see src/.env.example for the providers (their extra must be in the image).
# A server on the host: LLM_URL="http://host.docker.internal:11434" (Ollama)
LLM_PROVIDER=
LLM_MODEL=
LLM_API_KEY=
LLM_URL=

# ========================= Background jobs =========================
# Requests with background=true become jobs in Postgres (the jobs table):
# poll GET /api/v1/projects/{id}/jobs/{job_id}. A restart resumes them.
# Worker threads in this process; 0 = it only queues jobs (another runs them).
JOB_WORKERS=2
# Seconds between looks at the queue when idle.
JOB_POLL_SECONDS=2
# A running job with no heartbeat for this long is taken as dead and queued
# again (or failed after JOB_MAX_ATTEMPTS runs).
JOB_STALE_SECONDS=120
JOB_MAX_ATTEMPTS=3
# Finished jobs are deleted after this many days.
JOB_RETENTION_DAYS=14

# ========================= Ingestion Config =========================
# Defaults shown; see src/.env.example for every chunking option.
FILE_MAX_SIZE_MB=100
FILE_MAX_FILES_PER_REQUEST=50
FILE_KEEP_ORIGINALS=true
CHUNKING_STRATEGY="auto"
CHUNK_SIZE=1000
CHUNK_OVERLAP=200
# Small-to-big retrieval: parents of about this size (empty = off).
PARENT_CHUNK_SIZE=
# Contextual retrieval: the LLM writes a context per chunk (needs LLM_PROVIDER).
CHUNK_LLM_CONTEXT=false
# Keyword index language of new projects: arabic_english (Arabic and English
# words each stemmed in their language), english, arabic, ..., simple.
TEXT_SEARCH_LANGUAGE="arabic_english"
# New chunks merged into a project's compact keyword index at a time (0 = off).
KEYWORD_INDEX_MERGE_CHUNKS=2000
# OCR (images, scanned PDFs) needs the ocr extra and tesseract in the image;
# legacy .doc/.xls/.ppt need LibreOffice (see docker/pagelore/Dockerfile).
OCR_LANGUAGES="eng"
# Remove PDF running headers / footers and page numbers before chunking.
PDF_REMOVE_HEADERS_FOOTERS=true
# Main extractor: native | docling (build the image with PAGELORE_EXTRAS
# including docling; see src/.env.example for the DOCLING_* options).
DOCUMENT_EXTRACTOR="native"
DOCLING_FALLBACK=true

# Web pages (POST .../documents/url); see src/.env.example.
URL_MAX_PAGES=500
URL_CRAWL_DELAY_MS=250
URL_ALLOW_PRIVATE_NETWORKS=false
# S3 (POST .../documents/s3; the image needs the s3 extra). Empty keys:
# boto3's default chain.
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
S3_REGION=
S3_ENDPOINT_URL=
S3_ADDRESSING_STYLE="auto"
S3_BUCKETS=
