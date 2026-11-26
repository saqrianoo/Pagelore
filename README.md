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
| `POST/GET/PATCH/DELETE /api/v1/projects[/{id}]` | Projects |
| `POST /api/v1/projects/{id}/documents` | Upload (multipart; ZIP and TAR archives are expanded) |
| `GET  /api/v1/projects/{id}/documents[/{doc}]` | List and get documents (`with_sections=true` adds the extracted text) |
| `POST /api/v1/projects/{id}/documents/{doc}/process` | Re-chunk with other options (`reload=true` re-extracts from the kept file) |
| `POST /api/v1/projects/{id}/documents/{doc}/preview` | How other options would chunk a stored document |
| `GET  /api/v1/projects/{id}/documents/{doc}/chunks` | Chunks in reading order, with their locations |
| `DELETE /api/v1/projects/{id}/documents/{doc}` | A document with its chunks, vectors and file |

Each vector's payload holds `chunk_id`, `document_id`, `file_name` and
`chunk_index`, plus the chunk's location when the format has one: `page_start`
and `page_end` with a `page_unit` (page, slide, sheet, chapter, message, cell,
...), section `titles`, `start_time`/`end_time` for transcripts, and
`row_start`/`row_end` for tables.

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

### Limitations

- Excel formulas are read from the values Excel cached on its last save. A
  file written by a script that never opened in Excel can have empty formula
  cells.
- Token sizes and local transcription download their data (the tiktoken
  encoding, the Whisper model) on first use. OCR languages other than English
  need their Tesseract package (e.g. `tesseract-ocr-ara`).
- Encrypted PDFs and archives, and nested archives, are not read.

## License

MIT
