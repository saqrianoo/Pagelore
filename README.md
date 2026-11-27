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
- **Metadata:** Postgres, with migrations managed by Alembic.
- **Retrieval:** a search API with filters, neighbouring context, diversity
  (MMR), de-duplication and citations, for any AI app to call. Pagelore does
  not call an LLM itself.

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
| `GET  /api/v1/projects/{id}/documents[/{doc}]` | List and get documents (`with_sections=true` adds the extracted text) |
| `POST /api/v1/projects/{id}/documents/{doc}/process` | Re-chunk with other options (`reload=true` re-extracts from the kept file) |
| `POST /api/v1/projects/{id}/documents/{doc}/preview` | How other options would chunk a stored document |
| `GET  /api/v1/projects/{id}/documents/{doc}/chunks` | Chunks in reading order, with their locations |
| `DELETE /api/v1/projects/{id}/documents/{doc}` | A document with its chunks, vectors and file |
| `GET  /api/v1/projects/{id}/index` | Whether the project's index matches the configured vector DB and embedding model |
| `POST /api/v1/projects/{id}/reindex` | Rebuild what is stale or failed (`all=true`: every document) |
| `POST /api/v1/projects/{id}/retrieve` | The most relevant chunks, with citations (see [Retrieval](#retrieval)) |
| `POST /api/v1/retrieve` | The same, over several projects |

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

## Retrieval

```bash
curl -X POST localhost:8000/api/v1/projects/1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "What is the refund policy?", "top_k": 5, "neighbors": 1}'
```

Each result has the chunk `text`, its `score`, `rank`, ids, location
`metadata` and a `citation` such as `report.pdf, pages 3-4, Refunds > Terms`.
The response also lists the matched `documents` (with their hit count and best
score), `stats` (candidates fetched and why some were dropped) and `warnings`
(for example, documents that are stale or still being indexed). Chunk text is
read from Postgres, so results always match the stored documents.

| Option | |
|---|---|
| `mode` | `vector` (default), `keyword` or `hybrid`; see [Hybrid search](#hybrid-search) |
| `query` or `vector` | Text embedded with the collection's model, or a vector from that same model. The keyword and hybrid modes need `query`; hybrid also takes `vector` instead of embedding the query. |
| `top_k` | Results to return (1-100, default 5) |
| `score_threshold` | Drop results scoring below it (the scale depends on the mode) |
| `filters` | `document_ids`, `exclude_document_ids`, `file_extensions`, `created_after` / `created_before` (upload time), `page_from` / `page_to` (chunks without page numbers are left out) |
| `neighbors` | Add `context`: each result with this many chunks before and after it, merged without repeating overlaps (0-10) |
| `diversity` | 0 ranks by score only. Higher values trade relevance for variety (maximal marginal relevance, 0-1). |
| `max_per_document` | At most this many results from one document |
| `dedupe` | Drop results whose text repeats a better one (default on) |
| `candidates` | How many records to fetch from each list (vector DB, keyword index) before filtering (default: derived from the other options, at most 500) |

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

### Limitations

- Excel formulas are read from the values Excel cached on its last save. A
  file written by a script that never opened in Excel can have empty formula
  cells.
- Token sizes and local transcription download their data (the tiktoken
  encoding, the Whisper model) on first use. OCR languages other than English
  need their Tesseract package (e.g. `tesseract-ocr-ara`).
- Encrypted PDFs and archives, and nested archives, are not read.
- BM25 scores are not comparable across projects with different
  `text_search_language`s, or with vector scores. Use hybrid's fusion, not
  `score_threshold`, to mix them.

## Tests

```bash
uv sync                                         # installs pytest (dev group)
uv run pytest                                   # unit tests; the rest are skipped
```

The integration tests drive the API against a throwaway Postgres database, an
embedded Qdrant in a temporary folder and a fake embedding model, so they need
no API key or model download. Point them at an empty database whose name
contains `test`. Its tables are migrated, then truncated before every test.

```bash
PAGELORE_TEST_DATABASE_URL=postgresql+psycopg://pagelore:secret@localhost:5432/pagelore_test \
    uv run pytest
```

The vector DB tests run against every embedded backend that is installed
(Qdrant, Chroma, LanceDB, FAISS, Milvus Lite).

## License

MIT
