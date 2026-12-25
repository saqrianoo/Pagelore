from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List, Optional

class Settings(BaseSettings):
    # ========================= App Config =========================
    APP_NAME: str
    APP_VERSION: str

    # ========================= Authentication =========================
    # Off: anyone who can reach the API can use all of it. On: every request
    # (except GET /api/v1/ and the API docs) needs an API key.
    AUTH_ENABLED: bool = False
    # A key with every permission, kept in the environment rather than the
    # database: use it to create the first keys. At least 32 characters.
    ADMIN_API_KEY: Optional[str] = None

    # ========================= MCP server =========================
    # The MCP endpoint (/mcp) for AI agents, with the same API keys and rules
    # as the REST API.
    MCP_ENABLED: bool = True
    # Host headers MCP requests may carry, comma-separated, e.g.
    # "pagelore.example.com,localhost:*" ("*" = any). Empty: only localhost
    # while AUTH_ENABLED=false (against DNS rebinding), any host when it is on.
    MCP_ALLOWED_HOSTS: str = ""

    # ========================= Observability =========================
    # Logs: DEBUG | INFO | WARNING | ERROR; json (one object per line, for
    # Loki and other collectors) or text. LOG_ACCESS: a line per request.
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "text"
    LOG_ACCESS: bool = True
    # Requests slower than this are logged as warnings.
    LOG_SLOW_REQUEST_SECONDS: float = 5.0
    # Log the text of search queries (they may hold personal data); off: only
    # their length.
    LOG_QUERY_TEXT: bool = False
    # Prometheus metrics at GET /metrics; with METRICS_TOKEN set, scrapes need
    # `Authorization: Bearer <token>` (set it when /metrics is reachable from
    # outside).
    METRICS_ENABLED: bool = True
    METRICS_TOKEN: Optional[str] = None
    # OpenTelemetry tracing (uv sync --extra tracing): spans sent over OTLP
    # gRPC to TRACING_OTLP_ENDPOINT, e.g. http://tempo:4317 (empty: the
    # OTEL_EXPORTER_OTLP_ENDPOINT variable, else localhost:4317).
    TRACING_ENABLED: bool = False
    TRACING_OTLP_ENDPOINT: Optional[str] = None
    TRACING_SERVICE_NAME: str = "pagelore"
    # Share of traces kept (0 to 1); a request that is part of a sampled
    # trace (its traceparent says so) is always kept.
    TRACING_SAMPLE_RATIO: float = 1.0

    # ========================= Vector DB Config =========================
    # One of: QDRANT, CHROMA, PINECONE, WEAVIATE, MILVUS, PGVECTOR, FAISS, LANCEDB, ELASTICSEARCH
    VECTOR_DB_BACKEND: str = "QDRANT"
    # Folder (under src/assets/database) for embedded providers when no URL is set
    VECTOR_DB_PATH: str = "vector_db"
    # cosine | dot
    VECTOR_DB_DISTANCE_METHOD: str = "cosine"
    # Server / cloud connection (leave empty to use embedded mode where supported)
    VECTOR_DB_URL: Optional[str] = None
    VECTOR_DB_API_KEY: Optional[str] = None
    # Qdrant server: candidates its index visits per search (hnsw_ef).
    # Higher finds more of the true nearest chunks, slower. Empty = Qdrant's.
    QDRANT_HNSW_EF: Optional[int] = None
    # Qdrant server: keep vectors compressed in memory (1, 2, 4 or 8 bits per
    # number instead of 32) and the originals on disk. New collections only.
    QDRANT_QUANTIZATION_BITS: Optional[int] = None
    # Pinecone serverless index location
    PINECONE_CLOUD: str = "aws"
    PINECONE_REGION: str = "us-east-1"

    # ========================= Embedding Config =========================
    # One of: SENTENCE_TRANSFORMERS, FASTEMBED, OLLAMA, OPENAI, AZURE_OPENAI, GEMINI,
    # COHERE, VOYAGE, MISTRAL, JINA, HUGGINGFACE, BEDROCK, OPENROUTER, LOCALAI,
    # LMSTUDIO, LEMONADE, LITELLM, OPENAI_COMPATIBLE
    EMBEDDING_PROVIDER: str = "SENTENCE_TRANSFORMERS"
    # Empty = the provider's default model
    EMBEDDING_MODEL: Optional[str] = None
    # Shorter vectors for models that support it (Matryoshka / output dimension)
    EMBEDDING_DIMENSIONS: Optional[int] = None
    EMBEDDING_API_KEY: Optional[str] = None
    # Server / endpoint (Ollama host, OpenAI-compatible base URL, TEI, Azure endpoint, ...)
    EMBEDDING_URL: Optional[str] = None
    # Texts per request (capped by each provider's limit)
    EMBEDDING_BATCH_SIZE: Optional[int] = None
    # Prepended to texts, for models that expect them and have no native option
    EMBEDDING_QUERY_PREFIX: str = ""
    EMBEDDING_DOCUMENT_PREFIX: str = ""
    # L2-normalize vectors (needed for the dot distance method)
    EMBEDDING_NORMALIZE: bool = True
    # Provider-specific
    EMBEDDING_DEVICE: Optional[str] = None                # sentence-transformers: cpu | cuda | mps
    EMBEDDING_TRUST_REMOTE_CODE: bool = False             # sentence-transformers
    AZURE_OPENAI_API_VERSION: str = "2024-10-21"
    GOOGLE_CLOUD_PROJECT: Optional[str] = None            # Gemini on Vertex AI
    GOOGLE_CLOUD_LOCATION: Optional[str] = None
    HUGGINGFACE_INFERENCE_PROVIDER: Optional[str] = None  # e.g. hf-inference
    AWS_REGION: Optional[str] = None                      # Bedrock

    # ========================= Reranker Config =========================
    # Empty = no reranker. One of: SENTENCE_TRANSFORMERS, FASTEMBED, COHERE,
    # VOYAGE, JINA, BEDROCK, GEMINI (Vertex AI Ranking API), OPENROUTER,
    # HUGGINGFACE (TEI server), OPENAI_COMPATIBLE, LOCALAI, LEMONADE, LITELLM.
    # (OPENAI, AZURE_OPENAI, MISTRAL, OLLAMA and LMSTUDIO have no rerank API.)
    RERANKER_PROVIDER: Optional[str] = None
    # Empty = the provider's default model
    RERANKER_MODEL: Optional[str] = None
    RERANKER_API_KEY: Optional[str] = None
    # Server / endpoint (rerank server base URL, TEI, Cohere on Azure, ...)
    RERANKER_URL: Optional[str] = None
    # Documents per request (capped by each provider's limit)
    RERANKER_BATCH_SIZE: Optional[int] = None
    # sentence-transformers
    RERANKER_DEVICE: Optional[str] = None
    RERANKER_TRUST_REMOTE_CODE: bool = False
    RERANKER_MAX_LENGTH: Optional[int] = None             # tokens per query + document pair
    # Rerank every retrieval unless the request says "rerank": false.
    RERANK_BY_DEFAULT: bool = False

    # ========================= LLM Config =========================
    # Optional chat model for Pagelore's own internal work (entity
    # extraction, chunk context, glossaries, ...), never for answering
    # questions. Empty = no LLM; features that need one stay off. One of:
    # OPENAI, AZURE_OPENAI, ANTHROPIC, GEMINI, MISTRAL, COHERE, BEDROCK,
    # OLLAMA, HUGGINGFACE, OPENAI_COMPATIBLE, VLLM, LLAMA_CPP, LOCALAI,
    # LMSTUDIO, LEMONADE, LITELLM, OPENROUTER, GROQ, DEEPSEEK, XAI, TOGETHER,
    # FIREWORKS, CEREBRAS, DEEPINFRA, NVIDIA
    LLM_PROVIDER: Optional[str] = None
    # Empty = the provider's default model
    LLM_MODEL: Optional[str] = None
    LLM_API_KEY: Optional[str] = None
    # Server / endpoint (Ollama host, OpenAI-compatible base URL, Azure endpoint, ...)
    LLM_URL: Optional[str] = None
    # Empty = the model's default (some models reject a temperature)
    LLM_TEMPERATURE: Optional[float] = None
    # Most tokens per reply, reasoning included
    LLM_MAX_TOKENS: int = 4096
    # How JSON replies are enforced: schema | json | prompt (empty = the
    # provider's default); see the README.
    LLM_STRUCTURED_OUTPUT: Optional[str] = None
    # Seconds per request, and retries of failed requests (clients that retry)
    LLM_TIMEOUT: float = 120.0
    LLM_MAX_RETRIES: int = 2
    # Parallel LLM requests of one job (chunk contexts of a document,
    # evaluation questions)
    LLM_CONCURRENCY: int = 4
    # Chunk context (CHUNK_LLM_CONTEXT): the most document text sent with
    # each chunk; longer documents send the part around the chunk.
    LLM_CONTEXT_MAX_DOCUMENT_CHARS: int = 60000

    # Knowledge graph, gliner extractor (the gliner extra): the GLiNER model
    # (a Hugging Face id or a local folder; downloaded on first use), the
    # score an entity needs, and the device (cpu, cuda, mps).
    GRAPH_GLINER_MODEL: str = "urchade/gliner_multi-v2.1"
    GRAPH_GLINER_THRESHOLD: float = 0.5
    GRAPH_GLINER_DEVICE: str = "cpu"

    # ========================= Metadata DB Config =========================
    # Postgres database that records each collection's embedding model (and,
    # later, documents and chunks). Docker Compose runs it; see docker/.
    POSTGRES_USERNAME: str
    POSTGRES_PASSWORD: str
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_MAIN_DATABASE: str = "pagelore"

    # ========================= Ingestion Config =========================
    # Largest file accepted in an upload (each file of an archive too).
    FILE_MAX_SIZE_MB: int = 100
    # Files accepted in one upload request.
    FILE_MAX_FILES_PER_REQUEST: int = 50
    # Keep uploaded files (under src/assets/files/<project_id>/) so documents
    # can be re-extracted later; re-chunking only needs the stored text.
    FILE_KEEP_ORIGINALS: bool = True
    # ZIP / TAR uploads: each file inside becomes a document, within these limits.
    ARCHIVE_MAX_FILES: int = 1000
    ARCHIVE_MAX_TOTAL_SIZE_MB: int = 1024
    # Uploaded Slack exports, mailboxes and Jira / Linear / GitHub ticket
    # exports: each conversation or ticket becomes a document (false: the
    # file is read like any other), up to this many per request.
    SPLIT_EXPORTS: bool = True
    EXPORT_MAX_DOCUMENTS: int = 10000

    # Default chunking (a project, and each upload, can override every option).
    # auto | fixed | token | recursive | sentence | paragraph | page | markdown |
    # code | semantic | table | json  (auto picks by file type)
    CHUNKING_STRATEGY: str = "auto"
    CHUNK_SIZE: int = 1000
    CHUNK_OVERLAP: int = 200
    # chars | tokens (tokens counts with tiktoken, uv sync --extra tiktoken)
    CHUNK_LENGTH_UNIT: str = "chars"
    CHUNK_TOKEN_ENCODING: str = "cl100k_base"
    # Embed each chunk with a <document_metadata> header (file, title, page,
    # section); the stored chunk text stays clean.
    CHUNK_CONTEXTUAL_HEADER: bool = False
    # Contextual retrieval: the LLM writes a short context situating each
    # chunk in its document; it is embedded and keyword-indexed with the
    # chunk. Needs LLM_PROVIDER; one LLM call per chunk at ingestion.
    CHUNK_LLM_CONTEXT: bool = False
    # Small-to-big retrieval: group consecutive chunks into parents of about
    # this size (CHUNK_LENGTH_UNIT); chunks are searched, parents returned.
    # Unset = no parents.
    PARENT_CHUNK_SIZE: Optional[int] = None

    # ========================= Web Pages (POST .../documents/url) =========================
    # Seconds per request (connect, each read).
    URL_FETCH_TIMEOUT_SECONDS: float = 30
    # Most pages (and files) one crawl fetches; a request asks for fewer.
    URL_MAX_PAGES: int = 500
    # Pause between requests of a crawl, to be gentle with the site.
    URL_CRAWL_DELAY_MS: int = 250
    # Allow URLs that resolve to private, loopback, link-local or other
    # non-public addresses (an intranet wiki). Off: they are refused, so API
    # users can not make the server read internal services (SSRF).
    URL_ALLOW_PRIVATE_NETWORKS: bool = False
    URL_USER_AGENT: str = "PageloreBot/0.1"

    # ========================= S3 (POST .../documents/s3) =========================
    # Credentials come from these settings only (never from requests); empty =
    # boto3's default chain (AWS_* environment variables, ~/.aws, an IAM role).
    # Needs uv sync --extra s3.
    S3_ACCESS_KEY_ID: Optional[str] = None
    S3_SECRET_ACCESS_KEY: Optional[str] = None
    S3_SESSION_TOKEN: Optional[str] = None
    S3_REGION: Optional[str] = None
    # S3-compatible storage: MinIO, Cloudflare R2, Backblaze B2, Wasabi, ...
    S3_ENDPOINT_URL: Optional[str] = None
    # auto | path | virtual (MinIO usually needs path)
    S3_ADDRESSING_STYLE: str = "auto"
    # Comma-separated buckets requests may read; empty = any bucket the
    # credentials can read.
    S3_BUCKETS: Optional[str] = None
    # Most objects one request imports.
    S3_MAX_OBJECTS: int = 1000

    # ========================= Background jobs =========================
    # Requests with background=true are queued in Postgres (the jobs table)
    # and run by worker threads; a restart resumes them.
    # Threads of this process that run jobs; 0 = this process runs none
    # (another process does).
    JOB_WORKERS: int = 2
    # Seconds between looks at the queue when idle (new jobs of this process
    # start at once).
    JOB_POLL_SECONDS: float = 2
    # A running job whose worker sent no heartbeat for this long is taken as
    # dead (the server restarted or crashed): queued again, or failed.
    JOB_STALE_SECONDS: float = 120
    # Runs a job gets before an interrupted job is failed instead of queued again.
    JOB_MAX_ATTEMPTS: int = 3
    # Finished jobs are deleted after this many days.
    JOB_RETENTION_DAYS: float = 14

    # ========================= Retrieval Config =========================
    # Postgres text search configuration for new projects' keyword index
    # (stemming and stop words): arabic_english (Arabic and English words each
    # stemmed in their language: Arabic, English or mixed documents), english,
    # arabic, french, ..., or simple (no stemming, any language). A project can
    # set its own.
    TEXT_SEARCH_LANGUAGE: str = "arabic_english"
    # Compact keyword index: keeps keyword search fast in large projects. A
    # project's new chunks are merged into it, in the background, by the
    # processes that run jobs, once this many are waiting; until then they are
    # searched directly (about 25 ms per 1,000). 0 = don't use it.
    KEYWORD_INDEX_MERGE_CHUNKS: int = 2000

    # OCR of images and scanned PDF pages (uv sync --extra ocr, plus tesseract):
    # tesseract language codes joined by '+', e.g. "eng+ara".
    OCR_LANGUAGES: str = "eng"

    # Remove PDF running headers and footers (lines repeated at the top or
    # bottom of the pages, page numbers) so they do not end up in chunks.
    PDF_REMOVE_HEADERS_FOOTERS: bool = True

    # Main text extractor (a project, and each upload, can override it):
    # native = Pagelore's own loaders; docling = Docling (layout analysis,
    # reading order, table structure, OCR; no LLM) for every file type it
    # reads, the native loaders for the rest. Types only Docling reads
    # (.xbrl, .numbers, .ical, ...) use it whenever it is installed. Needs
    # uv sync --extra docling (PyTorch; models downloaded on first use).
    DOCUMENT_EXTRACTOR: str = "native"
    # Comma-separated extensions sent to Docling when it is the extractor
    # (e.g. "pdf,docx,pptx"); empty = every type it reads.
    DOCLING_EXTENSIONS: Optional[str] = None
    # When Docling fails (or is not installed), extract with the native loader.
    DOCLING_FALLBACK: bool = True
    # OCR of scanned pages and images, and table structure recognition.
    DOCLING_OCR: bool = True
    DOCLING_TABLE_STRUCTURE: bool = True
    # Seconds per document (empty = no limit); a timed-out PDF keeps the
    # pages converted so far.
    DOCLING_TIMEOUT: Optional[float] = None
    # cpu | cuda | mps | xpu | auto (empty = auto), and a folder of
    # pre-downloaded models (empty = downloaded from Hugging Face on first use).
    DOCLING_DEVICE: Optional[str] = None
    DOCLING_ARTIFACTS_PATH: Optional[str] = None

    # Audio / video transcription.
    # LOCAL: faster-whisper (uv sync --extra audio); OPENAI: any
    # OpenAI-compatible /audio/transcriptions endpoint.
    TRANSCRIPTION_PROVIDER: str = "LOCAL"
    # LOCAL: tiny | base | small | medium | large-v3 | turbo (downloaded on
    # first use); OPENAI: whisper-1 by default.
    TRANSCRIPTION_MODEL: Optional[str] = None
    TRANSCRIPTION_URL: Optional[str] = None
    TRANSCRIPTION_API_KEY: Optional[str] = None
    TRANSCRIPTION_DEVICE: Optional[str] = None            # LOCAL: cpu | cuda | auto

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        # `KEY=` in .env means "use the default", not an empty string.
        env_ignore_empty=True,
    )


def get_settings() -> Settings:
    return Settings()
