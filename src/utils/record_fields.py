"""The typed fields of emails, chat conversations and tickets.

Their loaders store them in ``documents.document_metadata``, next to the
title and author. Metadata filters and counts read them like the user's own
metadata; a key the user set wins over the field of the same name."""

RECORD_TYPE = "record_type"
RECORD_TYPES = ("email", "chat", "ticket")

RECORD_FIELDS = (
    RECORD_TYPE,
    # Its own id (a Message-ID, "channel/ts", a ticket key), the id of the
    # conversation it belongs to, and of what it answers (a ticket's parent).
    "record_id", "thread", "parent",
    "channel",
    # Who wrote it (a list when several did), and everyone named on it.
    "sender", "participants",
    # First and last message, or created and last updated: ISO 8601 in UTC.
    "date", "last_date",
    # Tickets.
    "status", "priority", "assignee", "labels", "project", "ticket_type",
    "resolution", "components", "affects_versions", "fix_versions",
)
