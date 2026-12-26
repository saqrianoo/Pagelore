<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
  <img src="assets/logo.svg" alt="Pagelore" width="360">
</picture>

### The open-source retrieval layer for any AI app

Turn files, web pages, S3 buckets and raw text into searchable,
citation-ready knowledge, using the vector database and embedding model
you choose.

<p>
  <a href="https://github.com/saqrianoo/Pagelore/actions/workflows/tests.yml"><img src="https://github.com/saqrianoo/Pagelore/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/saqrianoo/Pagelore/actions/workflows/docker.yml"><img src="https://github.com/saqrianoo/Pagelore/actions/workflows/docker.yml/badge.svg" alt="Docker image"></a>
  <a href="https://saqrianoo.github.io/Pagelore/"><img src="https://img.shields.io/badge/docs-online-6D3FD0" alt="Documentation"></a>
  <img src="https://img.shields.io/badge/python-3.10%20%E2%80%93%203.15-3776AB?logo=python&logoColor=white" alt="Python 3.10 - 3.15">
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/uv-managed-DE5FE9?logo=uv&logoColor=white" alt="uv">
  <img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license">
</p>

<p>
  <a href="#quick-start">Quick start</a> &bull;
  <a href="#features">Features</a> &bull;
  <a href="#why-not-just-use">Why Pagelore</a> &bull;
  <a href="#how-it-works">How it works</a> &bull;
  <a href="#ingestion">Ingestion</a> &bull;
  <a href="#retrieval">Retrieval</a> &bull;
  <a href="#configuration">Configuration</a> &bull;
  <a href="#api-reference">API</a> &bull;
  <a href="https://saqrianoo.github.io/Pagelore/"><b>Documentation</b></a>
</p>

<img src="assets/demo.gif" alt="Pagelore demo: create a project, upload a PDF, ask a question and get passages back with page citations" width="100%">

</div>

---

Pagelore is a RAG backend built on FastAPI. Give it documents of almost any
kind and it extracts the text, chunks it the way you choose, embeds the
chunks and indexes them in your vector database. Your app sends a question
and gets back the most relevant passages, each with a ready-made citation
such as `report.pdf, pages 3-4, Refunds > Terms`.

Pagelore is **the semantic layer only: it never uses an LLM to answer
questions** (an optional LLM only helps with internal work). Any chatbot,
agent or AI app can use it for retrieval, with any model, and the embedding
model, vector database and reranker can each be swapped through
configuration.

## Features

<table>
<tr>
<td width="50%" valign="top">

**Ingest anything**
- **24 loaders and 266 file extensions:** PDF, Office, OpenDocument, EPUB,
  HTML, spreadsheets, CSV, JSON, SQLite, notebooks, mail, about 60
  programming languages, plus OCR for images and transcription for audio and
  video
- **Docling** as an optional main extractor: layout analysis, reading
  order, table structure and OCR, chosen per server, project or upload
- ZIP and TAR archives are expanded, with one document per file inside
- Text and JSON can be sent in the request body
- Web pages: one URL or a **whole site**, following links and sitemaps
  while obeying robots.txt
- **S3** and S3-compatible storage (MinIO, R2, B2, Wasabi, ...)
- **Sync** re-reads web and S3 sources and re-indexes only what changed

</td>
<td width="50%" valign="top">

**Retrieve precisely**
- **Vector**, **keyword (BM25)** and **hybrid** search (RRF or
  relative-score fusion)
- **13 rerankers**, from local cross-encoders to Cohere, Voyage, Jina,
  Bedrock, Vertex AI and any `/rerank` server
- **Small-to-big:** search small, precise chunks and return the larger
  parent passage around them
- Citations with page, slide, sheet, section and timestamp locations
- Neighbouring chunks for context, MMR diversity, de-duplication and a
  per-document cap
- **Metadata filters** (`$eq`, `$in`, `$gte`, `$or`, ...), plus filters on
  source, file type, date and page. Emails, Slack threads and tickets are
  filtered by sender, channel, status and date with nothing to set up
- **Query transformations:** an LLM rewrites follow-ups, adds phrasings,
  hypothetical answers (HyDE), sub-questions or synonyms, and the result
  lists are fused
- **Knowledge graph (graph RAG):** entities and relations extracted by an
  LLM, GLiNER or rules; a Personalized PageRank walk finds chunks the
  query never names
- Search across several projects at once
- **MCP server** at `/mcp`: AI agents (Claude, Cursor, VS Code, ...) search
  and add documents as tools, with the same API keys and permissions
- **Evaluation:** generate test questions and compare search settings on
  your own data (hit rate, MRR, nDCG, recall, precision, latency)

</td>
</tr>
<tr>
<td valign="top">

**Bring your own stack**
- **9 vector databases:** Qdrant, Chroma, Pinecone, Weaviate, Milvus,
  pgvector, FAISS, LanceDB and Elasticsearch
- **18 embedding providers:** sentence-transformers, FastEmbed, Ollama,
  OpenAI, Azure, Cohere, Voyage, Gemini, Mistral, Jina, Hugging Face,
  Bedrock, OpenRouter, LocalAI, LM Studio, Lemonade, LiteLLM, and any
  OpenAI-compatible server
- **An optional LLM** for internal work, from 25 providers: OpenAI,
  Anthropic, Gemini, Mistral, Cohere, Bedrock, Ollama, vLLM, llama.cpp,
  Groq, DeepSeek, OpenRouter, ... and any OpenAI-compatible server. It
  writes **contextual chunks** and evaluation questions
- **12 chunking strategies**, including semantic, code-aware, Markdown,
  table and JSON

</td>
<td valign="top">

**Built to run in production**
- Postgres is the source of truth for projects, documents and chunks, with
  Alembic migrations that are safe when several replicas start together
- **Versioning:** a document re-sent under the same key replaces the old
  version, and the old version is deleted completely
- **Stale detection and reindexing** after you change the vector DB or the
  embedding model
- **API keys** with `read`, `write` and `admin` scopes, optionally limited
  to some projects or bound to one user, with expiry and revocation
- **Document permissions:** per-document access lists of users and groups,
  stored access groups for sync jobs, and searches that only see what the
  user may see
- Protection against server-side request forgery (SSRF) for URL imports,
  and S3 credentials kept on the server
- **Observability:** Prometheus metrics (latency per search stage, job
  queue depth, failures by loader, ...), JSON logs with request ids,
  optional OpenTelemetry tracing, and a Compose profile with Grafana
  dashboards for every part, Loki and Tempo
- Docker Compose setup, Python 3.10 to 3.15, and a test suite that runs
  offline

</td>
</tr>
</table>

## Why not just use…?

| | Pagelore | LangChain / LlamaIndex (DIY) | LightRAG | Microsoft GraphRAG | R2R |
|---|---|---|---|---|---|
| **What you get** | A running retrieval service: REST API, MCP server, jobs, API keys | Libraries; you build and run the service yourself | A graph RAG server with a web UI | An indexing pipeline and query library / CLI | A RAG service with a REST API |
| **What a query returns** | Ranked passages with citations (file, page, section); your LLM writes the answer | Whatever you build | A generated answer, or the retrieved context | A generated answer | Search results, or a generated answer |
| **Graph approach** | Entity graph walked with Personalized PageRank (HippoRAG); results are still cited chunks | Graph modules you assemble | Entities and relations, searched at a local and a global level | Entity communities with LLM-written summaries; local and global search | LLM-extracted entities and relations |
| **LLM needed to build the index** | No: graph entities can come from GLiNER or rules; an LLM is optional | Depends on what you build | Yes | Yes, and indexing is LLM-heavy | For the knowledge graph |
| **Vector store** | Any of 9 (Qdrant, pgvector, Chroma, Pinecone, Weaviate, Milvus, FAISS, LanceDB, Elasticsearch) | Any | Several storage backends | LanceDB or Azure AI Search, among others | Postgres + pgvector |

In short: pick **Pagelore** when you want a self-hosted retrieval backend
that any model, agent or chatbot can call, with citations, permissions,
evaluation on your own data and a graph that does not need an LLM to build. Pick **Microsoft
GraphRAG** for corpus-wide "summarize everything" questions, where its
community summaries shine and the indexing cost is worth it. Pick
**LightRAG** or **R2R** if you want the service to write the answers too.
Pick **LangChain** or **LlamaIndex** when you need a custom pipeline more
than a ready service. Comparison as of December 2026;
[corrections are welcome](https://github.com/saqrianoo/Pagelore/issues).

## How it works

```mermaid
flowchart LR
    subgraph Sources
        A["Uploads<br/>(ZIP / TAR)"]
        B["Text and JSON"]
        C["Web pages<br/>and sitemaps"]
        D["S3 / MinIO / R2"]
    end

    Sources --> L["Loaders<br/>24 loaders, OCR, transcription"]
    L --> CH["Chunkers<br/>12 strategies"]
    CH --> EM["Embedding provider"]
    EM --> VDB[("Vector DB")]
    CH --> PG[("Postgres<br/>documents, chunks,<br/>metadata, BM25 index")]

    Q(["Query"]) --> R["Retrieval<br/>vector / keyword / hybrid"]
    VDB --> R
    PG --> R
    R --> RR["Reranker<br/>(optional)"]
    RR --> OUT(["Passages + citations<br/>for your LLM or app"])
```

1. **Ingest:** each source becomes a *document* in a *project*. Its text is
   extracted together with its structure (pages, slides, sections,
   timestamps, table rows).
2. **Chunk:** the text is split with the strategy you pick, and every chunk
   keeps its location. Optionally, consecutive chunks are also grouped into
   larger *parents*.
3. **Index:** chunks are embedded and written to the vector DB. Postgres
   stores the chunk text, your metadata and a full-text (BM25) index.
4. **Retrieve:** a query is matched by meaning, by keywords or by both. The
   candidates are filtered, collapsed into their parents (if any) and
   optionally reranked, and the best are returned with citations. Chunk text always comes from Postgres, so the
   results match the stored documents.

## Quick start

**Requirements:** Python 3.10 or newer (3.12 is the default),
[uv](https://docs.astral.sh/uv/) and Docker (for Postgres and Qdrant).

**1. Set up the env files first.** Copy the examples, then edit them. Every
option is documented in its file.

```bash
git clone https://github.com/saqrianoo/Pagelore.git && cd Pagelore

cp src/.env.example src/.env                                     # the app (./run.sh)
cp docker/env/.env.example.postgres docker/env/.env.postgres     # Postgres and pgAdmin
cp docker/env/.env.example.app docker/env/.env.app               # the app in Docker (./run.sh docker)
```

| File | Set at least |
|---|---|
| `src/.env` | `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` (and `EMBEDDING_URL` or `EMBEDDING_API_KEY` if your provider needs one), `VECTOR_DB_BACKEND` / `VECTOR_DB_URL`, and `POSTGRES_*` |
| `docker/env/.env.postgres` | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and the pgAdmin login |
| `docker/env/.env.app` | The same settings as `src/.env`, for the API container (hosts are the service names: `postgres`, `qdrant`) |

The Postgres credentials must match: `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`
and `POSTGRES_MAIN_DATABASE` in `src/.env` and `docker/env/.env.app` are the
`POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` of
`docker/env/.env.postgres`. In `src/.env`, `POSTGRES_PORT` is the host port:
5432, or `POSTGRES_HOST_PORT` if you set it in `docker/.env`. Postgres takes
its credentials only when it first creates its data volume, so set them before
the first start. If you skip this step, `run.sh` copies any missing file from
its example and runs with the example values.

**2. Run it:**

```bash
# Install, start Postgres and Qdrant, create the tables and run the API
./run.sh --extras sentence-transformers
```

After that, `./run.sh` alone starts everything again. `--extras` takes the
extras for your embedding provider / vector DB (see `pyproject.toml`, e.g.
`--extras ollama,ocr`) and installs only those.

| Command | What it does |
|---|---|
| `./run.sh` | Postgres + Qdrant in Docker, migrations, then the API with uv (auto reload) |
| `./run.sh docker` | Everything in Docker (see [below](#run-everything-in-docker)) |
| `./run.sh stop` | Stop the Docker services; their data is kept |
| `./run.sh --help` | All options: `--no-db`, `--no-migrate`, `--no-reload`, `--host`, `--port` |

<details>
<summary>Or step by step</summary>

```bash
# 1. Install, with the extras for your embedding provider / vector DB (see pyproject.toml)
uv sync --extra sentence-transformers

# 2. Configure: every option is documented in the file
cp src/.env.example src/.env

# 3. Start Postgres and Qdrant
cp docker/env/.env.example.postgres docker/env/.env.postgres
docker compose -f docker/docker-compose.yml up -d postgres qdrant

# 4. Create the tables
cd src/models/db_schemes/pagelore
cp alembic.ini.example alembic.ini
# in alembic.ini: sqlalchemy.url = postgresql+psycopg://admin:admin@localhost:5432/pagelore
uv run alembic upgrade head
cd ../../../..

# 5. Run the API
cd src && uv run uvicorn main:app --reload
```

</details>

The interactive API docs are at **http://localhost:8000/docs**.

### The whole flow in four requests

```bash
# Create a project (it gets its own vector collection)
curl -X POST localhost:8000/api/v1/projects -H 'Content-Type: application/json' \
     -d '{"project_name": "handbook"}'

# Add documents: files, a website, or text
curl -X POST localhost:8000/api/v1/projects/1/documents -F files=@handbook.pdf
curl -X POST localhost:8000/api/v1/projects/1/documents/url -H 'Content-Type: application/json' \
     -d '{"urls": ["https://docs.example.com/"], "max_depth": 2}'

# Ask
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "How many vacation days do I get?", "mode": "hybrid", "top_k": 3}'
```

```jsonc
{
  "query": "How many vacation days do I get?",
  "mode": "hybrid",
  "results": [
    {
      "rank": 1,
      "score": 0.0163,
      "file_name": "handbook.pdf",
      "text": "Full-time employees receive 25 days of paid vacation per year...",
      "citation": "handbook.pdf, page 12, Benefits > Vacation",
      "metadata": {"page_start": 12, "page_end": 12, "page_unit": "page",
                   "titles": ["Benefits", "Vacation"]},
      "vector_rank": 1, "keyword_rank": 2
      // ids, chunk_index, ...
    }
  ],
  "documents": [{"document_id": 1, "file_name": "handbook.pdf", "hits": 2, "best_score": 0.0163, "version": 1}],
  "stats": {"candidates": 40, "duplicate": 1, "took_ms": 38.4},
  "warnings": []
}
```

Pass the `text` and `citation` of each result to your LLM. The rest of this
page covers every option.

### Run everything in Docker

```bash
./run.sh docker
```

or by hand:

```bash
cp docker/env/.env.example.postgres docker/env/.env.postgres
cp docker/env/.env.example.app docker/env/.env.app
docker compose -f docker/docker-compose.yml up -d --build
```

Or skip the build and run the published image (`linux/amd64` and
`linux/arm64`):

```bash
export PAGELORE_IMAGE=ghcr.io/saqrianoo/pagelore:latest   # or :latest-slim, without PyTorch
docker compose -f docker/docker-compose.yml pull fastapi
docker compose -f docker/docker-compose.yml up -d --no-build
```

`latest` has sentence-transformers and FastEmbed for local models;
`latest-slim` has only FastEmbed and is much smaller. Both have the hosted
provider clients. Releases are tagged `0.2.0`, `0.2`, ..., and `edge`
follows `main`. See
[Run with Docker](https://saqrianoo.github.io/Pagelore/getting-started/docker/#use-the-published-image).

| Service | Address | |
|---|---|---|
| Pagelore API | http://localhost:8000/docs | Runs `alembic upgrade head` on start |
| PostgreSQL 18 + pgvector | `localhost:5432` | Metadata DB (and the vector DB if `VECTOR_DB_BACKEND=PGVECTOR`) |
| Qdrant | http://localhost:6333 | Default vector DB |
| pgAdmin | http://localhost:8080 | Server: host `postgres`, port `5432` |

Add `--profile observability` for Prometheus, Grafana, Loki, Tempo and
Alloy (see [Observability](#observability)).

These build options can be set in the shell or in `docker/.env`:

```bash
PAGELORE_EXTRAS=fastembed,ollama,ocr,s3     # optional dependencies, or "all"
SYSTEM_PACKAGES="tesseract-ocr libreoffice-core"
PYTHON_VERSION=3.13                         # 3.10 or newer
APP_PORT=8000  POSTGRES_HOST_PORT=5433  QDRANT_HOST_PORT=6333  PGADMIN_HOST_PORT=8080
```

On Linux, and so in the image, torch is installed as the CPU build. For a
GPU, serve the model with Ollama, Text Embeddings Inference (TEI) or vLLM
instead; `host.docker.internal` reaches servers running on the host.

## Ingestion

Every document belongs to a **project**. A project has its own vector
collection and can set its own default chunking and keyword-search
language.

```bash
curl -X POST localhost:8000/api/v1/projects -H 'Content-Type: application/json' \
     -d '{"project_name": "handbook", "chunking": {"strategy": "recursive", "chunk_size": 800}}'

curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@report.pdf -F files=@sales.xlsx -F files=@notes.zip \
     -F chunk_overlap=100            # chunking options override the project's
```

Every file gets its own result (`indexed`, `duplicate`, `skipped`,
`unsupported`, `rejected` or `failed`) with a reason. One bad file never
fails the rest. Send `background=true` to return at once with a `job_id`,
then poll `GET /api/v1/projects/{id}/jobs/{job_id}`. Jobs live in Postgres,
so a restart resumes them instead of losing them.

Each vector's payload holds `chunk_id`, `document_id`, `file_name` and
`chunk_index`. When the format has a location, it also holds it:
`page_start` and `page_end` with a `page_unit` (page, slide, sheet,
chapter, message, cell, ...), section `titles`, `start_time`/`end_time` for
transcripts, and `row_start`/`row_end` for tables.

### File types

These work out of the box:

- **Documents:** PDF, Word (.docx), RTF, OpenDocument (.odt/.odp/.ods), PowerPoint (.pptx), EPUB, HTML.
- **Text:** plain text, Markdown/MDX, reStructuredText, LaTeX, YAML/TOML/INI, XML, logs, subtitles (.srt/.vtt), and source code in about 60 languages.
- **Structured data:** Excel (.xlsx/.xls), CSV/TSV, JSON/JSON Lines, SQLite databases, Jupyter notebooks.
- **Mail:** .eml and .mbox.
- **Exports:** Slack (ZIP), Jira and Linear (CSV), and Jira, Linear and GitHub issues (JSON). Each conversation or ticket becomes its own document, with its sender, channel, status and dates to filter on ([docs](docs/ingestion/records.md)).
- **Archives:** ZIP and TAR. Each file inside becomes its own document.

PDF running headers, footers and page numbers are removed before chunking,
so they do not end up inside chunks. These are lines repeated at the top or
bottom of at least 30% of the pages. The document's
`document_metadata.headers_footers_removed` shows what was removed. Set
`PDF_REMOVE_HEADERS_FOOTERS=false` to keep them.

These need something extra:

| Type | Needs |
|---|---|
| Images, scanned PDFs (OCR) | `--extra ocr` and the `tesseract` program (`OCR_LANGUAGES`) |
| Legacy .doc / .ppt / .key / .pages ... | LibreOffice (`soffice`) |
| Parquet, Feather/Arrow, ORC | `--extra parquet` |
| Outlook .msg | `--extra outlook` (extract-msg is GPL-3.0) |
| Audio and video | `--extra audio` (local Whisper, not on Python 3.15 yet) or `TRANSCRIPTION_PROVIDER=OPENAI` |

Files with an unknown extension are sniffed and read as text if they are
text. `GET /api/v1/data/file-types` lists every type and whether it is
usable on this server.

### Docling as the extractor

[Docling](https://github.com/docling-project/docling) (MIT, by IBM
Research) can replace the built-in loaders for the formats it reads. It
analyses each page's layout, puts the text in reading order, rebuilds
tables (including tables in PDFs) and runs OCR on scans and images. It
returns Markdown. It runs inside Pagelore and uses no LLM and no API key.

```bash
uv sync --extra docling              # PyTorch + Docling's models (~0.5 GB, downloaded on first use)
DOCUMENT_EXTRACTOR=docling           # the server default (src/.env)
```

The extractor can also be set per project or per upload, like any other
chunking option:

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents -F files=@report.pdf -F extractor=docling
curl -X POST localhost:8000/api/v1/projects -H 'Content-Type: application/json' \
     -d '{"project_name": "contracts", "chunking": {"extractor": "docling"}}'
```

- **What it reads:** PDF, images, Word, PowerPoint, Excel/CSV,
  OpenDocument, HTML, Markdown, AsciiDoc, LaTeX, EPUB, e-mail and more
  (`DOCLING_EXTENSIONS` limits the list). Plain text, JSON, XML, archives,
  audio/video and subtitles keep their native loaders. Formats only Docling
  reads (XBRL, JATS `.nxml`, Box notes, ...) use it whenever it is installed.
- **Sections:** one per page of a PDF or image and per slide, so citations
  keep their page numbers. Word, HTML and similar files give one Markdown
  section. Spreadsheet tables become table sections, as with the native loader.
- **Fallback:** if Docling fails on a file, or is not installed, the native
  loader reads it, and `document_metadata.docling_error` says why. Set
  `DOCLING_FALLBACK=false` to fail the file instead.
- **Switching extractors:** `document_metadata.extractor` records which one
  read each file. Re-chunking a document with another extractor extracts the
  kept original again (`FILE_KEEP_ORIGINALS`).
- **Speed:** Word, HTML, Markdown, spreadsheets and slides convert in well
  under a second. PDFs and images run the layout models: a few seconds per
  document on a laptop CPU, faster on a GPU (`DOCLING_DEVICE=cuda|mps`).
  Conversions run one at a time. The first PDF also downloads the models.
- **Offline:** download the models once
  (`uv run docling-tools models download -o ./docling-models`) and point
  `DOCLING_ARTIFACTS_PATH` at that folder.
- **Options:** `DOCLING_OCR`, `DOCLING_TABLE_STRUCTURE`, `DOCLING_TIMEOUT`
  (seconds per document) and `DOCLING_DEVICE`.
- **Is it better for my files?** Measure it:
  [Native or Docling?](#native-or-docling) compares the two on your documents.

### Chunking strategies

`auto` (the default) picks a strategy from the file type: `table` for
spreadsheets, CSV and SQLite, `json` for JSON, `code` for source files,
`markdown` for Markdown, HTML and Word, `page` for slides, and `recursive`
otherwise. You can also choose a strategy yourself:

| Strategy | What it does |
|---|---|
| `fixed` | Fixed-size windows with overlap |
| `token` | Fixed-size windows of tokens (tiktoken) |
| `recursive` | Paragraphs, then sentences, lines and words, merged up to the size, so wrapped PDF text is cut at sentence ends. Custom separators are supported. |
| `sentence` / `paragraph` | Whole sentences or paragraphs, merged up to the size |
| `page` | One chunk per page, slide, sheet, chapter or message |
| `markdown` | Heading sections, keeping the heading path |
| `code` | Splits at the class and function boundaries of the language |
| `semantic` | Starts a new chunk where the meaning shifts (embedding distance) |
| `table` | Groups rows and repeats the header (`csv`, `markdown` or `key_value` rows) |
| `json` | Splits into smaller valid JSON objects, keeping each value's path |

Every strategy takes `chunk_size` and `chunk_overlap`. Sizes are measured in
`chars` or `tokens`. With `contextual_header`, each chunk is embedded with a
file/page/section line in front of it (the stored text stays as it is).
Defaults come from `src/.env.example`, then from the project's `chunking`,
then from the request.

With `llm_context` (**contextual retrieval**), the configured
[LLM](#llm-optional) writes one to three sentences for each chunk that place
it in its document, for example "From ACME's 2024 annual report, the Q3
revenue section". The context is embedded and keyword-indexed with the
chunk. A chunk that never names its subject ("Revenue grew 4%") can then be
found by that subject. The stored text stays clean, and
`GET .../documents/{doc}/chunks` returns the context as `chunk_context`.

Contextual retrieval needs `LLM_PROVIDER` and costs one LLM call per chunk.
Several calls run at once (`LLM_CONCURRENCY`), and re-processing a document
reuses the contexts of chunks whose text has not changed. Long documents
are sent as their start plus the part around each chunk, capped at
`LLM_CONTEXT_MAX_DOCUMENT_CHARS`. The excerpt sits in a cached system
prompt, so neighbouring chunks are cheaper on providers with prompt caching
(Anthropic is cached explicitly; OpenAI and Gemini cache automatically). If
the LLM fails, nothing is indexed with contexts missing: a document that was
already indexed keeps its previous index (with the error noted), and a new
one is marked failed. Use [evaluation](#evaluation) to check that it helps
on your data.

To try options without storing anything, use `POST /api/v1/data/preview` for
a file, or `POST .../documents/{doc}/preview` for a stored document.

With `parent_chunk_size`, consecutive chunks are also grouped into
**parent chunks** of up to that size (in the same `chunk_length_unit`) for
[small-to-big retrieval](#small-to-big-retrieval). It must be larger than
`chunk_size`, and `0` turns parents off. The chunks themselves don't change:
they are still embedded and searched.

### Text, web pages and S3

```bash
# Text and JSON: each item becomes a document
curl -X POST localhost:8000/api/v1/projects/1/documents/text -H 'Content-Type: application/json' \
     -d '{"metadata": {"origin": "crm"},
          "items": [{"text": "# FAQ\n...", "format": "markdown", "external_id": "faq"},
                    {"json": {"sku": "A1", "price": 9.5}, "file_name": "a1"}]}'

# A whole site: links up to 3 clicks away and its sitemaps, at most 200 pages
curl -X POST localhost:8000/api/v1/projects/1/documents/url -H 'Content-Type: application/json' \
     -d '{"urls": ["https://docs.example.com/"], "max_depth": 3, "use_sitemaps": true,
          "max_pages": 200, "include": ["/guide/*"], "background": true}'

# S3 (or MinIO, R2, ...): every PDF under a prefix
curl -X POST localhost:8000/api/v1/projects/1/documents/s3 -H 'Content-Type: application/json' \
     -d '{"bucket": "contracts", "prefix": "2025/", "include": ["*.pdf"]}'

# Later: re-read them all, re-index what changed, delete what is gone
curl -X POST localhost:8000/api/v1/projects/1/sync -H 'Content-Type: application/json' \
     -d '{"delete_missing": true}'
```

- **Web pages** can be HTML or any supported file type (PDF, DOCX, ...). A
  URL can also be an XML sitemap, whose pages are imported.
  - **Crawling:** links are followed on the same host by default
    (`same_domain`), and `include`/`exclude` globs narrow the crawl.
    robots.txt and robots meta tags are obeyed (`respect_robots_txt`), and
    requests are spaced by `URL_CRAWL_DELAY_MS` or the site's Crawl-delay.
  - **Unchanged pages:** a page fetched before is requested with its ETag /
    Last-Modified, and a `304` answer gives `unchanged`.
  - **Safety:** URLs that resolve to private, loopback or link-local
    addresses are refused (403), including after a redirect, and the server
    connects only to the address it checked. Set
    `URL_ALLOW_PRIVATE_NETWORKS=true` only if API users are trusted.
- **S3** needs `uv sync --extra s3`.
  - **Credentials** come only from the server's `S3_*` settings (or boto3's
    default chain), never from requests.
  - **Allowed buckets:** `S3_BUCKETS` limits the buckets requests may read
    (403 otherwise).
  - **Unchanged objects:** an object whose ETag has not changed since its
    import is `unchanged` and is not downloaded again.
- **Sync** re-reads the project's web and S3 documents (or only
  `document_ids`). Changed ones become a new version, chunked like the
  version they replace. Gone ones (HTTP 404/410, no such key) are
  `missing`, or `deleted` with `delete_missing`.

Every source takes `metadata`, `on_conflict`, `chunking`, `process` and
`background`. Each answers like an upload, plus `stats` (pages fetched,
skipped by robots.txt, ...) and `warnings`.

### Metadata and versions

Every document can carry your own metadata: a JSON object of strings,
numbers, booleans, nulls and lists of those (at most 64 keys and 16 KB).
Uploads take it as a form field; the other sources take it in the JSON body.

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@policy.pdf -F metadata='{"team": "hr", "year": 2025, "tags": ["policy"]}'

# Merge into it (null removes a key; "replace_metadata": true replaces it)
curl -X PATCH localhost:8000/api/v1/projects/1/documents/7 -H 'Content-Type: application/json' \
     -d '{"metadata": {"year": 2026, "tags": null}}'
```

You can filter on metadata when listing documents (`?metadata=<JSON>`) or
when retrieving (`filters.metadata`). A filter is a MongoDB-style object. A
bare value means "equal" (or "contains", for a list field). The operators
are `$eq`, `$ne`, `$in`, `$nin`, `$gt`, `$gte`, `$lt`, `$lte`, `$exists`,
`$and`, `$or` and `$not`:

```json
{"team": "hr", "year": {"$gte": 2024}, "$or": [{"tags": "policy"}, {"draft": {"$exists": false}}]}
```

Each document has an `external_id`, which is its key in the project. It is
the file name for uploads, the URL for web pages and `s3://bucket/key` for
S3 objects, unless you set your own. When you send a document whose
`external_id` the project already has:

- **Same content:** the result is `duplicate` and nothing changes.
- **Other content:** it becomes a new `version`. Once the new version is
  indexed, the older versions are deleted completely (rows, chunks, vectors
  and files). If indexing fails, the old version stays. A new version sent
  without metadata keeps the old version's metadata.

`on_conflict` changes this behaviour:
- `new_version` is the default.
- `skip` keeps the old version, and the result is `skipped`.
- `keep_both` keeps both versions.

### Changing the vector DB or the embedding model

Each collection is bound to the model that created it. Each indexed document
records which vector DB backend, model and collection instance it went into.
After you change `VECTOR_DB_BACKEND`, its URL or `EMBEDDING_*`, documents
still marked `indexed` show `"stale": true`. List them with `?stale=true`.

`GET /projects/{id}/index` tells you whether anything needs doing:

- `problem`:
  - `missing`: there is no collection in this vector DB.
  - `model_mismatch`: the collection was made by another model.
  - `unregistered` or `external_vectors`: the collection was not made by
    Pagelore.
- `documents`: counts of `indexed`, `stale`, `failed`, `pending` and
  `processing`.
- `needs_reindex`: whether a reindex is needed.

`POST /projects/{id}/reindex` fixes it:
1. If the model doesn't match, it recreates the collection; if the
   collection is missing, it creates it.
2. It re-embeds the stale and failed documents. Each document keeps its
   earlier chunking unless you send `chunking`.

```bash
curl -X POST localhost:8000/api/v1/projects/1/reindex \
  -H 'Content-Type: application/json' -d '{"background": true}'
```

Other options:

- `all`: re-chunk every document, not only the stale and failed ones.
- `reload`: re-extract each file from the kept copy.
- `force`: also take documents stuck in `processing`.
- `recreate_shared`: required to recreate a collection that other projects
  also use. Their documents then show as stale until they are re-indexed too.

## Retrieval

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "top_k": 5, "neighbors": 1}'
```

Each result has:
- the chunk `text` (or its parent's, see
  [Small-to-big retrieval](#small-to-big-retrieval)), its `score` and
  `rank`, and its ids;
- the location `metadata`;
- a `citation` such as `report.pdf, pages 3-4, Refunds > Terms`.

The response also has:
- `documents`: the matched documents, with their hit count, best score,
  metadata, source, `external_id` and `version`;
- `stats`: the candidates fetched and why some were dropped;
- `warnings`: for example, documents that are stale or still being indexed.

| Option | |
|---|---|
| `mode` | `vector` (default), `keyword` or `hybrid`; see [Hybrid search](#hybrid-search) |
| `query` or `vector` | Text embedded with the collection's model, or a vector from that same model. The keyword and hybrid modes need `query`; hybrid also takes `vector` instead of embedding the query. |
| `top_k` | Results to return (1-100, default 5) |
| `score_threshold` | Drop results scoring below it (the scale depends on the mode) |
| `filters` | `metadata` (see [Metadata and versions](#metadata-and-versions)), `sources` (`upload`, `text`, `url`, `s3`), `external_ids`, `folder` (the documents whose `external_id` is a path below it), `document_ids`, `exclude_document_ids`, `file_extensions`, `created_after` / `created_before` (upload time), `page_from` / `page_to` (chunks without page numbers are left out) |
| `neighbors` | Add `context`: each result with this many chunks before and after it, merged without repeating overlaps (0-10) |
| `diversity` | 0 ranks by score only. Higher values trade relevance for variety (maximal marginal relevance, 0-1). |
| `max_per_document` | At most this many results from one document |
| `dedupe` | Drop results whose text repeats a better one (default on) |
| `return_parents` | Return the parent chunk of each match, for documents chunked with `parent_chunk_size` (default on) |
| `candidates` | How many records to fetch from each list (vector DB, keyword index) before filtering (default: derived from the other options, at most 500) |
| `rerank`, `rerank_candidates`, `rerank_threshold`, `rerank_neighbors` | Rescore the best candidates with the reranker; see [Reranking](#reranking) |
| `query_transform` | Have the LLM write better queries first (`rewrite`, `multi_query`, `hyde`, `decompose`, `step_back`, `expand`); see [Query transformations](#query-transformations) |
| `graph` | Fuse in a knowledge graph ranking (`{}` for the defaults); see [Knowledge graph](#knowledge-graph) |
| `user` | Search only what this user may see: `{"id": ..., "groups": [...]}`; see [Document permissions](#document-permissions) |

The [API reference](https://saqrianoo.github.io/Pagelore/reference/api/retrieval/) lists every option
with its allowed values and default, and more (`alpha`, `fusion`, `rrf_k`,
`keyword_match`, ...).

`POST /api/v1/retrieve` takes the same options plus `project_ids`, and ranks
the results from several projects together. A project whose index does not
match the configured vector DB or embedding model returns 409 with the
reason. Fix it with `POST /projects/{id}/reindex`.

### Small-to-big retrieval

Small chunks match precisely, but they are often too short to answer from.
Large chunks have the context, but their embeddings blur several topics
together. Small-to-big keeps both: documents chunked with
`parent_chunk_size` are searched by their small chunks, and each match
returns its parent.

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@handbook.pdf -F chunk_size=300 -F parent_chunk_size=1500
```

- **Building parents:** a parent is a run of consecutive chunks, up to
  `parent_chunk_size`. Once it is at least half full, a parent also ends
  where the section (headings, titles) changes. It always ends at a new
  sheet or table, and a chunk larger than the size is a parent of its own.
  The parent text is the document text from its first chunk to its last,
  with overlaps kept once. Re-rendered chunks (tables, JSON) are joined
  with blank lines. Parent `metadata` combines the chunks' locations (the
  page, row and time ranges, titles, shared headings) and adds
  `chunk_start` / `chunk_end`, the chunk range it covers.
- **Searching:** the chunks are scored as usual and `score_threshold` is
  applied to their scores. Chunks of the same parent then become one
  result, scored by its best chunk. After that, `dedupe`, the reranker
  (which scores the parent text), `diversity` and `top_k` work on parents.
- **Results:** `text` and `metadata` are the parent's, `parent_id` and
  `parent_index` identify it, and `chunk_id` / `chunk_index` are its best
  chunk. `matches` lists every matching chunk of the parent (id, index,
  score, text, metadata), best first. `stats.parent_merged` counts the
  chunks that were merged into a better one.
- **`neighbors`** extends the parent: `context` runs from `neighbors`
  chunks before its first chunk to `neighbors` after its last.
- **`return_parents: false`** returns the chunks themselves, as without
  parents. Documents chunked before parents were turned on have none, and
  return their chunks.

`GET .../documents/{doc}/parents` lists a document's parents, and the
preview endpoints show them (`parent_count`, `parent_chars`, `parents`).
Set `PARENT_CHUNK_SIZE` for a default, or put `parent_chunk_size` in a
project's `chunking`. A `PARENT_CHUNK_SIZE` that is not larger than a
request's `chunk_size` is ignored for that request; a `parent_chunk_size`
set on the project or the request is an error (422) instead.

### Hybrid search

Embeddings find chunks that mean the same thing in other words, but they are
weak on exact tokens: names, error codes, part numbers and rare terms.
Keyword search is the opposite. Every chunk also gets a Postgres full-text
vector (a `tsvector` with a GIN index, built when the chunk is stored), so
both kinds of search are available:

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "error XK-2041 license server", "mode": "hybrid", "alpha": 0.5}'
```

- **`keyword`** ranks the chunks that contain the query words with
  [BM25](https://en.wikipedia.org/wiki/Okapi_BM25) (k1 1.2, b 0.75). Words
  that are rare in the project weigh more, and repeats in a long chunk weigh
  less. Postgres' own `ts_rank` has no document frequency, so Pagelore
  computes BM25 in SQL from the matching chunks' vectors. Words are stemmed
  and stop words dropped according to the project's language.
  `stats.keyword_terms` shows what was searched. Large projects are scored
  from a compact index, also in Postgres and kept up to date in the
  background: about 0.1 s with 2.1 million chunks.
- **`keyword_match`** chooses how words match:
  - `any` (the default) matches chunks with any query word, best first.
  - `all` uses web search syntax: every word must appear,
    `"quoted phrases"` must appear in order, `-word` excludes a word, and
    `or` gives alternatives.
- **`hybrid`** runs both searches and fuses the two lists:
  - `fusion: "rrf"` (the default) is reciprocal rank fusion. Each list adds
    `weight / (rrf_k + rank)`, where `rrf_k` defaults to 60. It uses ranks
    only, so the score scales don't matter.
  - `fusion: "relative_score"` scales each list's scores to 0-1 and adds
    them with the weights.
  - `alpha` is the vector list's weight, and the keyword list gets
    `1 - alpha`.
  - Each hybrid result reports its `vector_score` / `vector_rank` and
    `keyword_score` / `keyword_rank`. A field is absent when the chunk was
    not in that list.

Filters, `dedupe`, `neighbors` and `max_per_document` work in every mode.
`diversity` uses the embeddings in the vector mode and word overlap in the
others. The keyword index lives in Postgres and always matches the chunks,
so the keyword mode keeps working while the vector index needs a reindex.

A project's `text_search_language` (default `TEXT_SEARCH_LANGUAGE`,
`arabic_english`) picks the stemmer. Set it when you create the project, or `PATCH`
it later, which rebuilds the project's keyword index. Use `simple` for no
stemming, or for languages Postgres has no stemmer for. `GET
/api/v1/data/text-search-languages` lists the choices (arabic_english,
english, arabic, german, french, ... on a standard install). Projects with different
languages can be searched together; each is searched with its own language.

The default, `arabic_english`, stems Arabic words as Arabic and English words
as English, so Arabic, English and mixed documents (and queries) work in one
project. Arabic is normalized before indexing, for documents and queries
alike: harakat and tatweel are removed, أ/إ/آ become ا, final ى becomes ي,
Persian ی/ک become ي/ك, and ة and ه match, so «مدرسه» finds «مَدْرَسَةٌ».

### Reranking

A reranker (cross-encoder) reads the query together with each candidate
chunk and scores how well the chunk answers it. That is slower than
comparing embeddings but more accurate, so it is used on a short list:
retrieval finds the candidates, and the reranker puts them in order.

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "mode": "hybrid", "rerank": true}'
```

Set `RERANKER_PROVIDER` (and usually `RERANKER_MODEL`), then restart. The
provider names are the same as the embedding providers':

| `RERANKER_PROVIDER` | Extra | Default model | Notes |
|---|---|---|---|
| `SENTENCE_TRANSFORMERS` | `sentence-transformers` | `cross-encoder/ms-marco-MiniLM-L6-v2` | Any CrossEncoder (bge-reranker, mxbai-rerank, ...), run locally. `RERANKER_DEVICE`, `RERANKER_MAX_LENGTH`, `RERANKER_TRUST_REMOTE_CODE` |
| `FASTEMBED` | `fastembed` | `Xenova/ms-marco-MiniLM-L-6-v2` | ONNX cross-encoders, no torch |
| `COHERE` | `cohere` | `rerank-v3.5` | `RERANKER_URL` for Cohere on Azure AI Foundry |
| `VOYAGE` | `voyage` | `rerank-2.5` | |
| `JINA` | `jina` | `jina-reranker-v2-base-multilingual` | |
| `BEDROCK` | `bedrock` | `amazon.rerank-v1:0` | AWS credentials and `AWS_REGION`; also `cohere.rerank-v3-5:0` or a full model ARN |
| `GEMINI` | `gemini` | `semantic-ranker-default@latest` | The Vertex AI Ranking API. Uses Application Default Credentials (not an API key) and `GOOGLE_CLOUD_PROJECT` |
| `OPENROUTER` | `rerank-http` | `cohere/rerank-v3.5` | Needs `RERANKER_API_KEY` |
| `HUGGINGFACE` | `rerank-http` | - | A Text Embeddings Inference server or Inference Endpoint at `RERANKER_URL` |
| `OPENAI_COMPATIBLE` | `rerank-http` | - | Any server with a Cohere/Jina-style `POST /rerank`: vLLM, llama.cpp (`--reranking`), Infinity, Together, ... `RERANKER_URL` is required |
| `LOCALAI`, `LEMONADE`, `LITELLM` | `rerank-http` | - | Their rerank endpoints, at their default local URLs unless `RERANKER_URL` is set |

OpenAI, Azure OpenAI, Mistral, Ollama and LM Studio have no rerank API, so
those values are refused at startup, with the alternatives listed. For a
reranker on your own machine, serve one with llama.cpp or LocalAI, or use
`SENTENCE_TRANSFORMERS` / `FASTEMBED`.

Retrieve options:

- **`rerank`**: `true` reranks this request and `false` skips it. When it is
  absent, `RERANK_BY_DEFAULT` decides (off by default). Asking for `rerank`
  with no reranker configured returns 409, and a reranker that fails
  returns 502.
- **`rerank_candidates`**: how many of the best candidates (after filters
  and de-duplication) the reranker scores, from `top_k` to 200. The default
  is `4 x top_k`, at least 20 and at most 100. Candidates outside the pool
  are dropped.
- **`rerank_threshold`**: drop results that the reranker scores below this
  value. The scale is the model's: 0-1 for the hosted APIs, raw logits for
  some local cross-encoders.
- **`rerank_neighbors`**: the reranker reads each candidate with this many
  chunks before and after it (0-10, default 0). This is more accurate on long
  documents, and slower. The results keep their own text.

The default model is small. On a GPU, `Alibaba-NLP/gte-reranker-modernbert-base`
(English) finds clearly more: see [Choosing a
model](docs/retrieval/reranking.md#choosing-a-model) for the setup, quality and
time.

Reranked results carry the reranker's `score`, plus the `retrieval_score`
and `retrieval_rank` they had before reranking. The response names the
`reranker`, and `stats` reports `reranked` and `rerank_ms`. The reranker
reads each text under its document's title (the file name without its
extension). `diversity` still works: MMR then uses the reranker's scores for relevance. A request
with only a `vector` has no text to rerank against, so it is not reranked.
That is an error if `rerank` was `true`, and a warning if reranking came
from `RERANK_BY_DEFAULT`.

`POST /api/v1/rerank` reranks any texts, without a project:

```bash
curl -X POST localhost:8000/api/v1/rerank -H 'Content-Type: application/json' \
     -d '{"query": "refund policy", "documents": ["...", "..."], "top_n": 3}'
```

It returns `[{index, score}]`, best first (`return_documents: true` adds
the text), for up to 1000 documents per request.

### Query transformations

A user's question is often a poor search query: a follow-up ("and how much
is it?"), other words than the documents use, or two questions in one.
With `query_transform`, the [LLM](#llm-optional) writes better queries in
one call; each is searched and the lists are fused with RRF.

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "and how much is it?", "mode": "hybrid",
          "query_transform": {"kinds": ["rewrite", "multi_query"], "variants": 2,
            "history": [{"role": "user", "content": "Tell me about the X200 router"}]}}'
```

| Kind | What the LLM writes |
|---|---|
| `rewrite` | One standalone query, resolving references to the `history`. It replaces the query unless `include_original` is `true` |
| `multi_query` | `variants` other phrasings (default 3, at most 10) |
| `hyde` | `hypothetical_documents` passages that could answer it, searched in the vector index (default 1, at most 5) |
| `decompose` | Up to `max_sub_questions` simple sub-questions (default 4) |
| `step_back` | One more general background question |
| `expand` | Key terms with synonyms, searched in the keyword index |

`fallback: true` searches the query as given when the LLM fails, instead of
returning 502. The response's `query_transform` shows the queries searched
and the tokens used.
See [Query transformations](https://saqrianoo.github.io/Pagelore/retrieval/query-transformations/).

### Knowledge graph

Some answers sit in chunks that share no words with the question. A
project's knowledge graph links them: Pagelore extracts the entities each
chunk names and the relations between them, and at query time a
Personalized PageRank walk from the entities in the query and the best
search results adds the chunks it reaches. Results are still chunks with
citations. The approach follows HippoRAG.

```bash
# Turn it on, build it (a background job), then search with it
curl -X PATCH localhost:8000/api/v1/projects/1 -H 'Content-Type: application/json' \
     -d '{"graph": {"enabled": true, "extractor": "llm"}}'
curl -X POST localhost:8000/api/v1/projects/1/graph/build -H 'Content-Type: application/json' -d '{}'
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "Where did Marie Curie work?", "mode": "hybrid", "graph": {}}'
```

| Extractor | |
|---|---|
| `llm` | Entities, typed relations and descriptions, written by the configured LLM. The best quality; costs tokens |
| `gliner` | Typed entities from a local GLiNER model (the `gliner` extra), linked when they share a sentence. No LLM |
| `rules` | Capitalized names, acronyms, quoted terms and code identifiers, linked when they share a sentence. No model at all |

Re-processed and deleted documents drop their part of the graph at once;
a build only extracts new chunks (`rebuild: true` extracts all again), and
`auto_build` queues one after each ingestion that leaves chunks to extract. `graph` in a retrieve request
takes `weight`, `seed_chunks`, `entity_seeds`, `hops` and `damping`. The
graph can also be browsed: entities, their mentions, neighbourhoods and
relations. See [Knowledge graph](https://saqrianoo.github.io/Pagelore/retrieval/graph/).

## MCP server

Pagelore is also an [MCP](https://modelcontextprotocol.io) server, so AI
agents can search your documents as a tool. It runs inside the API at
`http://localhost:8000/mcp` (Streamable HTTP, stateless), with seven tools:
`list_projects`, `search`, `list_documents`, `read_document`, `add_text`,
`add_urls` and `get_job`.

It follows the same authentication as the REST API. With
`AUTH_ENABLED=false` no key is needed. With it on, requests need an API key
(`Authorization: Bearer <key>` or `X-API-Key`), and each tool runs with that
key's scope, projects and bound user: a `read` key can search but not add
documents, and a key bound to a user only finds what that user may see.

```bash
# Claude Code
claude mcp add --transport http pagelore http://localhost:8000/mcp \
  --header "Authorization: Bearer $PAGELORE_KEY"
```

Cursor, VS Code, Claude Desktop and Python setups, the tools' options and the
`MCP_ALLOWED_HOSTS` setting are in the
[MCP server docs](https://saqrianoo.github.io/Pagelore/mcp/).

## LLM (optional)

Pagelore can use an LLM for its own internal work: writing
[contextual chunks](#chunking-strategies) (`llm_context`) at ingestion and
[evaluation questions](#evaluation). It never uses it to answer questions;
that stays with your app. Without an LLM those features are off and
everything else works as before.

Set `LLM_PROVIDER` (and usually `LLM_MODEL` and `LLM_API_KEY`), then
restart. Check the connection with:

```bash
curl -X POST localhost:8000/api/v1/llm/check
# {"provider": "OLLAMA", "model": "llama3.2", "ok": true, "latency_ms": 812.4, ...}
```

| `LLM_PROVIDER` | Extra | Default model | Notes |
|---|---|---|---|
| `OPENAI` | `openai` | `gpt-5-mini` | |
| `AZURE_OPENAI` | `openai` | - | `LLM_URL` is the resource endpoint and `LLM_MODEL` the deployment; `AZURE_OPENAI_API_VERSION` |
| `ANTHROPIC` | `anthropic` | `claude-haiku-5-5` | `LLM_URL` for an Anthropic-compatible gateway |
| `GEMINI` | `gemini` | `gemini-2.5-flash` | `LLM_API_KEY`, or `GOOGLE_CLOUD_PROJECT` (and `GOOGLE_CLOUD_LOCATION`) for Vertex AI |
| `MISTRAL` | `mistral` | `mistral-small-latest` | |
| `COHERE` | `cohere` | `command-a-03-2025` | |
| `BEDROCK` | `bedrock` | `amazon.nova-lite-v1:0` | AWS credentials and `AWS_REGION` (the Converse API, so any Bedrock chat model) |
| `DEEPSEEK` | `openai` | `deepseek-chat` | |
| `OPENROUTER`, `GROQ`, `XAI`, `TOGETHER`, `FIREWORKS`, `CEREBRAS`, `DEEPINFRA`, `NVIDIA` | `openai` | - | Hosted OpenAI-compatible APIs at their default URLs; need `LLM_API_KEY`. `NVIDIA` with `LLM_URL` is a self-hosted NIM |
| `HUGGINGFACE` | `huggingface` | - | Inference Providers (`HUGGINGFACE_INFERENCE_PROVIDER`), or a TGI server / Inference Endpoint at `LLM_URL` |
| `OLLAMA` | `ollama` | `llama3.2` | Pull the model first |
| `VLLM`, `LLAMA_CPP`, `LOCALAI`, `LMSTUDIO`, `LEMONADE`, `LITELLM` | `openai` | - | Local servers at their default URLs unless `LLM_URL` is set |
| `OPENAI_COMPATIBLE` | `openai` | - | Any other `/v1/chat/completions` server (SGLang, Xinference, KoboldCpp, Jan, ...); `LLM_URL` is required |

`SENTENCE_TRANSFORMERS`, `FASTEMBED`, `VOYAGE` and `JINA` have no chat
models, so they are refused at startup.

Internal features ask the LLM for JSON. `LLM_STRUCTURED_OUTPUT` sets how it
is enforced; empty picks the best each provider supports:

- **`schema`**: the API constrains the reply to the JSON schema (OpenAI,
  Anthropic, Gemini, Mistral, Cohere, Ollama, vLLM, llama.cpp, ...).
- **`json`**: JSON mode, with the schema in the prompt (the default for
  Groq, DeepSeek, Together, DeepInfra, NVIDIA and LocalAI).
- **`prompt`**: instructions only. It works with every model (the default
  for Bedrock, Hugging Face and Lemonade).

Replies are always parsed and validated. An invalid reply is sent back once
with the error, and reasoning sections (`<think>...</think>`) are removed.
If a server rejects `schema`, set `json` or `prompt`. `LLM_TEMPERATURE` is
sent only when set, as some recent models reject it. `LLM_MAX_TOKENS`
(4096) caps each reply, and reasoning models spend part of it thinking.

## Evaluation

Measure retrieval on your own documents before choosing a search mode,
reranker, chunking or `llm_context`. It takes two steps.

**1. Get test questions.** The LLM samples chunks, spread across the
documents, and writes for each one a question it answers, in other words
than the chunk uses:

```bash
curl -X POST localhost:8000/api/v1/projects/1/evaluation/questions \
     -H 'Content-Type: application/json' -d '{"count": 50, "seed": 1}' > questions.json
# {"questions": [{"id": "q1", "query": "How much did ACME's revenue grow in Q3?",
#   "relevant": [{"document_id": 4, "char_start": 18200, "char_end": 19150}],
#   "source": {"citation": "report.pdf, page 12", "excerpt": "...",
#              "answer": "revenue grew 12% year on year"}}, ...]}
```

The answer is recorded as a character range of the document, not as a chunk
id, so the questions stay valid after you re-chunk. `source.answer` is the
passage's own words that answer the question, as the LLM copied them (null
when they are not found in the passage), for review or to use as a `text`
quote. Read them, remove the
bad ones and keep the file. You can also write questions yourself, with any
mix of `chunk_id`, `document_id`, `document_id` plus
`char_start`/`char_end`, or a `text` quote the result must contain. Quotes
compare words only: case, spacing, punctuation and Markdown are ignored.

**2. Evaluate.** Run every question through retrieval with each config:

```bash
curl -X POST localhost:8000/api/v1/projects/1/evaluate -H 'Content-Type: application/json' \
     -d '{"questions": [...], "top_k": 5, "configs": [
           {"name": "vector", "options": {"mode": "vector"}},
           {"name": "hybrid", "options": {"mode": "hybrid"}},
           {"name": "hybrid+rerank", "options": {"mode": "hybrid", "rerank": true}}]}'
# {"configs": [{"name": "hybrid+rerank", "metrics": {"hit_rate": 0.92, "mrr": 0.81,
#   "ndcg": 0.84, "recall": 0.92, "precision": 0.2, "latency_ms_avg": 182.4, ...},
#   "details": [...]}, ...], "best": "hybrid+rerank"}
```

A config takes every option of `/retrieve` except `query`, `vector` and
`top_k`. Without `configs`, it compares `vector`, `keyword` and `hybrid`.
A config with a `user` (`{"id": "ana@acme.com"}`) searches only what that
user may see, so you can measure retrieval as a given user.
Each query is embedded once and shared by the configs. Evaluation itself
needs no LLM.

| Metric | Meaning (at `top_k`) |
|---|---|
| `hit_rate` | Share of questions with at least one relevant result |
| `mrr` | Mean of 1 / rank of the first relevant result |
| `ndcg` | Ranking quality: relevant results near the top score higher |
| `recall` | Share of each question's relevant items that were found |
| `precision` | Share of the returned results that are relevant |

A result is relevant when it overlaps a relevant range by at least
`min_overlap` (0.5) of the shorter of the two, or contains the chunk or the
quote. Parent passages (small-to-big) count for every chunk they cover.
`details` lists the questions that found nothing relevant (`misses`, the
default), `all` of them, or `none`. To measure `llm_context` or a chunking
change, evaluate, re-process the documents, and evaluate again with the same
questions.

### Native or Docling?

`scripts/compare_extractors.py` answers this for your own documents. Against
a running server with Docling installed, it creates two throwaway projects
with the same chunking, one per extractor, and uploads the same files to both.
It then gets questions: yours (`--questions`), or written by the server's LLM
(`--generate N`, half from each project's chunks). It evaluates both projects
and prints the metrics side by side, the questions only one extractor
answered, ingestion time per file, and the files where Docling failed and the
native loader read them instead. The projects are deleted afterwards
(`--keep` to look at them).

```bash
uv run python scripts/compare_extractors.py ~/contracts --generate 40 --save-questions q.json
uv run python scripts/compare_extractors.py ~/contracts --questions q.json \
    --chunking '{"chunk_size": 800}' --output report.json
```

A questions file names files rather than document ids, so one set works for
both projects: `{"questions": [{"query": "...", "relevant": [{"file":
"report.pdf", "text": "revenue grew 12 percent"}]}]}`. Each answer is pinned
to a quote. A generated question uses its `source.answer`, and the report
counts the answers the other extractor did not extract word for word. A
result counts only when its chunk contains the quote, so this measures
whether the answer reached the chunk intact, not only whether retrieval found
the right page. Columns read in the wrong order, for example, fail the check
even when the words are all there.

`--generate` makes one LLM call per question. A local reasoning model can
think for minutes and use thousands of tokens before it answers. A chunk
whose reply fails is replaced by another one, with a warning. If they all
fail, raise `LLM_TIMEOUT` and `LLM_MAX_TOKENS` (the server log says which one
ran out), or write the questions with a model that does not think. With
Ollama, its context window caps the reply too: set `OLLAMA_CONTEXT_LENGTH`
on the Ollama server when the log still says the reply was cut.

## Configuration

All settings are environment variables, read from `src/.env` (or
`docker/env/.env.app` in Docker). `src/.env.example` documents every one of
them. These are the main groups:

| Group | Key settings |
|---|---|
| Authentication | `AUTH_ENABLED`, `ADMIN_API_KEY` |
| MCP server | `MCP_ENABLED`, `MCP_ALLOWED_HOSTS` |
| Vector DB | `VECTOR_DB_BACKEND`, `VECTOR_DB_URL`, `VECTOR_DB_API_KEY`, `VECTOR_DB_PATH`, `VECTOR_DB_DISTANCE_METHOD`, `QDRANT_HNSW_EF`, `QDRANT_QUANTIZATION_BITS` |
| Embeddings | `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_API_KEY`, `EMBEDDING_URL`, `EMBEDDING_DIMENSIONS`, `EMBEDDING_QUERY_PREFIX` / `EMBEDDING_DOCUMENT_PREFIX` |
| Reranker | `RERANKER_PROVIDER`, `RERANKER_MODEL`, `RERANKER_API_KEY`, `RERANKER_URL`, `RERANK_BY_DEFAULT` |
| LLM | `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_URL`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_STRUCTURED_OUTPUT`, `LLM_CONCURRENCY`, `LLM_CONTEXT_MAX_DOCUMENT_CHARS` |
| Metadata DB | `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD`, `POSTGRES_MAIN_DATABASE` |
| Ingestion | `FILE_MAX_SIZE_MB`, `FILE_MAX_FILES_PER_REQUEST`, `ARCHIVE_MAX_FILES`, `SPLIT_EXPORTS`, `EXPORT_MAX_DOCUMENTS`, `FILE_KEEP_ORIGINALS`, `PDF_REMOVE_HEADERS_FOOTERS` |
| Chunking | `CHUNKING_STRATEGY`, `CHUNK_SIZE`, `CHUNK_OVERLAP`, `CHUNK_LENGTH_UNIT`, `CHUNK_CONTEXTUAL_HEADER`, `CHUNK_LLM_CONTEXT`, `PARENT_CHUNK_SIZE` |
| Web pages | `URL_MAX_PAGES`, `URL_CRAWL_DELAY_MS`, `URL_FETCH_TIMEOUT_SECONDS`, `URL_ALLOW_PRIVATE_NETWORKS`, `URL_USER_AGENT` |
| S3 | `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_BUCKETS`, `S3_MAX_OBJECTS` |
| Background jobs | `JOB_WORKERS`, `JOB_POLL_SECONDS`, `JOB_STALE_SECONDS`, `JOB_MAX_ATTEMPTS`, `JOB_RETENTION_DAYS` |
| Retrieval | `TEXT_SEARCH_LANGUAGE`, `KEYWORD_INDEX_MERGE_CHUNKS` |
| Optional file types | `OCR_LANGUAGES`, `TRANSCRIPTION_PROVIDER`, `TRANSCRIPTION_MODEL` |
| Observability | `LOG_LEVEL`, `LOG_FORMAT`, `LOG_SLOW_REQUEST_SECONDS`, `LOG_QUERY_TEXT`, `METRICS_ENABLED`, `METRICS_TOKEN`, `TRACING_ENABLED`, `TRACING_OTLP_ENDPOINT`, `TRACING_SAMPLE_RATIO` |
| Docling | `DOCUMENT_EXTRACTOR`, `DOCLING_EXTENSIONS`, `DOCLING_FALLBACK`, `DOCLING_OCR`, `DOCLING_TABLE_STRUCTURE`, `DOCLING_TIMEOUT`, `DOCLING_DEVICE`, `DOCLING_ARTIFACTS_PATH` |

<details>
<summary><b>Embedding providers</b> (18)</summary>

| `EMBEDDING_PROVIDER` | Install | Default model |
|---|---|---|
| `SENTENCE_TRANSFORMERS` | `--extra sentence-transformers` | `sentence-transformers/all-MiniLM-L6-v2` |
| `FASTEMBED` | `--extra fastembed` | `BAAI/bge-small-en-v1.5` |
| `OLLAMA` | `--extra ollama` | `nomic-embed-text` (pull it first) |
| `OPENAI` | `--extra openai` | `text-embedding-3-small` |
| `AZURE_OPENAI` | `--extra openai` | your deployment name (required) |
| `COHERE` | `--extra cohere` | `embed-v4.0` |
| `VOYAGE` | `--extra voyage` | `voyage-3.5` |
| `GEMINI` | `--extra gemini` | `gemini-embedding-001` |
| `MISTRAL` | `--extra mistral` | `mistral-embed` |
| `JINA` | `--extra jina` | `jina-embeddings-v3` |
| `HUGGINGFACE` | `--extra huggingface` | `sentence-transformers/all-MiniLM-L6-v2` |
| `BEDROCK` | `--extra bedrock` | `amazon.titan-embed-text-v2:0` |
| `OPENROUTER` | `--extra openai` | `openai/text-embedding-3-small` |
| `LOCALAI`, `LMSTUDIO`, `LEMONADE`, `LITELLM` | `--extra openai` | the model the server runs (default local URLs) |
| `OPENAI_COMPATIBLE` | `--extra openai` | vLLM, llama.cpp, Xinference, Together, Fireworks, DeepInfra, NVIDIA NIM, ... (set `EMBEDDING_URL`) |

`EMBEDDING_DIMENSIONS` shortens the vectors, for models that support it.
`EMBEDDING_QUERY_PREFIX` / `EMBEDDING_DOCUMENT_PREFIX` add the instructions
that models such as E5 and BGE expect.

</details>

<details>
<summary><b>Vector databases</b> (9)</summary>

| `VECTOR_DB_BACKEND` | Install | Modes |
|---|---|---|
| `QDRANT` | included | Embedded (local folder), server, Qdrant Cloud |
| `CHROMA` | `--extra chroma` | Embedded, server |
| `PINECONE` | `--extra pinecone` | Serverless (`PINECONE_CLOUD`, `PINECONE_REGION`) |
| `WEAVIATE` | `--extra weaviate` | Server, Weaviate Cloud |
| `MILVUS` | `--extra milvus` | Milvus Lite (embedded), server |
| `PGVECTOR` | `--extra pgvector` | Postgres (the Compose Postgres has the extension) |
| `FAISS` | `--extra faiss` | Embedded |
| `LANCEDB` | `--extra lancedb` | Embedded, LanceDB Cloud |
| `ELASTICSEARCH` | `--extra elasticsearch` | Server |

Leave `VECTOR_DB_URL` empty for embedded mode. Embedded data lives under
`src/assets/database/<VECTOR_DB_PATH>`.

</details>

<details>
<summary><b>Optional extras</b></summary>

| Extra | For |
|---|---|
| `s3` | S3 and S3-compatible imports |
| `ocr` | Images and scanned PDFs (plus the `tesseract` program) |
| `audio` | Local audio/video transcription with faster-whisper |
| `parquet` | Parquet, Feather/Arrow and ORC |
| `outlook` | Outlook `.msg` (GPL-3.0 dependency) |
| `docling` | Docling as the main extractor (`DOCUMENT_EXTRACTOR=docling`) |
| `tiktoken` | Token-based chunk sizes and the `token` strategy |
| `rerank-http` | HTTP rerankers (TEI, vLLM, llama.cpp, Infinity, LocalAI, Lemonade, LiteLLM, OpenRouter) |
| `anthropic` | Claude as the LLM (`LLM_PROVIDER=ANTHROPIC`) |

Extras can be combined, as in `uv sync --extra fastembed --extra s3 --extra
ocr`, or set with `PAGELORE_EXTRAS=all` in Docker.

</details>

### Database migrations

Pagelore refuses to start until the tables exist. Run the migrations from
`src/models/db_schemes/pagelore`:

```bash
cp alembic.ini.example alembic.ini   # set sqlalchemy.url, or leave it empty and export POSTGRES_*
uv run alembic upgrade head
```

The Docker image migrates on every start. `alembic/env.py` holds a Postgres
advisory lock during the upgrade, so replicas that start together (Kubernetes,
`docker compose --scale`) migrate only once. See
`src/models/db_schemes/pagelore/README` for running migrations as a
Kubernetes Job instead.

### Authentication

Authentication is off by default. Before exposing the API, turn it on and
give it an admin key (at least 32 characters):

```bash
AUTH_ENABLED=true
ADMIN_API_KEY="pl_..."   # python -c "import secrets; print('pl_' + secrets.token_urlsafe(32))"
```

Then create a key for each app. The key is returned only once; only its
hash is stored:

```bash
curl -X POST localhost:8000/api/v1/auth/keys -H "Authorization: Bearer $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "chat-app", "scope": "read", "project_ids": [1], "expires_in_days": 90}'
```

Requests send it as `Authorization: Bearer <key>` or `X-API-Key: <key>`.
`read` keys can search, `write` keys can also change projects and
documents, and `admin` keys can also manage keys and the raw vector DB API.
A key limited to projects gets 403 on any other project. The health checks
`GET /api/v1/` and `GET /api/v1/health` stay public. The MCP server
(`/mcp`) takes the same keys, with the same rules.

### Document permissions

Documents can carry an access list. Searches and reads made for a user then
see only the public documents and the ones the user, or one of their
groups, is listed on:

```bash
# Upload a document that only ana and the legal group may see
curl -X POST localhost:8000/api/v1/projects/1/documents -H "Authorization: Bearer $KEY" \
     -F files=@contract.pdf -F access='{"users": ["ana@acme.com"], "groups": ["legal"]}'

# Search as ana: her stored groups are added, plus the groups you send
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"query": "termination clause", "user": {"id": "ana@acme.com", "groups": ["staff"]}}'
```

- `access` is accepted by every upload and import, by `PATCH` on a
  document, and in bulk by `PUT /projects/{id}/documents/access`.
- **Access groups** (`PUT /access/groups/{name}` with the full member list)
  are made for sync jobs from Google Drive, Confluence or your identity
  provider. Groups can also be sent with each request.
- A `read` key created with a `user_id` is **bound to that user**: every
  request made with it sees only what that user may see, so it can be
  handed to an end-user app.

See [Document permissions](https://saqrianoo.github.io/Pagelore/configuration/permissions/).

## Observability

`/api/v1/health` says whether Pagelore can reach its databases; these show
what it is doing:

- **Metrics** at `GET /metrics` (Prometheus): requests per route, latency
  **per search stage** (embed, vector and keyword search, rerank, graph,
  ...), ingestion stages, **failures by loader** and file type, the **job
  queue depth** and the oldest job's age, every embedding, reranker, LLM
  (with tokens), vector DB and SQL call, MCP tools and refused API keys.
  `METRICS_TOKEN` protects it.
- **Logs:** a line per request, search, document and job, as text or JSON
  (`LOG_FORMAT=json`), each with its `request_id` (`X-Request-ID`) and
  `job_id`.
- **Traces** (optional, `uv sync --extra tracing`, `TRACING_ENABLED=true`):
  OpenTelemetry spans over OTLP for every request and job, down to each
  stage and call.
- Every search response has `stats.timings_ms`, the time of each stage.

The `observability` Compose profile runs Prometheus (with alert rules),
Grafana, Loki, Tempo, Grafana Alloy and postgres-exporter:

```bash
cp docker/env/.env.example.grafana docker/env/.env.grafana
cp docker/env/.env.example.postgres-exporter docker/env/.env.postgres-exporter
docker compose -f docker/docker-compose.yml --profile observability up -d --build
```

Grafana (<http://localhost:3000>) has a dashboard for each part: Overview,
API, Retrieval (where search time goes, stage by stage), Ingestion &
loaders, Background jobs, Embeddings & reranker, LLM, Vector DB & Qdrant,
Postgres, Knowledge graph, MCP & authentication, Logs and Traces. See
[Observability](https://saqrianoo.github.io/Pagelore/configuration/observability/).

## API reference

Everything lives under `/api/v1`. The **[API reference](https://saqrianoo.github.io/Pagelore/reference/api/)**
describes every endpoint: each parameter with its allowed values and
default, the response, the errors and examples. The OpenAPI docs at `/docs`
on a running server show every request and response schema too. With
authentication on, every endpoint except `GET /` and `GET /health` needs an API key.

<details open>
<summary><b>Projects and documents</b></summary>

| Endpoint | |
|---|---|
| `POST/GET /projects` | Create or list projects |
| `GET/PATCH/DELETE /projects/{id}` | Get, update (chunking, `text_search_language`, `graph`) or delete a project, with its collection |
| `POST /projects/{id}/documents` | Upload files (multipart; ZIP and TAR archives are expanded) |
| `POST /projects/{id}/documents/text` | Text, Markdown, HTML or JSON in the request body |
| `POST /projects/{id}/documents/url` | Web pages or files by URL, optionally crawling a site |
| `POST /projects/{id}/documents/s3` | S3 objects under a prefix, or by key |
| `POST /projects/{id}/sync` | Re-read web and S3 documents and re-index what changed |
| `GET /projects/{id}/documents` | List documents (filter by `status`, `stale`, `source`, `external_id`, `metadata`; `user` and `groups` list what that user may see) |
| `GET /projects/{id}/documents/{doc}` | Get a document (`with_sections=true` adds the extracted text) |
| `PATCH /projects/{id}/documents/{doc}` | Change a document's metadata, `external_id` or `access` |
| `PUT /projects/{id}/documents/access` | Set the `access` of up to 1000 documents, by `document_id` or `external_id` |
| `DELETE /projects/{id}/documents/{doc}` | Delete a document with its chunks, vectors and file |
| `POST /projects/{id}/documents/{doc}/process` | Re-chunk with other options (`reload=true` re-extracts from the kept file) |
| `POST /projects/{id}/documents/{doc}/preview` | Show how other options would chunk a stored document |
| `GET /projects/{id}/documents/{doc}/chunks` | Chunks in reading order, with their locations |
| `GET /projects/{id}/documents/{doc}/parents` | Parent chunks (small-to-big) in reading order |
| `GET /projects/{id}/index` | Whether the index matches the configured vector DB and model |
| `POST /projects/{id}/reindex` | Rebuild what is stale or failed (`all=true`: every document) |
| `GET /projects/{id}/jobs` | List background jobs (filter by `status`, `kind`) |
| `GET /projects/{id}/jobs/{job}` | A job's status, progress, and result or error |
| `POST /projects/{id}/jobs/{job}/cancel` | Cancel a queued or running job |

</details>

<details open>
<summary><b>Retrieval and reranking</b></summary>

| Endpoint | |
|---|---|
| `POST /projects/{id}/retrieve` | The most relevant chunks of a project, with citations |
| `POST /retrieve` | The same, across several projects (`project_ids`) |
| `GET /projects/{id}/graph` | Knowledge graph settings, size and chunks not extracted yet |
| `POST /projects/{id}/graph/build` | Extract entities and relations (a background job by default; `rebuild: true` extracts everything again) |
| `DELETE /projects/{id}/graph` | Delete the graph |
| `GET /projects/{id}/graph/entities` | Search entities (`q`, `type`), most mentioned first |
| `GET /projects/{id}/graph/entities/{entity}` | An entity, the chunks naming it and its related entities |
| `GET /projects/{id}/graph/entities/{entity}/subgraph` | Its neighbourhood (`hops`, `limit`), to draw |
| `GET /projects/{id}/graph/relations` | Relations, of an entity or a document |
| `POST /rerank` | Rerank any list of texts with the configured reranker |
| `GET /rerank/model` | The configured reranker |
| `GET /llm/model` | The configured LLM |
| `POST /llm/check` | Send a one-line JSON request to the LLM: reachable, latency, tokens |
| `POST /projects/{id}/evaluation/questions` | Have the LLM write test questions from sampled chunks |
| `POST /projects/{id}/evaluate` | Score retrieval configs on test questions: hit rate, MRR, nDCG, recall, precision, latency |

</details>

<details>
<summary><b>API keys</b></summary>

| Endpoint | |
|---|---|
| `POST /auth/keys` | Create a key (`name`, `scope`, optional `project_ids`, `expires_in_days`, `user_id`); the key is shown once |
| `GET /auth/keys` | List keys, without the keys themselves |
| `GET/DELETE /auth/keys/{id}` | Get or revoke a key |
| `GET /auth/me` | What the current key can do |

</details>

<details>
<summary><b>Access groups (admin)</b></summary>

| Endpoint | |
|---|---|
| `PUT /access/groups/{name}` | Create or update a group; `members` replaces its users |
| `GET /access/groups` | List groups with their member counts |
| `GET/DELETE /access/groups/{name}` | Get a group with its members, or delete it |
| `POST /access/groups/{name}/members` | Add users |
| `POST /access/groups/{name}/members/remove` | Remove users |
| `GET /access/users/{user_id}/groups` | The stored groups a user is in |

</details>

<details>
<summary><b>Building blocks: data, embeddings and the raw vector DB</b></summary>

| Endpoint | |
|---|---|
| `GET /data/file-types` | Supported types (and whether each is usable here), strategies, defaults and limits |
| `POST /data/preview` | Chunk one file without storing it, to try options |
| `GET /data/text-search-languages` | Languages the keyword index can stem |
| `POST /embeddings` | Embed texts as `document` or `query` with the configured model |
| `GET /embeddings/model` | The configured embedding provider, model and dimension |
| `GET/POST /vectordb/collections` | List or create collections (bound to the model, or for external vectors) |
| `GET/DELETE /vectordb/collections/{name}` | Collection info, or delete it |
| `POST /vectordb/collections/{name}/records` | Insert records from `text` or precomputed `vector`s |
| `POST /vectordb/collections/{name}/search` | Search by `text` or `vector`, with filters |
| `POST /vectordb/collections/{name}/records/delete` | Delete records by id or by filters |
| `GET /` | App name and version (liveness check) |
| `GET /health` | Readiness: Postgres and the vector DB answer (200), or not (503) |

</details>

## Project structure

```text
Pagelore/
├── assets/                     # logo
├── docker/
│   ├── docker-compose.yml      # API + Postgres (pgvector) + Qdrant + pgAdmin
│   ├── pagelore/               # Dockerfile and entrypoint (migrates, then starts)
│   ├── db/initdb/              # Postgres init: pgvector extension
│   └── env/                    # .env.example.app, .env.example.postgres
├── src/
│   ├── main.py                 # FastAPI app; shared clients created at startup
│   ├── routes/                 # HTTP layer: endpoints, schemas, error mapping, MCP server
│   ├── controllers/            # Use cases: ingest, process, retrieve, evaluate, ...
│   ├── models/
│   │   ├── db_schemes/pagelore # SQLAlchemy tables and Alembic migrations
│   │   ├── metadata_filter.py  # Metadata validation and the filter language
│   │   └── *Model.py           # Data access for projects, documents, chunks, API keys
│   ├── stores/
│   │   ├── loaders/            # Text extraction, one loader per format (or Docling)
│   │   ├── chunking/           # The chunking strategies
│   │   ├── embeddings/         # Embedding providers
│   │   ├── vectordb/           # Vector DB providers
│   │   ├── rerankers/          # Reranker providers
│   │   ├── llm/                # LLM providers (internal work)
│   │   └── sources/            # Web crawler (SSRF-safe) and S3 reader
│   ├── utils/config.py         # Settings (pydantic-settings)
│   └── .env.example            # Every setting, documented
├── scripts/
│   └── compare_extractors.py   # Native vs Docling retrieval on your documents
├── tests/
│   ├── unit/                   # Pure logic, providers with mocked clients
│   └── integration/            # The API against Postgres and embedded vector DBs
├── run.sh                      # Starts the app locally or in Docker (./run.sh --help)
└── pyproject.toml              # Dependencies and optional extras (uv)
```

Each layer only talks to the layer below it. Routes validate requests and
map errors to status codes. Controllers hold the logic and run the
synchronous work in a thread pool. Stores wrap the external systems behind
one interface per kind, so a new vector DB, embedding provider, reranker or
file format is a new provider class plus a factory entry.

## Tests

```bash
uv sync                    # installs pytest (dev group)
uv run pytest              # unit tests; the integration tests are skipped
```

The integration tests drive the real API against:
- a throwaway Postgres database;
- an embedded Qdrant in a temporary folder;
- a fake embedding model and a fake reranker;
- a mock website and a fake S3 client.

They need no API key, model download or internet access. The reranker
providers are tested with mocked clients. Point the tests at an empty
database whose name contains `test`. Its tables are migrated, then
truncated before every test.

```bash
PAGELORE_TEST_DATABASE_URL=postgresql+psycopg://pagelore:secret@localhost:5432/pagelore_test \
    uv run pytest
```

The vector DB tests run against every embedded backend that is installed
(Qdrant, Chroma, LanceDB, FAISS, Milvus Lite).

## Limitations

- **Authentication is off by default** (`AUTH_ENABLED=false`): turn it on
  before exposing the API. There are API keys, but no user accounts or
  logins.
- **Excel formulas** are read from the values Excel cached on its last
  save. A file written by a script that was never opened in Excel can have
  empty formula cells.
- **Downloads on first use:** token sizes, local transcription and Docling
  download their data (the tiktoken encoding, the Whisper model, Docling's
  layout and table models) the first time they are used.
- **OCR languages** other than English need their Tesseract package (e.g.
  `tesseract-ocr-ara`).
- **Unreadable files:** encrypted PDFs and archives, and archives nested
  inside archives, are not read.
- **JavaScript:** web pages are read as served, without running
  JavaScript, so pages that build their content in the browser come back
  mostly empty.
- **Background jobs run in the API process** (`JOB_WORKERS` threads). They
  survive restarts, but there is no separate worker service yet.
- **Sync** re-reads the documents a project already has. It does not find
  new pages or objects; import the URL or prefix again for those.
- **BM25 scores** can't be compared across projects with different
  `text_search_language`s, or with vector scores. To mix them, use hybrid's
  fusion, not `score_threshold`.
- **Rerankers:** local rerankers (`SENTENCE_TRANSFORMERS`, `FASTEMBED`)
  download their model on first use. Hosted rerankers are not called at
  startup, so a wrong key shows up on the first rerank (502).
- **FAISS and Milvus Lite on macOS:** torch (used by sentence-transformers,
  for embeddings or reranking, and by Docling), `faiss-cpu` (which Milvus
  Lite runs inside the server) and scikit-learn each ship their own OpenMP
  runtime. With several OpenMP threads, the server crashed (a segmentation
  fault) on the first indexing request. On macOS with these backends,
  Pagelore sets `OMP_NUM_THREADS=1` at startup unless it is already set.
  Local models then use one CPU thread, so they are slower. If the process
  still aborts ("OMP: Error #15"), use `FASTEMBED`, a hosted provider, or
  another vector DB.

## Contributing

Issues and pull requests are welcome. Before opening a PR:

1. Run `uv run pytest`, with `PAGELORE_TEST_DATABASE_URL` set so the
   integration tests run too.
2. Keep the code working on Python 3.10, the oldest supported version.
3. Document new settings in `src/.env.example`, and add a migration
   (`alembic revision --autogenerate`) for table changes.

## License

[MIT](LICENSE) © Ahmed Saqr
