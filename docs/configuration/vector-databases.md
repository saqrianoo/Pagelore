# Vector databases

The vector DB stores one vector per chunk, with a small payload. Everything
else (documents, chunk text, metadata, the keyword index) lives in Postgres,
so the vector DB can be swapped without losing data.

Pick one with `VECTOR_DB_BACKEND`, install its extra, and set
`VECTOR_DB_URL` for a server, or leave it empty for embedded mode.

## Backends

| `VECTOR_DB_BACKEND` | Extra | Modes |
|---|---|---|
| `QDRANT` (default) | included | Embedded (a local folder), server, Qdrant Cloud |
| `CHROMA` | `chroma` | Embedded, server |
| `PINECONE` | `pinecone` | Serverless (`PINECONE_CLOUD`, `PINECONE_REGION`) |
| `WEAVIATE` | `weaviate` | Server, Weaviate Cloud |
| `MILVUS` | `milvus` | Milvus Lite (embedded), server |
| `PGVECTOR` | `pgvector` | Postgres with the `vector` extension (the Compose Postgres has it) |
| `FAISS` | `faiss` | Embedded |
| `LANCEDB` | `lancedb` | Embedded, LanceDB Cloud |
| `ELASTICSEARCH` | `elasticsearch` | Server |

## Connection examples

=== "Embedded (no server)"

    ```ini
    VECTOR_DB_BACKEND="QDRANT"     # or CHROMA, MILVUS, FAISS, LANCEDB
    VECTOR_DB_URL=
    VECTOR_DB_PATH="vector_db"
    ```

    Data lives under `src/assets/database/<VECTOR_DB_PATH>/<backend>/`, one
    folder per backend, so switching backends never mixes their files.
    Embedded mode is meant for one process: run a server for several
    workers or replicas.

=== "Qdrant server"

    ```ini
    VECTOR_DB_BACKEND="QDRANT"
    VECTOR_DB_URL="http://localhost:6333"
    VECTOR_DB_API_KEY=            # Qdrant Cloud
    QDRANT_HNSW_EF=               # empty: Qdrant's default
    ```

    Qdrant's index is approximate, and on large collections it misses some of
    the nearest chunks. A higher `QDRANT_HNSW_EF` visits more of them per
    search. On 2 million chunks, `800` found 99% of the true nearest 100
    instead of 85%, in 26 ms instead of 11 ms. That helps the vector mode
    most: hybrid results hardly changed.

=== "pgvector"

    ```ini
    VECTOR_DB_BACKEND="PGVECTOR"
    VECTOR_DB_URL="postgresql://user:password@localhost:5432/pagelore"
    ```

    ```bash
    uv sync --extra pgvector
    ```

    One database for everything. The Compose Postgres image already has the
    extension.

=== "Pinecone"

    ```ini
    VECTOR_DB_BACKEND="PINECONE"
    VECTOR_DB_API_KEY="pcsk-..."
    PINECONE_CLOUD="aws"
    PINECONE_REGION="us-east-1"
    ```

=== "Others"

    ```ini
    # CHROMA         VECTOR_DB_URL="http://localhost:8000"
    # WEAVIATE       VECTOR_DB_URL="http://localhost:8080"  (or a Weaviate Cloud URL + API key)
    # MILVUS         VECTOR_DB_URL="http://localhost:19530"
    # LANCEDB        VECTOR_DB_URL="db://my-database"       (LanceDB Cloud, needs an API key)
    # ELASTICSEARCH  VECTOR_DB_URL="http://localhost:9200"
    ```

`VECTOR_DB_URL` is required for `PINECONE` (only the API key),
`PGVECTOR` and `ELASTICSEARCH`. `WEAVIATE` defaults to localhost.

## Distance

`VECTOR_DB_DISTANCE_METHOD` is `cosine` (default) or `dot`. With `dot`, keep
`EMBEDDING_NORMALIZE=true` so the scores behave like cosine. A collection
keeps the distance it was created with: the setting applies to new
collections. To move an existing project over, delete its collection
(`DELETE /api/v1/vectordb/collections/{name}`), then
[reindex](../ingestion/reindexing.md) the project, which creates it again.

## What is stored

Each project gets its own collection, `pagelore_project_<id>`, unless it is
created with a `collection_name`. Projects that name the same collection
share it. A record holds:

- the chunk's vector, with the chunk id as its id;
- a payload with `chunk_id`, `project_id`, `document_id`, `file_name`,
  `chunk_index`, `parent_id` when it has one, and the chunk's location
  (pages, headings, rows, times).

`project_id` and `document_id` are indexed for filtering. Your metadata
filters are resolved in Postgres into document ids, which limit the vector
search (see [Filters](../retrieval/index.md#filters)). That works the same
on every backend.

Each collection also records, in Postgres, the backend, embedding model,
dimension and distance that created it. A search or insert with another
model is refused instead of returning wrong results.

## Switching backends

1. Change `VECTOR_DB_BACKEND` (and `VECTOR_DB_URL`), install the extra and
   restart.
2. `GET /api/v1/projects/{id}/index` reports `missing` for projects that
   have no collection in the new backend.
3. `POST /api/v1/projects/{id}/reindex` creates the collection and embeds
   the documents again from their stored text.

See [Reindexing](../ingestion/reindexing.md).

## The raw vector DB API

Besides projects, `/api/v1/vectordb` exposes the configured vector DB
directly, for your own collections:

| Endpoint | |
|---|---|
| `GET /vectordb/collections` | List collections |
| `POST /vectordb/collections` | Create one. Leave `embedding_size` empty to bind it to the configured model, or set it for vectors you compute yourself (it then accepts only vectors, never text) |
| `GET /vectordb/collections/{name}` | Record count, details and the model it is bound to |
| `DELETE /vectordb/collections/{name}` | Delete it |
| `POST /vectordb/collections/{name}/records` | Insert up to 1000 records, each with `text` (embedded for you) or a `vector`, and a `payload` |
| `POST /vectordb/collections/{name}/search` | Search by `text` or `vector` (`limit` up to 100), with `project_id` / `document_id` filters |
| `POST /vectordb/collections/{name}/records/delete` | Delete by `ids` or by `filters` |

!!! note "FAISS and Milvus Lite on macOS"

    torch (used by sentence-transformers and Docling), `faiss-cpu` (also run
    inside the server by Milvus Lite) and scikit-learn each ship their own
    OpenMP runtime. With several OpenMP threads, the server crashed with a
    segmentation fault on the first indexing request. So on macOS, with
    `FAISS` or Milvus Lite (`MILVUS` without `VECTOR_DB_URL`), Pagelore sets
    `OMP_NUM_THREADS=1` at startup unless you set it yourself. Local
    embedding models then use one CPU thread, so indexing is slower. If the
    process still aborts ("OMP: Error #15"), use `FASTEMBED` or a hosted
    embedding provider, or another vector DB.
