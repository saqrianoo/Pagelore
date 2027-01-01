# Metadata and versions

## Your metadata

Every document can carry your own metadata: a JSON object of strings,
numbers, booleans, nulls and lists of those, with at most **64 keys and
16 KB**. Uploads take it as a form field; the other sources take it in the
JSON body.

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@policy.pdf -F metadata='{"team": "hr", "year": 2025, "tags": ["policy"]}'
```

Change it later. By default the new keys are merged, and `null` removes a
key; `"replace_metadata": true` replaces the whole object:

```bash
curl -X PATCH localhost:8000/api/v1/projects/1/documents/7 -H 'Content-Type: application/json' \
     -d '{"metadata": {"year": 2026, "tags": null}}'
```

The same `PATCH` can change a document's `external_id`, and who may see it
(`access`, see [Document permissions](../configuration/permissions.md)).

Pagelore also records its own **document metadata** (`document_metadata`):
the title and author found in the file, the page count, the extractor, the
removed headers and footers, Docling errors, and so on. For emails, chats and
tickets it also has [typed fields](records.md#typed-fields) (`sender`,
`channel`, `status`, `date`, ...), which the filters below read like your
own metadata.

## Filters

Filter on metadata when listing documents (`?metadata=<JSON>`) or when
retrieving (`filters.metadata`). A filter is a MongoDB-style object:

```json
{"team": "hr", "year": {"$gte": 2024}, "$or": [{"tags": "policy"}, {"draft": {"$exists": false}}]}
```

A bare value means "equal", or "contains" for a list field.

| Operator | Meaning |
|---|---|
| `$eq`, `$ne` | Equal, not equal |
| `$in`, `$nin` | One of, none of a list |
| `$gt`, `$gte`, `$lt`, `$lte` | Comparisons (numbers, strings) |
| `$exists` | The key is present (`true`) or absent (`false`) |
| `$and`, `$or` | All, or any, of a list of filters |
| `$not` | The filter does not match |

```bash
curl -G localhost:8000/api/v1/projects/1/documents \
     --data-urlencode 'metadata={"team": "hr", "year": {"$gte": 2024}}'
```

## External ids and versions

Each document has an `external_id`, its key in the project:

| Source | Default `external_id` |
|---|---|
| Upload | The file name (for a file inside an archive, `archive.zip/path/in/archive`) |
| A conversation or ticket of an uploaded [export](records.md#external-ids) | Its own id, such as `jira/ENG-12` |
| Text | The `file_name` |
| Web page | The URL |
| S3 | `s3://bucket/key` |

Set your own (`external_id` on an upload or a text item) to tie a document
to an id in your system.

When you send a document whose `external_id` the project already has:

- **Same content** (same SHA-256 hash): the result is `duplicate` and
  nothing changes.
- **Other content:** it becomes a new **version** (`version` 2, 3, ...).
  Once the new version is indexed, the older versions are **deleted
  completely**: rows, chunks, vectors and files. If indexing fails, the old
  version stays searchable. A new version sent without metadata keeps the
  old version's metadata.

```mermaid
sequenceDiagram
    participant App
    participant P as Pagelore
    App->>P: upload handbook.pdf (v1)
    P-->>App: indexed, version 1
    App->>P: upload handbook.pdf (changed)
    P->>P: index version 2
    P->>P: delete version 1 (rows, vectors, file)
    P-->>App: indexed, version 2, replaces [1]
```

`on_conflict` changes this:

| `on_conflict` | Behaviour |
|---|---|
| `new_version` | The default, as above |
| `skip` | Keep the old version; the result is `skipped` |
| `keep_both` | Keep both versions, both searchable |

The upload result lists the document ids it `replaces`, and search results
show each document's `version`.

## Which document is current

Versions cover one document that changes. Often the old and the new one are
different documents: `travel-2025.pdf` and `travel-2026.pdf`, or a ticket
that overrides a decision in another one. Both stay searchable, and search
results, document lists and documents show two fields to choose by:

**`content_date`** is when the document last changed (`created_at` is when it
was added to Pagelore). It is the first of these that is known, or `null`:

1. Your own metadata: `last_date`, or else `date`, as text, such as
   `"2026-01-12"`.
2. The last message of an email or chat, or a ticket's last update
   ([typed fields](records.md#typed-fields)).
3. The date in the file: the properties of Office, OpenDocument, EPUB and PDF
   files, and the `<meta>` tags of web pages (`modified` in
   `document_metadata`).
4. What S3 or the web server says (`Last-Modified`).

The date in a file is read when the file is. For documents added before
Pagelore read it, [process them again](../reference/api/documents.md) with
`"reload": true`, or set `date` in their metadata. Plain text and Markdown
files have no date of their own.

**`replaced_by`** lists the current documents that replace this one. Pagelore
does not guess it: say it in the metadata of the new document, with
`replaces`, the `external_id` of the old one or a list of them:

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@travel-2026.pdf \
     -F metadata='{"replaces": "travel-2025.pdf", "date": "2026-01-12"}'
```

A search that finds `travel-2025.pdf` now says so:

```json
{"document_id": 31, "file_name": "travel-2025.pdf", "content_date": "2025-01-10T00:00:00Z",
 "replaced_by": [{"document_id": 58, "file_name": "travel-2026.pdf",
                  "content_date": "2026-01-12T00:00:00Z"}]}
```

- Both documents must be in the same project, and the new one indexed.
- When 2026 replaces 2025 and 2025 replaces 2024, 2024 is replaced by 2026.
- A replaced document keeps its rank and is not hidden. To leave it out,
  delete it, or filter on metadata you set.
- A caller who may not see the new document
  ([permissions](../configuration/permissions.md)) is not told about it.
- To take it back, remove the key: `PATCH` the new document with
  `{"metadata": {"replaces": null}}`.
