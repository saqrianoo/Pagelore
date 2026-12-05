# Limitations

What Pagelore does not do, or does with caveats. Most have a workaround.

## Scope

- **No answer generation.** Pagelore retrieves passages; your app sends
  them to the LLM of its choice. The optional [LLM](../llm.md) is used only
  for internal work.
- **Authentication is off by default.** Until you set `AUTH_ENABLED=true`,
  anyone who can reach the API can use all of it. With it on, callers use
  [API keys](../configuration/authentication.md). There are no user
  accounts or logins: put your app's own login in front of Pagelore.

## Files

- **Excel formulas** are read from the values Excel cached on its last
  save. A file written by a script and never opened in Excel can have empty
  formula cells.
- **Unreadable files:** encrypted PDFs and archives, and archives nested
  inside archives, are not read.
- **OCR languages** other than English need their Tesseract package (for
  example `tesseract-ocr-ara`), listed in `OCR_LANGUAGES`.
- **Downloads on first use:** token sizes, local transcription and Docling
  download their data the first time they are used (the tiktoken encoding,
  the Whisper model, Docling's layout and table models). Pre-download them
  for offline servers (`DOCLING_ARTIFACTS_PATH` for Docling).

## Web and S3

- **JavaScript:** web pages are read as served, without running
  JavaScript, so pages that build their content in the browser come back
  mostly empty.
- **Sync** re-reads the documents a project already has. It does not find
  new pages or objects; import the URL or prefix again for those.

## Processing

- **Background jobs run in the API process** (`JOB_WORKERS` threads). They
  survive restarts, but there is no separate worker service yet: to run
  jobs elsewhere, start another API process with the same database and
  `src/assets/` folder, and set `JOB_WORKERS=0` on the first
  ([Background jobs](../ingestion/jobs.md)).
- **Documents processed by a request** (not `background`) are not resumed:
  if the server stops in the middle, they stay in `processing`. Re-run
  them with `reindex` and `force: true`.

## Retrieval

- **BM25 scores** can't be compared across projects with different
  `text_search_language`s, or with vector scores. To mix them, use hybrid's
  fusion, not `score_threshold`.
- **Rerankers:** local rerankers (`SENTENCE_TRANSFORMERS`, `FASTEMBED`)
  download their model on first use. Hosted rerankers are not called at
  startup, so a wrong key shows up on the first rerank (502).

## Platforms

- **FAISS and Milvus Lite on macOS:** torch (used by sentence-transformers,
  for embeddings or reranking, and by Docling), `faiss-cpu` (which Milvus
  Lite runs inside the server) and scikit-learn each ship their own OpenMP
  runtime. With several OpenMP threads, the server crashed (a segmentation
  fault) on the first indexing request (torch 2.15, faiss-cpu 1.16,
  milvus-lite 3.2 on Apple silicon). On macOS with these backends, Pagelore
  sets `OMP_NUM_THREADS=1` at startup unless it is already set, which
  avoids the crash. Local models then use one CPU thread, so they are
  slower. If the process still aborts ("OMP: Error #15"), use `FASTEMBED`,
  a hosted provider or another vector DB.
- **Python 3.15** is a preview: `faster-whisper` (the `audio` extra) and
  some `fastembed` dependencies have no wheels for it yet.
