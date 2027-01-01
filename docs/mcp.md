# MCP server

Pagelore is also an [MCP](https://modelcontextprotocol.io) server, so AI
agents and assistants (Claude Code, Claude Desktop, Cursor, VS Code, your own
agent) can search your documents as a tool. It is part of the API, at:

```
http://localhost:8000/mcp
```

It uses the Streamable HTTP transport and starts with the app: there is
nothing else to install or run. Each request stands on its own (stateless),
so any replica can answer it.

## Tools

| Tool | Does | Needs |
|---|---|---|
| `list_projects` | The projects the caller can use | `read` |
| `search` | The passages most relevant to a query, each with its citation. Without `project_ids` it searches every project the caller can use (up to 20) | `read` |
| `list_documents` | Every document of a project that matches the filters, or how many there are of each kind | `read` |
| `read_document` | A document's extracted text, a part at a time, from its start or from a page | `read` |
| `add_text` | Add a text, Markdown or HTML document (chunked and indexed at once) | `write` |
| `add_urls` | Import web pages or files from URLs; `background` for whole sites | `write` |
| `get_job` | The progress of a background import | `read` |

### Search options

| Option | Default | |
|---|---|---|
| `project_ids` | every project | The projects to search (up to 20) |
| `top_k` | `5` | Passages to return, up to 50 |
| `mode` | `hybrid` | `vector` (meaning), `keyword` (exact words) or `hybrid` (both). The REST API's default is `vector` |
| `rerank` | the server's `RERANK_BY_DEFAULT` | `true` puts the best matches in a more accurate order. Needs a [reranker](retrieval/reranking.md) on the server |
| `short` | `false` | Return about 300 characters of each passage, around the words of the query |
| `max_per_document` | no limit | At most this many passages from one document |
| `neighbors` | `0` | Add this many chunks before and after each passage. Ignored with `short` |
| `document_ids`, `file_extensions`, `sources` | all | Only these documents, file types, or sources (`upload`, `text`, `url`, `s3`) |
| `folder` | all | Only documents below this [folder](reference/api/documents.md#folders), at any depth |
| `created_after`, `created_before` | any time | When the document was added to Pagelore, as an ISO 8601 date or time |
| `metadata` | none | A [metadata filter](retrieval/index.md#filters), e.g. `{"team": "legal", "year": {"$gte": 2024}}` |
| `user`, `groups` | none | Only what this user or these groups may see |

Results are compact JSON text. Each has its `citation`, `text`, `score` and
ids, and `documents` lists the dates, source and metadata of every document
found. `content_date` and `replaced_by` tell which one is
[current](#which-document-is-current); with `short` they are in each result.

For a question that needs several documents, an agent can look wide first and
then read closely:

1. `search` with `short: true`, `top_k: 20` and `max_per_document: 1` shows 20
   different documents for few tokens.
2. `search` again with the `document_ids` that matter returns their full
   passages, or `read_document` reads a whole document.

For query transformations, the knowledge graph and fine-tuning (`alpha`,
`rerank_candidates`, ...), use the [REST API](reference/api/retrieval.md).

### Listing and counting documents

`search` returns the best matches, so it can miss some documents when a
question is about all of them ("list every contract with Acme", "how many
incidents in May?"). `list_documents` returns every match, page by page, with
the `total`:

| Option | Default | |
|---|---|---|
| `project_id` | required | |
| `count_by` | none | Return counts instead of documents: by `folder`, `source`, `file_extension`, `month`, `metadata` (the keys in use) or `metadata.<key>` (its values) |
| `folder` | all | Only documents below this [folder](reference/api/documents.md#folders) |
| `file_extensions`, `sources`, `created_after`, `created_before`, `metadata` | all | As for `search` |
| `status` | all | `pending`, `processing`, `indexed` or `failed` |
| `page`, `page_size` | `1`, `50` | Up to 100 documents a page |
| `user`, `groups` | none | Only what this user or these groups may see |

An agent that does not know a project can start with `count_by: "folder"` or
`count_by: "metadata"`, then list or `search` only what it finds. To save tokens, a
listed document leaves out its `status` when it is indexed, its `version`
when it is the first, and its `external_id` when it repeats the name or URL.

### Reading a document

`read_document` returns the text with a heading per section (`## Page 3 ·
Title`), about `max_tokens` at a time, so a long document does not fill the
model's context:

| Option | Default | |
|---|---|---|
| `project_id`, `document_id` | required | |
| `max_tokens` | `5000` | About the most tokens of text to return, from 100 to 50,000 |
| `start` | `0` | Where to read on: the `next_start` of the part before |
| `page` | none | Start at this page (or slide, sheet, message), such as one a citation names. Not together with `start` |
| `user`, `groups` | none | Only if this user or these groups may see it |

While there is more, the answer has a `next_start`; without one, the part
reaches the end of the document. `total_tokens` is the size of the whole
document, so an agent can decide whether to read on or to `search` inside it
with `document_ids`. A part ends at the end of a page, paragraph, line or
sentence when there is one near the limit. A part that starts inside a section
repeats its heading, marked `(continued)`.

Tokens are estimated, since every model counts them in its own way: leave
some room when a limit is strict.

### Which document is current

When documents disagree (last year's policy and this year's, two reports with
different numbers), the agent needs to know which one to believe. `search`,
`list_documents` and `read_document` show two fields for that, when they are
known:

| Field | |
|---|---|
| `content_date` | When the document last changed. `created_at` is only when it was added to Pagelore |
| `replaced_by` | The current documents that replace it: `document_id`, `file_name`, `content_date`. With `short`, only their ids |

```json
{"citation": "travel-2025.pdf, page 2", "text": "The hotel limit is 120 EUR...",
 "project_id": 1, "document_id": 31, "content_date": "2025-01-10T00:00:00Z", "replaced_by": [58]}
```

A replaced document is still found, so an agent can also say what changed:
the server's instructions tell it to answer from the current document, and
`search` with `document_ids: [58]` finds the new answer.

Dates are read from your metadata, messages and tickets, the file, or its
server; `replaced_by` only from the `replaces` metadata you set. See
[Which document is current](ingestion/metadata.md#which-document-is-current).

### Emails, chats and tickets

The `metadata` filter and `count_by` also read the
[typed fields](ingestion/records.md#typed-fields) of emails, Slack threads
and tickets, so an agent can answer "what did Ann write in #eng in May?"
or "how many tickets are open?" exactly:

| Question | |
|---|---|
| Ann's messages in #eng since May | `search` with `metadata: {"channel": "eng", "sender": "Ann Lee", "last_date": {"$gte": "2024-05-01"}}` |
| Tickets per status | `list_documents` with `metadata: {"record_type": "ticket"}` and `count_by: "metadata.status"` |
| The sub-tickets of ENG-1 | `list_documents` with `metadata: {"parent": "ENG-1"}` |

Results show these fields in `metadata`, without `participants`, and without
`last_date` when it is the `content_date`.

## Authentication

The MCP endpoint follows the same [authentication](configuration/authentication.md)
as the REST API:

- **`AUTH_ENABLED=false`:** no key is needed, and every tool can be used.
- **`AUTH_ENABLED=true`:** requests need an API key, in
  `Authorization: Bearer <key>` or `X-API-Key: <key>`. Without one, or with a
  wrong one, the endpoint answers `401` before any tool runs.

Each tool calls the REST API with the caller's key, so every rule of the
key applies:

- **Scope:** a `read` key can list, search and read; `add_text` and
  `add_urls` need a `write` key (they answer
  `403: This key has the 'read' scope; this endpoint needs 'write'.`).
- **Projects:** a key limited to projects only lists and searches those.
- **Bound users:** a key bound to a user only finds the documents that user
  may see ([document permissions](configuration/permissions.md)), and can't
  pass another `user`. Give each end user's agent a key bound to them.

A key with the `read` scope is enough for an assistant that only searches.

## Connect a client

Replace the key with one of yours, or drop the header when authentication is
off.

=== "Claude Code"

    ```bash
    claude mcp add --transport http pagelore http://localhost:8000/mcp \
      --header "Authorization: Bearer $PAGELORE_KEY"
    ```

=== "Cursor"

    `.cursor/mcp.json` in the project, or `~/.cursor/mcp.json`:

    ```json
    {
      "mcpServers": {
        "pagelore": {
          "url": "http://localhost:8000/mcp",
          "headers": { "Authorization": "Bearer pl_..." }
        }
      }
    }
    ```

=== "VS Code"

    `.vscode/mcp.json`:

    ```json
    {
      "servers": {
        "pagelore": {
          "type": "http",
          "url": "http://localhost:8000/mcp",
          "headers": { "Authorization": "Bearer pl_..." }
        }
      }
    }
    ```

=== "Claude Desktop"

    Claude Desktop starts local MCP servers as commands, so connect through
    [`mcp-remote`](https://www.npmjs.com/package/mcp-remote) (needs Node.js),
    in `claude_desktop_config.json`:

    ```json
    {
      "mcpServers": {
        "pagelore": {
          "command": "npx",
          "args": ["mcp-remote", "http://localhost:8000/mcp",
                   "--header", "Authorization: Bearer pl_..."]
        }
      }
    }
    ```

=== "Python"

    With the official SDK (`pip install "mcp>=2"`):

    ```python
    import asyncio

    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client


    async def main():
        http = httpx2.AsyncClient(headers={"Authorization": "Bearer pl_..."}, timeout=60)
        async with Client(streamable_http_client("http://localhost:8000/mcp",
                                                 http_client=http)) as client:
            result = await client.call_tool("search", {"query": "visa fees", "top_k": 3})
            print(result.content[0].text)

    asyncio.run(main())
    ```

## Settings

| Setting | Default | |
|---|---|---|
| `MCP_ENABLED` | `true` | Serve `/mcp`. `false` answers `404` there |
| `MCP_ALLOWED_HOSTS` | empty | `Host` headers MCP requests may carry, comma-separated (`pagelore.example.com,localhost:*`; `*` = any) |

`MCP_ALLOWED_HOSTS` protects a server without keys from
[DNS rebinding](https://en.wikipedia.org/wiki/DNS_rebinding), where a web page
in your browser reaches a server on your machine through its own host name.
When it is empty:

- **Authentication off:** only `localhost`, `127.0.0.1` and `[::1]` are
  accepted; any other `Host` gets `421`. To reach a server without keys by
  another name (a Docker service name, a LAN address), list it.
- **Authentication on:** any host is accepted, since a key is needed anyway.

Requests that send an `Origin` header (browsers) must come from one of the
same hosts.
