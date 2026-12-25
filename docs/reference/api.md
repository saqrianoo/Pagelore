# API reference

Everything lives under `/api/v1`. This page covers the conventions every
endpoint shares and lists the endpoints. The pages below describe each
endpoint fully: every parameter, its allowed values and default, the
response, the errors and examples.

| Page | Endpoints |
|---|---|
| [Shared options](api/common.md) | Chunking options, metadata, metadata filters, document access, searching as a user, conflicts, the upload response |
| [Projects](api/projects.md) | Create, list, get, change and delete projects; index status and reindexing |
| [Adding documents](api/ingestion.md) | Upload files, send text, fetch URLs, import from S3, sync |
| [Documents](api/documents.md) | List, get, change, delete, re-process and preview documents; set access in bulk; chunks and parents |
| [Retrieval and reranking](api/retrieval.md) | Search one project or several, every retrieval option; rerank any texts |
| [Knowledge graph](api/graph.md) | Graph status, build, delete; browse entities, neighbourhoods and relations |
| [Jobs](api/jobs.md) | Background jobs: list, poll, cancel; the result of each kind |
| [Authentication and access](api/auth.md) | API keys, `/auth/me`, access groups |
| [LLM and evaluation](api/llm-evaluation.md) | The LLM and its check; test questions and retrieval evaluation |
| [Data, embeddings and vector DB](api/building-blocks.md) | File types, chunking preview, text search languages, embeddings, the raw vector DB API, the health checks |

The running server also documents every field:

- **Swagger UI:** <http://localhost:8000/docs> (click **Authorize** to send a key)
- **ReDoc:** <http://localhost:8000/redoc>
- **OpenAPI schema:** <http://localhost:8000/openapi.json>, for generating
  a client

## Conventions

**Paths** are relative to `/api/v1`. The examples in these pages use:

```bash
BASE=http://localhost:8000/api/v1
KEY=pl_...   # an API key
```

**Authentication.** When [authentication](../configuration/authentication.md)
is on, every endpoint except `GET /` and `GET /health` needs an API key, sent as
`Authorization: Bearer <key>` or `X-API-Key: <key>`. A key has a scope:
`read` for `GET` requests and retrieval, `write` for changes, `admin` for
keys, access groups and the vector DB API. It can also be limited to some
projects, or bound to a user. See [Scopes](api/auth.md#scopes).

**Bodies** are JSON, except file uploads (`POST .../documents` and
`POST /data/preview`), which are `multipart/form-data`. Most JSON bodies
refuse unknown fields (422), so a typo in an option name is an error, not
silently ignored.

**Pagination.** Lists take `page` (from 1) and `page_size` (default 50, at
most 200), and answer with the items plus `total`, `page` and `page_size`.

**Background work.** Ingestion, re-processing, reindexing and graph builds
can run as [jobs](api/jobs.md): send `background: true` and the request
answers 202 with a `job_id` to poll.

**Users.** Documents can carry an [access list](api/common.md#document-access).
Retrieval, document reads and graph browsing then take a `user` (and
`groups`) to answer as that user; see
[Searching as a user](api/common.md#searching-as-a-user).

**Datetimes** are ISO 8601 strings.

## Endpoints

### Projects

| Endpoint | |
|---|---|
| [`POST /projects`](api/projects.md#post-projects) | Create a project |
| [`GET /projects`](api/projects.md#get-projects) | List projects |
| [`GET /projects/{id}`](api/projects.md#get-projectsproject_id) | Get a project |
| [`PATCH /projects/{id}`](api/projects.md#patch-projectsproject_id) | Change its name, description, chunking defaults, keyword language or graph settings |
| [`DELETE /projects/{id}`](api/projects.md#delete-projectsproject_id) | Delete it with everything in it |
| [`GET /projects/{id}/index`](api/projects.md#get-projectsproject_idindex) | Whether its index matches the configured vector DB and model |
| [`POST /projects/{id}/reindex`](api/projects.md#post-projectsproject_idreindex) | Rebuild what is stale or failed |

### Adding documents

| Endpoint | |
|---|---|
| [`POST /projects/{id}/documents`](api/ingestion.md#post-projectsproject_iddocuments) | Upload files (multipart); archives are expanded |
| [`POST /projects/{id}/documents/text`](api/ingestion.md#post-projectsproject_iddocumentstext) | Text, Markdown, HTML or JSON in the body |
| [`POST /projects/{id}/documents/url`](api/ingestion.md#post-projectsproject_iddocumentsurl) | Web pages or files by URL, optionally crawling a site |
| [`POST /projects/{id}/documents/s3`](api/ingestion.md#post-projectsproject_iddocumentss3) | S3 objects by prefix or key |
| [`POST /projects/{id}/sync`](api/ingestion.md#post-projectsproject_idsync) | Re-read web and S3 documents and re-index what changed |

### Documents

| Endpoint | |
|---|---|
| [`GET /projects/{id}/documents`](api/documents.md#get-projectsproject_iddocuments) | List documents, with filters |
| [`GET /projects/{id}/documents/counts`](api/documents.md#get-projectsproject_iddocumentscounts) | Count them by folder, type, month or metadata |
| [`GET /projects/{id}/documents/{doc}`](api/documents.md#get-projectsproject_iddocumentsdocument_id) | Get a document, optionally with its text |
| [`PATCH /projects/{id}/documents/{doc}`](api/documents.md#patch-projectsproject_iddocumentsdocument_id) | Change its metadata, external id or access |
| [`PUT /projects/{id}/documents/access`](api/documents.md#put-projectsproject_iddocumentsaccess) | Set the access of many documents |
| [`DELETE /projects/{id}/documents/{doc}`](api/documents.md#delete-projectsproject_iddocumentsdocument_id) | Delete it |
| [`POST /projects/{id}/documents/{doc}/process`](api/documents.md#post-projectsproject_iddocumentsdocument_idprocess) | Re-chunk it with other options |
| [`POST /projects/{id}/documents/{doc}/preview`](api/documents.md#post-projectsproject_iddocumentsdocument_idpreview) | Show how other options would chunk it |
| [`GET /projects/{id}/documents/{doc}/chunks`](api/documents.md#get-projectsproject_iddocumentsdocument_idchunks) | Its chunks |
| [`GET /projects/{id}/documents/{doc}/parents`](api/documents.md#get-projectsproject_iddocumentsdocument_idparents) | Its parent chunks |

### Retrieval and reranking

| Endpoint | |
|---|---|
| [`POST /projects/{id}/retrieve`](api/retrieval.md#post-projectsproject_idretrieve) | The most relevant chunks of a project, with citations |
| [`POST /retrieve`](api/retrieval.md#post-retrieve) | The same across several projects |
| [`POST /rerank`](api/retrieval.md#post-rerank) | Rerank any list of texts |
| [`GET /rerank/model`](api/retrieval.md#get-rerankmodel) | The configured reranker |

### Knowledge graph

| Endpoint | |
|---|---|
| [`GET /projects/{id}/graph`](api/graph.md#get-projectsproject_idgraph) | Settings, size and pending chunks |
| [`POST /projects/{id}/graph/build`](api/graph.md#post-projectsproject_idgraphbuild) | Extract entities and relations |
| [`DELETE /projects/{id}/graph`](api/graph.md#delete-projectsproject_idgraph) | Delete the graph |
| [`GET /projects/{id}/graph/entities`](api/graph.md#get-projectsproject_idgraphentities) | Search and list entities |
| [`GET /projects/{id}/graph/entities/{entity}`](api/graph.md#get-projectsproject_idgraphentitiesentity_id) | An entity, its mentions and related entities |
| [`GET /projects/{id}/graph/entities/{entity}/subgraph`](api/graph.md#get-projectsproject_idgraphentitiesentity_idsubgraph) | Its neighbourhood, to draw |
| [`GET /projects/{id}/graph/relations`](api/graph.md#get-projectsproject_idgraphrelations) | Relations, by entity or document |

### Jobs

| Endpoint | |
|---|---|
| [`GET /projects/{id}/jobs`](api/jobs.md#get-projectsproject_idjobs) | List jobs |
| [`GET /projects/{id}/jobs/{job}`](api/jobs.md#get-projectsproject_idjobsjob_id) | Get a job with its progress and result |
| [`POST /projects/{id}/jobs/{job}/cancel`](api/jobs.md#post-projectsproject_idjobsjob_idcancel) | Cancel a job |

### Authentication and access groups

| Endpoint | |
|---|---|
| [`GET /auth/me`](api/auth.md#get-authme) | The current key: scope, projects, user |
| [`POST /auth/keys`](api/auth.md#post-authkeys) | Create a key (admin) |
| [`GET /auth/keys`](api/auth.md#get-authkeys) | List keys (admin) |
| [`GET /auth/keys/{key}`](api/auth.md#get-authkeyskey_id) | Get a key (admin) |
| [`DELETE /auth/keys/{key}`](api/auth.md#delete-authkeyskey_id) | Revoke a key (admin) |
| [`PUT /access/groups/{name}`](api/auth.md#put-accessgroupsname) | Create or update a group (admin) |
| [`GET /access/groups`](api/auth.md#get-accessgroups) | List groups (admin) |
| [`GET /access/groups/{name}`](api/auth.md#get-accessgroupsname) | Get a group with its members (admin) |
| [`DELETE /access/groups/{name}`](api/auth.md#delete-accessgroupsname) | Delete a group (admin) |
| [`POST /access/groups/{name}/members`](api/auth.md#post-accessgroupsnamemembers) | Add users (admin) |
| [`POST /access/groups/{name}/members/remove`](api/auth.md#post-accessgroupsnamemembersremove) | Remove users (admin) |
| [`GET /access/users/{user_id}/groups`](api/auth.md#get-accessusersuser_idgroups) | A user's stored groups (admin) |

### LLM and evaluation

| Endpoint | |
|---|---|
| [`GET /llm/model`](api/llm-evaluation.md#get-llmmodel) | The configured LLM |
| [`POST /llm/check`](api/llm-evaluation.md#post-llmcheck) | Test the LLM: reachable, latency, tokens |
| [`POST /projects/{id}/evaluation/questions`](api/llm-evaluation.md#post-projectsproject_idevaluationquestions) | Generate test questions |
| [`POST /projects/{id}/evaluate`](api/llm-evaluation.md#post-projectsproject_idevaluate) | Score retrieval configs on test questions |

### Data, embeddings and vector DB

| Endpoint | |
|---|---|
| [`GET /`](api/building-blocks.md#get) | App name and version (liveness check, no key needed) |
| [`GET /health`](api/building-blocks.md#get-health) | Readiness: Postgres and the vector DB answer; 503 when not (no key needed) |
| [`GET /data/file-types`](api/building-blocks.md#get-datafile-types) | File types, chunking strategies, defaults, limits |
| [`GET /data/text-search-languages`](api/building-blocks.md#get-datatext-search-languages) | Languages the keyword index can use |
| [`POST /data/preview`](api/building-blocks.md#post-datapreview) | Chunk one file without storing it |
| [`GET /embeddings/model`](api/building-blocks.md#get-embeddingsmodel) | The embedding model |
| [`POST /embeddings`](api/building-blocks.md#post-embeddings) | Embed texts |
| [`GET /vectordb/collections`](api/building-blocks.md#get-vectordbcollections) | List collections (admin) |
| [`POST /vectordb/collections`](api/building-blocks.md#post-vectordbcollections) | Create a collection (admin) |
| [`GET /vectordb/collections/{name}`](api/building-blocks.md#get-vectordbcollectionscollection_name) | Collection info (admin) |
| [`DELETE /vectordb/collections/{name}`](api/building-blocks.md#delete-vectordbcollectionscollection_name) | Delete a collection (admin) |
| [`POST /vectordb/collections/{name}/records`](api/building-blocks.md#post-vectordbcollectionscollection_namerecords) | Insert records (admin) |
| [`POST /vectordb/collections/{name}/search`](api/building-blocks.md#post-vectordbcollectionscollection_namesearch) | Search records (admin) |
| [`POST /vectordb/collections/{name}/records/delete`](api/building-blocks.md#post-vectordbcollectionscollection_namerecordsdelete) | Delete records (admin) |

## Status codes

Errors return `{"detail": "..."}` with a readable reason. Validation
errors (422) list each invalid field in `detail`.

| Status | When |
|---|---|
| 200 | Success |
| 201 | Created: a project, an API key, a collection, a new access group |
| 202 | Accepted: the work runs as a background job; poll the `job_id` |
| 204 | Success with no body (deletes) |
| 400 | Invalid values the schema could not catch, a project with nothing to ask about, an admin key limited to projects |
| 401 | Authentication is on and the API key is missing, unknown, revoked or expired |
| 403 | The key's scope is too low or it can't use the project, a key bound to a user sends another identity or uses the jobs or graph build endpoints, or a URL or S3 bucket that is not allowed (private network, `S3_BUCKETS`) |
| 404 | The project, document, job, collection, API key, access group, entity, web page or S3 object does not exist, or the document is hidden from the user asking |
| 409 | A conflict: the project name exists, the document is being processed, the index doesn't match the configured model, no reranker or LLM is configured, the graph is not enabled or a build is already running, a reindex would recreate a shared collection |
| 413 | A file or download over the size limits |
| 422 | Invalid request fields, a file that can't be read, or invalid chunking options |
| 500 | An unexpected error. The details are in the server log |
| 502 | An embedding provider, reranker, LLM, web site, S3 or the GLiNER model failed. The details are in the server log |
| 503 | Listing documents with the `stale` filter while the vector DB can't be reached |

Upload and import endpoints don't fail as a whole because of one file:
each file gets its own `status` and `message` in the
[response](api/common.md#upload-and-import-response).
