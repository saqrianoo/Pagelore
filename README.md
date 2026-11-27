# Pagelore

An open-source RAG backend built on FastAPI. You upload documents of almost
any type, and Pagelore extracts their text, chunks it the way you choose,
embeds the chunks and stores them in the vector database of your choice. Every
chunk records where it came from (document, page, position), so answers can
cite their sources.

- **Vector databases:** Qdrant, Chroma, Pinecone, Weaviate, Milvus, pgvector,
  FAISS, LanceDB, Elasticsearch.
- **Embedding providers:** sentence-transformers, FastEmbed, Ollama, OpenAI,
  Azure OpenAI, Cohere, Voyage, Gemini, Mistral, Jina, Hugging Face, Bedrock,
  OpenRouter, and any OpenAI-compatible server (LocalAI, LM Studio, vLLM, ...).
- **Sources:** file uploads (ZIP/TAR expanded), text and JSON sent in the
  request, web pages (one URL or a whole site, following links and
  sitemaps), and S3 or S3-compatible storage, with re-sync.
- **Your metadata and versions:** attach JSON metadata to documents and filter
  on it; send a document again under the same `external_id` and it becomes a
  new version that replaces the old one.
- **Database:** Postgres, with migrations managed by Alembic.
- **Retrieval:** vector, keyword (BM25) and hybrid search with filters,
  neighbouring context, diversity (MMR), de-duplication and citations, for any
  AI app to call. Pagelore does not call an LLM itself.
- **Rerankers:** sentence-transformers and FastEmbed cross-encoders, Cohere,
  Voyage, Jina, Bedrock, Google Vertex AI, OpenRouter, Hugging Face TEI, and
  any server with a rerank endpoint (vLLM, llama.cpp, Infinity, LocalAI,
  Lemonade, LiteLLM, ...).

Requires Python 3.10 or newer. 3.12 is the default.

## Quick start

```bash
uv sync --extra sentence-transformers          # plus the extras you need (pyproject.toml)
cp src/.env.example src/.env                   # every option is documented there
docker compose -f docker/docker-compose.yml up -d postgres qdrant
# create the tables: see src/models/db_schemes/pagelore/README
cd src && uv run uvicorn main:app --reload     # http://localhost:8000/docs
```

To run everything in Docker instead, see the header of
`docker/docker-compose.yml`.

## Ingestion

```bash
# 1. a project (its own collection; optional default chunking)
curl -X POST localhost:8000/api/v1/projects -H 'Content-Type: application/json' \
     -d '{"project_name": "handbook", "chunking": {"strategy": "recursive", "chunk_size": 800}}'

# 2. upload files: each one is extracted, chunked, embedded and indexed
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@report.pdf -F files=@sales.xlsx -F files=@notes.zip \
     -F chunk_overlap=100            # chunking options override the project's
```

Every file gets its own result: `indexed`, `duplicate`, `unsupported`,
`rejected` or `failed`, with a reason. One bad file never fails the rest. Send
`background=true` to return immediately, then poll the documents' `status`.

| Endpoint | |
|---|---|
| `GET  /api/v1/data/file-types` | Supported types (and whether each is usable here), strategies, defaults, limits |
| `POST /api/v1/data/preview` | Chunk one file without storing it, to try out options |
| `GET  /api/v1/data/text-search-languages` | Languages the keyword index can stem (a project's `text_search_language`) |
| `POST/GET/PATCH/DELETE /api/v1/projects[/{id}]` | Projects |
| `POST /api/v1/projects/{id}/documents` | Upload (multipart; ZIP and TAR archives are expanded) |
| `POST /api/v1/projects/{id}/documents/text` | Text, Markdown, HTML or JSON in the request body |
| `POST /api/v1/projects/{id}/documents/url` | Web pages or files by URL, optionally crawling a site |
| `POST /api/v1/projects/{id}/documents/s3` | S3 objects under a prefix, or by key |
| `POST /api/v1/projects/{id}/sync` | Re-read web and S3 documents; re-index what changed |
| `GET  /api/v1/projects/{id}/documents[/{doc}]` | List and get documents (filter by `source`, `external_id`, `metadata`; `with_sections=true` adds the extracted text) |
| `PATCH /api/v1/projects/{id}/documents/{doc}` | Change a document's metadata or `external_id` |
| `POST /api/v1/projects/{id}/documents/{doc}/process` | Re-chunk with other options (`reload=true` re-extracts from the kept file) |
| `POST /api/v1/projects/{id}/documents/{doc}/preview` | How other options would chunk a stored document |
| `GET  /api/v1/projects/{id}/documents/{doc}/chunks` | Chunks in reading order, with their locations |
| `DELETE /api/v1/projects/{id}/documents/{doc}` | A document with its chunks, vectors and file |
| `GET  /api/v1/projects/{id}/index` | Whether the project's index matches the configured vector DB and embedding model |
| `POST /api/v1/projects/{id}/reindex` | Rebuild what is stale or failed (`all=true`: every document) |
| `POST /api/v1/projects/{id}/retrieve` | The most relevant chunks, with citations (see [Retrieval](#retrieval)) |
| `POST /api/v1/retrieve` | The same, over several projects |
| `POST /api/v1/rerank` | Rerank any list of texts with the configured reranker (see [Reranking](#reranking)) |
| `GET  /api/v1/rerank/model` | The configured reranker |

Each vector's payload holds `chunk_id`, `document_id`, `file_name` and
`chunk_index`, plus the chunk's location when the format has one: `page_start`
and `page_end` with a `page_unit` (page, slide, sheet, chapter, message, cell,
...), section `titles`, `start_time`/`end_time` for transcripts, and
`row_start`/`row_end` for tables.

### Changing the vector DB or the embedding model

Each indexed document records the collection it went into: which vector DB
backend, which embedding model, and which instance of the collection
(recreating a collection counts as a new one). After you change
`VECTOR_DB_BACKEND`, its URL or `EMBEDDING_*`, documents still marked as
`indexed` show `"stale": true`. List them with `?stale=true`.

`GET /projects/{id}/index` tells you whether anything needs doing:

- `problem`: `missing` (no collection in this vector DB), `model_mismatch`
  (the collection was made by another model), `unregistered` or
  `external_vectors` (the collection was not made by Pagelore).
- `documents`: counts of `indexed`, `stale`, `failed`, `pending` and `processing`.
- `needs_reindex`.

`POST /projects/{id}/reindex` fixes it. It recreates the collection when the
model doesn't match, or creates it when it is missing. Then it re-embeds the
stale and failed documents. Each document keeps its earlier chunking unless
you send `chunking`.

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

### File types

These work out of the box:

- **Documents:** PDF, Word (.docx), RTF, OpenDocument (.odt/.odp/.ods), PowerPoint (.pptx), EPUB, HTML.
- **Text:** plain text, Markdown/MDX, reStructuredText, LaTeX, YAML/TOML/INI, XML, logs, subtitles (.srt/.vtt), and source code in about 60 languages.
- **Structured data:** Excel (.xlsx/.xls), CSV/TSV, JSON/JSON Lines, SQLite databases, Jupyter notebooks.
- **Mail:** .eml and .mbox.
- **Archives:** ZIP and TAR. Each file inside becomes its own document.

These need something extra:

| Type | Needs |
|---|---|
| Images, scanned PDFs (OCR) | `--extra ocr` and the `tesseract` program |
| Legacy .doc / .ppt / .key / .pages ... | LibreOffice (`soffice`) |
| Parquet, Feather/Arrow, ORC | `--extra parquet` |
| Outlook .msg | `--extra outlook` (extract-msg is GPL-3.0) |
| Audio and video | `--extra audio` (local Whisper, not on Python 3.15 yet) or `TRANSCRIPTION_PROVIDER=OPENAI` |

Files with an unknown extension are sniffed and read as text if they are text.

### Chunking strategies

`auto` (the default) picks a strategy from the file type. You can also choose
one yourself:

| Strategy | What it does |
|---|---|
| `fixed` | Fixed-size windows with overlap |
| `token` | Fixed-size windows of tokens (tiktoken) |
| `recursive` | Paragraphs, then lines, sentences and words, merged up to the size. Custom separators are supported. |
| `sentence` / `paragraph` | Whole sentences or paragraphs, merged up to the size |
| `page` | One chunk per page, slide, sheet, chapter or message |
| `markdown` | Heading sections, keeping the heading path |
| `code` | Splits at the class and function boundaries of the language |
| `semantic` | Starts a new chunk where the meaning shifts (embedding distance) |
| `table` | Groups rows and repeats the header (`csv`, `markdown` or `key_value` rows) |
| `json` | Splits into smaller valid JSON objects, keeping each value's path |

All strategies take `chunk_size` and `chunk_overlap`. Sizes can be measured in
`chars` or `tokens`. `contextual_header` embeds each chunk with a
file/page/section line in front of it. Defaults come from `src/.env.example`,
then the project's `chunking`, then the request.

### Metadata and versions

Every document can carry your own metadata: a JSON object of strings,
numbers, booleans, nulls and lists of those (at most 64 keys, 16 KB). Uploads
take it as a form field, the other sources in the JSON body:

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@policy.pdf -F metadata='{"team": "hr", "year": 2025, "tags": ["policy"]}'

# merge into it (null removes a key; "replace_metadata": true replaces it)
curl -X PATCH localhost:8000/api/v1/projects/1/documents/7 -H 'Content-Type: application/json' \
     -d '{"metadata": {"year": 2026, "tags": null}}'
```

Filter on it when listing documents (`?metadata=<JSON>`) or retrieving
(`filters.metadata`). A filter is a MongoDB-style object: a bare value means
equal (or "contains", for a list field), and the operators are `$eq`, `$ne`,
`$in`, `$nin`, `$gt`, `$gte`, `$lt`, `$lte`, `$exists`, `$and`, `$or` and
`$not`:

```json
{"team": "hr", "year": {"$gte": 2024}, "$or": [{"tags": "policy"}, {"draft": {"$exists": false}}]}
```

Each document has an `external_id`, its key in the project: the file name
for uploads, the URL for web pages, `s3://bucket/key` for S3 objects, or one
you choose. Sending a document whose `external_id` the project already has:

- with the same content: `duplicate`, nothing changes;
- with other content: a new `version`. Once it is indexed, the older versions
  are deleted completely (rows, chunks, vectors and files). If it fails, the
  old version stays. A new version sent without metadata keeps the old one's.

`on_conflict` changes this: `new_version` (default), `skip` (keep the old one;
the result is `skipped`) or `keep_both`.

### Text, web pages and S3

```bash
# text and JSON: each item becomes a document
curl -X POST localhost:8000/api/v1/projects/1/documents/text -H 'Content-Type: application/json' \
     -d '{"metadata": {"origin": "crm"},
          "items": [{"text": "# FAQ\n...", "format": "markdown", "external_id": "faq"},
                    {"json": {"sku": "A1", "price": 9.5}, "file_name": "a1"}]}'

# a whole site: links up to 3 clicks away and its sitemaps, at most 200 pages
curl -X POST localhost:8000/api/v1/projects/1/documents/url -H 'Content-Type: application/json' \
     -d '{"urls": ["https://docs.example.com/"], "max_depth": 3, "use_sitemaps": true,
          "max_pages": 200, "include": ["/guide/*"], "background": true}'

# S3 (or MinIO, R2, ...): every PDF under a prefix
curl -X POST localhost:8000/api/v1/projects/1/documents/s3 -H 'Content-Type: application/json' \
     -d '{"bucket": "contracts", "prefix": "2025/", "include": ["*.pdf"]}'

# later: re-read them all, re-index what changed, delete what is gone
curl -X POST localhost:8000/api/v1/projects/1/sync -H 'Content-Type: application/json' \
     -d '{"delete_missing": true}'
```

- **Web pages** can be HTML or any supported file type (PDF, DOCX, ...).
  A URL can also be an XML sitemap, whose pages are imported. Links are
  followed on the same host by default (`same_domain`), robots.txt and robots
  meta tags are obeyed (`respect_robots_txt`), and requests are spaced by
  `URL_CRAWL_DELAY_MS` or the site's Crawl-delay. A page fetched before is
  asked for with its ETag / Last-Modified, and a 304 answer gives `unchanged`.
  The server refuses URLs that resolve to private, loopback or link-local
  addresses (403), including after a redirect, and connects only to the
  address it checked. Set `URL_ALLOW_PRIVATE_NETWORKS=true` only if API users
  are trusted.
- **S3** needs `uv sync --extra s3`. Credentials come only from the server's
  `S3_*` settings (or boto3's default chain), never from requests, and
  `S3_BUCKETS` limits the buckets requests may read (403 otherwise). An object
  whose ETag has not changed since its import is `unchanged` and is not
  downloaded again.
- **Sync** re-reads the project's web and S3 documents (or `document_ids`).
  Changed ones become a new version, chunked like the version they replace.
  Gone ones (HTTP 404/410, no such key) are `missing`, or `deleted` with
  `delete_missing`.

Every source takes `metadata`, `on_conflict`, `chunking`, `process` and
`background`, and answers like an upload, with `stats` (pages fetched,
skipped by robots.txt, ...) and `warnings`.

## Retrieval

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "top_k": 5, "neighbors": 1}'
```

Each result has the chunk `text`, its `score`, `rank`, ids, location
`metadata` and a `citation` such as `report.pdf, pages 3-4, Refunds > Terms`.
The response also lists the matched `documents` (with their hit count, best
score, metadata, source, `external_id` and `version`), `stats` (candidates fetched and why some were dropped) and `warnings`
(for example, documents that are stale or still being indexed). Chunk text is
read from Postgres, so results always match the stored documents.

| Option | |
|---|---|
| `mode` | `vector` (default), `keyword` or `hybrid`; see [Hybrid search](#hybrid-search) |
| `query` or `vector` | Text embedded with the collection's model, or a vector from that same model. The keyword and hybrid modes need `query`; hybrid also takes `vector` instead of embedding the query. |
| `top_k` | Results to return (1-100, default 5) |
| `score_threshold` | Drop results scoring below it (the scale depends on the mode) |
| `filters` | `metadata` (see [Metadata and versions](#metadata-and-versions)), `sources` (`upload`, `text`, `url`, `s3`), `external_ids`, `document_ids`, `exclude_document_ids`, `file_extensions`, `created_after` / `created_before` (upload time), `page_from` / `page_to` (chunks without page numbers are left out) |
| `neighbors` | Add `context`: each result with this many chunks before and after it, merged without repeating overlaps (0-10) |
| `diversity` | 0 ranks by score only. Higher values trade relevance for variety (maximal marginal relevance, 0-1). |
| `max_per_document` | At most this many results from one document |
| `dedupe` | Drop results whose text repeats a better one (default on) |
| `candidates` | How many records to fetch from each list (vector DB, keyword index) before filtering (default: derived from the other options, at most 500) |
| `rerank`, `rerank_candidates`, `rerank_threshold` | Rescore the best candidates with the reranker; see [Reranking](#reranking) |

`POST /api/v1/retrieve` takes the same options plus `project_ids` and ranks
results from several projects together. A project whose index does not match
the configured vector DB or embedding model returns 409 with the reason; fix it
with `POST /projects/{id}/reindex`.

### Hybrid search

Embeddings find chunks that mean the same thing in other words. They are weak
on exact tokens: names, error codes, part numbers, rare terms. Keyword search
is the opposite. Every chunk also gets a Postgres full-text vector (a
`tsvector` with a GIN index, built when the chunk is stored), so both are
available:

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "error XK-2041 license server", "mode": "hybrid", "alpha": 0.5}'
```

- **`keyword`** ranks the chunks containing the query words with
  [BM25](https://en.wikipedia.org/wiki/Okapi_BM25) (k1 1.2, b 0.75): words that
  are rare in the project weigh more, and repeats in a long chunk weigh less.
  Postgres' own `ts_rank` has no document frequency, so Pagelore computes BM25
  in SQL from the matching chunks' vectors. Words are stemmed and stop words
  dropped according to the project's language. `stats.keyword_terms` shows
  what was searched.
- **`keyword_match`**: `any` (default) matches chunks with any query word,
  best first. `all` uses web search syntax: every word must appear,
  `"quoted phrases"` are matched in order, `-word` excludes, and `or` gives
  alternatives.
- **`hybrid`** runs both searches and fuses the lists. `fusion: "rrf"`
  (default) is reciprocal rank fusion: each list adds `weight / (rrf_k + rank)`
  (`rrf_k` defaults to 60). It uses ranks only, so the score scales do not
  matter. `fusion: "relative_score"` scales each list's scores to 0-1 and adds
  them with the weights. `alpha` is the vector list's weight and the keyword
  list gets `1 - alpha`. Each hybrid result reports its `vector_score` /
  `vector_rank` and `keyword_score` / `keyword_rank`; a field is absent when
  the chunk was not in that list.

Filters, `dedupe`, `neighbors` and `max_per_document` work in every mode.
`diversity` uses the embeddings in the vector mode and word overlap otherwise.
The keyword index lives in Postgres and is always in step with the chunks, so
the keyword mode keeps working while the vector index needs a reindex.

A project's `text_search_language` (default `TEXT_SEARCH_LANGUAGE`, `english`)
picks the stemmer. Set it when you create the project or `PATCH` it later,
which rebuilds the project's keyword index. Use `simple` for no stemming, or
for languages Postgres has no stemmer for. `GET
/api/v1/data/text-search-languages` lists the choices (english, arabic,
german, french, ... on a standard install). Projects with different
languages can be searched together: each is searched with its own language.

### Reranking

A reranker (cross-encoder) reads the query together with each candidate chunk
and scores how well the chunk answers it. That is slower than comparing
embeddings but more accurate, so it is used on a short list: retrieval finds
the candidates, the reranker puts them in order.

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "mode": "hybrid", "rerank": true}'
```

Set `RERANKER_PROVIDER` (and usually `RERANKER_MODEL`) and restart. The
provider names are the same as the embedding providers:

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
those values are refused at startup with the alternatives. For a reranker on
your own machine, serve it with llama.cpp or LocalAI, or use
`SENTENCE_TRANSFORMERS` / `FASTEMBED`.

Retrieve options:

- **`rerank`**: `true` reranks this request; `false` skips it. When it is
  absent, `RERANK_BY_DEFAULT` decides (off by default). Asking for `rerank`
  with no reranker configured returns 409; a reranker that fails returns 502.
- **`rerank_candidates`**: how many of the best candidates (after filters and
  de-duplication) the reranker scores, `top_k` to 200. The default is
  `4 x top_k`, at least 20, at most 100. Candidates outside the pool are
  dropped.
- **`rerank_threshold`**: drop results the reranker scores below this. The
  scale is the model's: 0-1 for the hosted APIs, raw logits for some local
  cross-encoders.

Reranked results carry the reranker's `score`, plus the `retrieval_score` and
`retrieval_rank` they had before. The response names the `reranker`, and
`stats` reports `reranked` and `rerank_ms`. `diversity` still works: MMR then
uses the reranker's scores for relevance. A request with only a `vector` has
no text to rerank against, so it is not reranked (an error if `rerank` was
`true`, a warning if it came from `RERANK_BY_DEFAULT`).

`POST /api/v1/rerank` reranks any texts, without a project:

```bash
curl -X POST localhost:8000/api/v1/rerank -H 'Content-Type: application/json' \
     -d '{"query": "refund policy", "documents": ["...", "..."], "top_n": 3}'
```

It returns `[{index, score}]` best first (`return_documents: true` adds the
text), up to 1000 documents per request.

### Limitations

- Excel formulas are read from the values Excel cached on its last save. A
  file written by a script that never opened in Excel can have empty formula
  cells.
- Token sizes and local transcription download their data (the tiktoken
  encoding, the Whisper model) on first use. OCR languages other than English
  need their Tesseract package (e.g. `tesseract-ocr-ara`).
- Encrypted PDFs and archives, and nested archives, are not read.
- Web pages are read as served: JavaScript is not run, so pages that build
  their content in the browser come back mostly empty.
- A background import (`"background": true`) only logs its outcome. Poll the
  project's documents to follow it.
- Sync re-reads the documents a project already has. It does not find new
  pages or objects; import the URL or prefix again for those.
- BM25 scores are not comparable across projects with different
  `text_search_language`s, or with vector scores. Use hybrid's fusion, not
  `score_threshold`, to mix them.
- Local rerankers (`SENTENCE_TRANSFORMERS`, `FASTEMBED`) download their model
  on first use. Hosted rerankers are not called at startup, so a wrong key
  shows up on the first rerank (502).
- On macOS, torch (sentence-transformers, for embeddings or reranking) and
  `faiss-cpu` each ship their own OpenMP runtime, and loading both in one
  process aborts it ("OMP: Error #15"; seen with torch 2.15 and faiss-cpu
  1.16 on Apple silicon). With FAISS on a Mac, use `FASTEMBED` or a hosted
  provider instead, or another vector DB.

## Tests

```bash
uv sync                                         # installs pytest (dev group)
uv run pytest                                   # unit tests; the rest are skipped
```

The integration tests drive the API against a throwaway Postgres database, an
embedded Qdrant in a temporary folder, a fake embedding model and a fake
reranker, so they need no API key or model download. Web pages and S3 are
served by a mock website and a fake S3 client, so nothing goes online. The reranker providers
are tested with mocked clients. Point them at an empty database whose name
contains `test`. Its tables are migrated, then truncated before every test.

```bash
PAGELORE_TEST_DATABASE_URL=postgresql+psycopg://pagelore:secret@localhost:5432/pagelore_test \
    uv run pytest
```

The vector DB tests run against every embedded backend that is installed
(Qdrant, Chroma, LanceDB, FAISS, Milvus Lite).

## License

MIT
