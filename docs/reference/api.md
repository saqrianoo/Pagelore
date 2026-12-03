# API endpoints

Everything lives under `/api/v1`. The running server documents every
request and response field:

- **Swagger UI:** <http://localhost:8000/docs>
- **ReDoc:** <http://localhost:8000/redoc>
- **OpenAPI schema:** <http://localhost:8000/openapi.json>, for generating
  a client

Paths below are relative to `/api/v1`.

When [authentication](../configuration/authentication.md) is on, every
endpoint except `GET /` needs an API key, sent as `Authorization: Bearer
<key>` or `X-API-Key: <key>`.

## API keys

All need an admin key, except `GET /auth/me`.

| Endpoint | |
|---|---|
| `POST /auth/keys` | Create a key: `name`, `scope` (`read`, `write`, `admin`), optional `project_ids`, `expires_in_days` and `user_id` ([bound to a user](../configuration/permissions.md#keys-bound-to-a-user)). The key is in the response, only this once (201) |
| `GET /auth/keys` | List keys, newest first |
| `GET /auth/keys/{id}` | Get a key (without the key itself) |
| `DELETE /auth/keys/{id}` | Revoke a key (204) |
| `GET /auth/me` | What the current key can do: its scope, projects and `user_id` |

## Projects

| Endpoint | |
|---|---|
| `POST /projects` | Create a project: `project_name`, optional `description`, `chunking` defaults, `text_search_language`, `collection_name`, `graph` |
| `GET /projects` | List projects |
| `GET /projects/{id}` | Get a project |
| `PATCH /projects/{id}` | Change its name, description, chunking defaults, `text_search_language` (which rebuilds its keyword index) or `graph` settings |
| `DELETE /projects/{id}` | Delete it, with its documents, chunks, files and collection (204) |
| `GET /projects/{id}/index` | Whether its index matches the configured vector DB and model ([Reindexing](../ingestion/reindexing.md)) |
| `POST /projects/{id}/reindex` | Rebuild what is stale or failed (`all: true`: every document) |

## Adding documents

See [Ingestion](../ingestion/index.md) and [Text, web and S3](../ingestion/sources.md).
Each takes an optional `access` list ([Document permissions](../configuration/permissions.md)).

| Endpoint | |
|---|---|
| `POST /projects/{id}/documents` | Upload files (multipart). ZIP and TAR archives are expanded |
| `POST /projects/{id}/documents/text` | Text, Markdown, HTML or JSON in the request body |
| `POST /projects/{id}/documents/url` | Web pages or files by URL, optionally crawling a site |
| `POST /projects/{id}/documents/s3` | S3 objects under a prefix, or by key |
| `POST /projects/{id}/sync` | Re-read web and S3 documents and re-index what changed |

## Documents

| Endpoint | |
|---|---|
| `GET /projects/{id}/documents` | List documents: `page`, `page_size` (50, at most 200), filter by `status`, `stale`, `source`, `external_id`, `metadata`. `user` and `groups` list only what that user may see |
| `GET /projects/{id}/documents/{doc}` | Get a document. `with_sections=true` adds the extracted text |
| `PATCH /projects/{id}/documents/{doc}` | Change its `metadata`, `external_id` or `access` |
| `PUT /projects/{id}/documents/access` | Set the `access` of many documents, by `document_id` or `external_id` (up to 1000) |
| `DELETE /projects/{id}/documents/{doc}` | Delete it, with its chunks, vectors and file |
| `POST /projects/{id}/documents/{doc}/process` | Re-chunk with other options. `reload: true` extracts again from the kept file |
| `POST /projects/{id}/documents/{doc}/preview` | Show how other options would chunk it, without changing it |
| `GET /projects/{id}/documents/{doc}/chunks` | Its chunks in reading order, with their locations |
| `GET /projects/{id}/documents/{doc}/parents` | Its parent chunks ([small-to-big](../retrieval/small-to-big.md)) |

The document, chunks and parents endpoints also take `user` and `groups`,
and answer 404 for a document that user may not see.

## Background jobs

Requests sent with `background: true` answer with a `job_id`
([Background jobs](../ingestion/jobs.md)).

| Endpoint | |
|---|---|
| `GET /projects/{id}/jobs` | List jobs, newest first: `page`, `page_size` (50, at most 200), filter by `status` and `kind` |
| `GET /projects/{id}/jobs/{job}` | Get a job: `status`, `progress`, and its `result` or `error` when it ends |
| `POST /projects/{id}/jobs/{job}/cancel` | Cancel it: a queued job at once, a running one after its current document |

## Retrieval and reranking

| Endpoint | |
|---|---|
| `POST /projects/{id}/retrieve` | The most relevant chunks of a project, with citations ([Retrieval](../retrieval/index.md)) |
| `POST /retrieve` | The same across several projects (`project_ids`) |

Both take `user` (`id` and / or `groups`) to search only what that user may
see ([Document permissions](../configuration/permissions.md#search-as-a-user)).
| `POST /rerank` | Rerank any list of texts with the configured reranker ([Reranking](../retrieval/reranking.md#rerank-any-texts)) |
| `GET /rerank/model` | The configured reranker |

## Knowledge graph

See [Knowledge graph](../retrieval/graph.md). The status and browse
endpoints take `user` and `groups`; the build and delete endpoints refuse
keys bound to a user.

| Endpoint | |
|---|---|
| `GET /projects/{id}/graph` | Settings (`extractor`: `llm`, `gliner` or `rules`; `auto_build`), size and `pending_chunks`, for what the user may see |
| `POST /projects/{id}/graph/build` | Extract the chunks not extracted yet (`rebuild`: all), as a job by default |
| `DELETE /projects/{id}/graph` | Delete the graph (204) |
| `GET /projects/{id}/graph/entities` | Entities, most mentioned first: `q`, `type`, `page`, `page_size` |
| `GET /projects/{id}/graph/entities/{entity}` | An entity, the chunks naming it and its related entities |
| `GET /projects/{id}/graph/entities/{entity}/subgraph` | Its neighbourhood: `hops` (1 or 2), `limit` |
| `GET /projects/{id}/graph/relations` | Relations: `entity_id`, `document_id`, `page`, `page_size` |

## Access groups

Stored groups that document access lists can name. All need an admin key
([Document permissions](../configuration/permissions.md#stored-groups)).

| Endpoint | |
|---|---|
| `PUT /access/groups/{name}` | Create or update a group; `members` replaces its users (201 when new) |
| `GET /access/groups` | List groups with their member counts |
| `GET /access/groups/{name}` | Get a group and its members |
| `DELETE /access/groups/{name}` | Delete a group (204) |
| `POST /access/groups/{name}/members` | Add users |
| `POST /access/groups/{name}/members/remove` | Remove users |
| `GET /access/users/{user_id}/groups` | The stored groups a user is in |

## LLM and evaluation

| Endpoint | |
|---|---|
| `GET /llm/model` | The configured LLM ([LLM](../llm.md)) |
| `POST /llm/check` | Send a one-line JSON request to the LLM: reachable, latency, tokens |
| `POST /projects/{id}/evaluation/questions` | Have the LLM write test questions from sampled chunks ([Evaluation](../evaluation/index.md)) |
| `POST /projects/{id}/evaluate` | Score retrieval configs on test questions |

## Building blocks

| Endpoint | |
|---|---|
| `GET /data/file-types` | File types (and whether each is usable here), chunking strategies, defaults and limits |
| `POST /data/preview` | Chunk one uploaded file without storing it, to try options |
| `GET /data/text-search-languages` | Languages the keyword index can stem |
| `POST /embeddings` | Embed texts as `document` or `query` with the configured model |
| `GET /embeddings/model` | The embedding provider, model and dimension |
| `GET /vectordb/collections` | List collections |
| `POST /vectordb/collections` | Create one, bound to the model or for external vectors ([Vector databases](../configuration/vector-databases.md#the-raw-vector-db-api)) |
| `GET /vectordb/collections/{name}` | Collection info |
| `DELETE /vectordb/collections/{name}` | Delete a collection |
| `POST /vectordb/collections/{name}/records` | Insert records from `text` or precomputed `vector`s |
| `POST /vectordb/collections/{name}/search` | Search by `text` or `vector`, with filters |
| `POST /vectordb/collections/{name}/records/delete` | Delete records by ids or filters |
| `GET /` | App name and version (health check) |

## Status codes

Errors return `{"detail": "..."}` with a readable reason.

| Status | When |
|---|---|
| 400 | Invalid values the schema could not catch, a project with nothing to ask about, or an admin key limited to projects |
| 401 | Authentication is on and the API key is missing, unknown, revoked or expired |
| 403 | The API key's scope is too low or it can't use the project, a key bound to a user sends another identity or uses the job endpoints, or a URL or S3 bucket that is not allowed (private network, `S3_BUCKETS`) |
| 404 | The project, document, job, collection, API key, access group, web page or S3 object does not exist, or the document is hidden from the user asking |
| 409 | A conflict: the project name exists, the document is being processed, the index doesn't match the configured model, no reranker or LLM is configured, a reindex would recreate a shared collection |
| 413 | A file or download over the size limits |
| 422 | Invalid request fields, a file that can't be read, or invalid chunking options |
| 502 | An embedding provider, reranker, LLM, web site or S3 failed. The details are in the server log |
| 500 | An unexpected error. The details are in the server log |

Upload and import endpoints don't fail as a whole because of one file:
each file gets its own `status` and `message` in the response.
