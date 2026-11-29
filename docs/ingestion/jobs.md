# Background jobs

Any request that takes `background: true` returns at once with a `job_id`.
The work then runs as a **job**, stored in Postgres (the `jobs` table). A
restart does not lose it: the job picks up where it stopped.

These requests take `background`:

| Request | Job `kind` |
|---|---|
| `POST /projects/{id}/documents` (form field `background=true`) | `upload` |
| `POST /projects/{id}/documents/text` | `text` |
| `POST /projects/{id}/documents/url` | `url` |
| `POST /projects/{id}/documents/s3` | `s3` |
| `POST /projects/{id}/sync` | `sync` |
| `POST /projects/{id}/reindex` | `reindex` |
| `POST /projects/{id}/documents/{doc}/process` | `process` |

## Follow a job

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@handbook.pdf -F files=@policies.zip -F background=true
```

```jsonc
{
  "project_id": 1,
  "processing": "background",
  "job_id": 42,
  "results": [ /* each file, "created": stored, waiting for the job */ ],
  "counts": {"created": 12}
}
```

Uploads and text are stored before the response, so their results already
list the documents. Web, S3 and sync jobs fetch their content later, so
their `results` are empty until the job runs.

Poll the job:

```bash
curl localhost:8000/api/v1/projects/1/jobs/42
```

```jsonc
{
  "job_id": 42,
  "kind": "upload",
  "status": "running",          // queued, running, succeeded, failed, cancelled
  "progress": {"stage": "processing", "total": 12, "done": 5, "indexed": 5, "failed": 0},
  "attempts": 1,
  "cancel_requested": false,
  "error": null,
  "result": null,               // set when the job ends
  "created_at": "2026-11-29T10:00:00Z",
  "started_at": "2026-11-29T10:00:01Z",
  "finished_at": null
}
```

When the job ends, `result` holds what the same request would have returned
inline: `counts`, one entry per item in `results`, and for web and S3 also
`stats` and `warnings`. A job whose documents fail one by one still
`succeeded`; the failures are in `counts` and in each document's `error`. A
job is `failed` only when it could not run at all (for example, the bucket
was gone), or when a `process` job's document failed. In both cases `error`
says why.

Each document records the job that processed it (`job_id`).

## List and cancel

```bash
# The project's jobs, newest first (page, page_size; filter by status and kind)
curl 'localhost:8000/api/v1/projects/1/jobs?status=running'

# Cancel
curl -X POST localhost:8000/api/v1/projects/1/jobs/42/cancel
```

A queued job is cancelled at once, and its uploaded files are deleted (its
documents stay `pending`). A running job finishes the document it is on,
then stops. It becomes `cancelled`, with a partial `result`; documents
already indexed stay indexed. Cancelling a finished job changes nothing.

Listing and getting jobs needs a `read` key. Cancelling needs `write`. A key
limited to some projects only sees their jobs
([Authentication](../configuration/authentication.md)).

## How jobs run

```mermaid
flowchart LR
    A["request<br/>background: true"] -->|"queued"| Q[("jobs table")]
    Q -->|"claim<br/>FOR UPDATE SKIP LOCKED"| W["worker thread"]
    W -->|"heartbeat, progress"| Q
    W -->|"succeeded / failed / cancelled"| Q
```

- The API process runs `JOB_WORKERS` worker threads (2 by default). Each
  claims the oldest queued job and runs it, one document after another.
  Postgres row locks (`FOR UPDATE SKIP LOCKED`) make sure no job runs
  twice, even with several API processes on one database.
- While a job runs, its worker refreshes the job's heartbeat. If the
  process dies, the heartbeat stops. After `JOB_STALE_SECONDS` another
  worker puts the job back in the queue. Documents it left in `processing`
  go back to `pending`, and documents it already finished are not redone.
- A job interrupted `JOB_MAX_ATTEMPTS` times is marked `failed` instead of
  run again.
- On a normal shutdown, each running job finishes its current document and
  goes back to the queue. That run does not count as an attempt.
- Uploaded files wait in `src/assets/jobs/` (not `/tmp`), so they survive a
  restart. In Docker Compose, this folder is on the `fastapi_data` volume. They are deleted when the job ends. Web, S3 and sync jobs
  download again when they resume; pages and objects already stored are
  `unchanged`.
- Finished jobs are deleted after `JOB_RETENTION_DAYS`.

With `JOB_WORKERS=0`, an API process only queues jobs, and another process
on the same database must run them. That process needs the same
`src/assets/` folder, for the uploaded files.

## Settings

| Setting | Default | |
|---|---|---|
| `JOB_WORKERS` | `2` | Worker threads in the API process. `0`: this process only queues jobs |
| `JOB_POLL_SECONDS` | `2` | How often an idle worker checks the queue. Jobs queued by the same process start at once |
| `JOB_STALE_SECONDS` | `120` | A running job with no heartbeat for this long is taken as dead and queued again |
| `JOB_MAX_ATTEMPTS` | `3` | Runs before an interrupted job is failed instead of queued again |
| `JOB_RETENTION_DAYS` | `14` | Finished jobs are deleted after this many days |
