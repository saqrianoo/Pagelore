# Emails, chats and tickets

Pagelore reads emails, Slack threads and tickets as conversations, and keeps
who wrote them, when, in which channel or thread, and their status as
**typed fields**. You can filter, search and count by them, with nothing to
set up.

```bash
# Upload an export: every conversation and ticket becomes a document
curl -X POST localhost:8000/api/v1/projects/1/documents \
     -F files=@slack-export.zip -F files=@inbox.mbox -F files=@jira.csv -F background=true

# Tickets that are not done
curl -G localhost:8000/api/v1/projects/1/documents \
     --data-urlencode 'metadata={"record_type": "ticket", "status": {"$ne": "Done"}}'

# How many conversations each channel has
curl -G localhost:8000/api/v1/projects/1/documents/counts -d by=metadata.channel
```

## What is read

| Upload | Becomes |
|---|---|
| Slack export (the ZIP a workspace owner downloads) | A document per thread, read from all its days, and one per channel and day for the messages outside threads |
| Mailbox (`.mbox`) | A document per conversation: the messages that answer each other. Copies of a message are read once |
| Jira CSV export, Linear CSV export | A document per ticket, with its description and, from Jira, its comments |
| JSON list of issues from the Jira, Linear or GitHub API (or `gh issue list --json`) | A document per ticket, with its comments if they are in it |
| One email (`.eml`, `.msg`), or the JSON of one issue | One document, with the typed fields |

Exports are found by their content, not by a setting: any other ZIP, CSV or
JSON file is read as before. Exports inside a ZIP or TAR are split too,
except a Slack export's own ZIP inside another archive (nested archives are
skipped).

Only **uploads** are split. A mailbox or a ticket list imported from S3 or a
URL stays one document.

| Setting | Default | |
|---|---|---|
| `SPLIT_EXPORTS` | `true` | `false`: exports are read like any other file (a mailbox is one document, a CSV is a table) |
| `EXPORT_MAX_DOCUMENTS` | `10000` | Most conversations and tickets per request. The result says how many were left out |

A large export takes a while to embed: use `background=true`.

!!! warning "Private conversations"

    A Slack export can hold private channels and direct messages. All its
    documents get the upload's `access`
    ([Document permissions](../configuration/permissions.md)); Pagelore does
    not copy who could see them in Slack.

## Typed fields

| Field | Email | Chat | Ticket |
|---|---|---|---|
| `record_type` | `email` | `chat` | `ticket` |
| `record_id` | Message-ID | `channel/time` of the first message, or `channel/day` | Key: `ENG-12`, `owner/repo#12` |
| `thread` | The first message of the conversation | The thread's first message | The ticket |
| `parent` | The message it answers | The thread's first message, when the export has only its replies | The parent ticket or epic |
| `channel` | | Channel name, or `DM: ...` | |
| `sender` | Address of who wrote it | Name of who wrote it | Reporter |
| `participants` | Everyone in From, To and Cc | Everyone who wrote | Reporter, assignee, commenters |
| `date`, `last_date` | First and last message | First and last message | Created, last updated |
| `status`, `priority`, `assignee`, `labels`, `project`, `ticket_type` | | | As in the tracker |

- **Dates** are ISO 8601 in UTC (`2024-01-05T09:12:00Z`), so
  `{"date": {"$gte": "2024-01-05"}}` compares them in order. A date without
  a time zone is read as UTC, and one that could mean two days (`01/02/2024`)
  is left out.
- **Several values:** `sender` is a list when several people wrote, and
  `participants` and `labels` always are. A bare value matches a list that contains it.
- **Email addresses** are in lower case.
- **Links:** the links between tickets ("blocks ENG-3") are in the text,
  not in a field.

The fields are in the document's `document_metadata`. Filters
(`metadata`), counts (`metadata.<key>`) and the [MCP tools](../mcp.md) read
them like [your own metadata](metadata.md#filters). If you set a key with
the same name, yours wins.

To follow a reply to what it answers, filter on `record_id` with its
`parent`; for everything in a conversation, filter on `thread`.

## External ids

| Export | `external_id` |
|---|---|
| Slack | `slack/<team id>/<channel>/<time or day>` |
| Mailbox | `mail/<Message-ID>` |
| Jira, Linear | `jira/ENG-12`, `linear/ENG-12` |
| GitHub | `github/owner/repo/12` |

- **Uploading a newer export** replaces the conversations and tickets that
  changed, and reports the rest as `duplicate`. Those missing from it stay.
- **Folders:** `folder: "slack/T1/eng"` is one channel
  ([Folders](../reference/api/documents.md#folders)).
- **Your prefix:** an `external_id` sent with a mailbox, CSV or JSON export
  goes in front: `acme` gives `acme/jira/ENG-12`. Use it for two Jira sites
  with the same keys.

## Your own records

Any app can send conversations and tickets as JSON, with
[`POST /documents/text`](sources.md#text-and-json) or as `.json` files:

```bash
curl -X POST localhost:8000/api/v1/projects/1/documents/text -H 'Content-Type: application/json' \
     -d '{"items": [{"external_id": "teams/eng/991", "json": {
            "record_type": "chat", "record_id": "991", "channel": "eng",
            "title": "Deploy failed",
            "messages": [
              {"sender": "Ann Lee", "date": "2024-01-05T09:12:00Z", "text": "The deploy failed."},
              {"sender": "Bob", "date": "2024-01-05T09:15:00Z", "text": "Rolling back."}]}}]}'
```

`record_type` (`email`, `chat` or `ticket`) is required, and so is a text:
`text`, `messages`, or a ticket's `title`. Everything else is optional: the
fields above, `title`, and for a ticket `links` (a list of strings). A message has `text`, `sender`,
`date` and `attachments` (names), and for an email also `to`, `cc` and
`subject`. `sender`, `participants` and the dates are filled in from the
messages when you leave them out.

## Documents added before

Emails ingested before this version have no typed fields until they are
[processed again](index.md#re-processing-a-stored-document) with
`reload`. A mailbox or CSV that was one document stays; upload the file
again to get its conversations or tickets, then delete the old document.
