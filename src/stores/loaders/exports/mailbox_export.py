import email
import hashlib
import mailbox
from email import policy
from email.parser import BytesHeaderParser
from typing import Dict, Iterator, List

from utils.record_fields import RECORD_TYPE

from ..providers.EmailLoader import header, message_body, reply_ids
from ..records import utc_date
from .ExportReader import ExportedDocument, name_part


def mailbox_documents(path: str) -> Iterator[ExportedDocument]:
    """A document per conversation of a .mbox: the messages that answer each
    other (Message-ID, In-Reply-To, References), oldest first."""
    box = mailbox.mbox(path, factory=None, create=False)
    try:
        for keys, ids in _conversations(box):
            yield _document(box, keys, ids)
    finally:
        box.close()


def _conversations(box: mailbox.mbox) -> List[tuple]:
    """``(message keys, their ids)`` of each conversation, from the headers
    alone."""
    parser = BytesHeaderParser(policy=policy.default)
    group: Dict[str, str] = {}  # message id -> another id of its conversation

    def root(message_id: str) -> str:
        while group.setdefault(message_id, message_id) != message_id:
            group[message_id] = group[group[message_id]]
            message_id = group[message_id]
        return message_id

    messages: Dict[str, tuple] = {}
    for position, key in enumerate(box.keys()):
        raw = box.get_bytes(key)
        message = parser.parsebytes(raw)
        ids = reply_ids(message)
        ids["record_id"] = ids["record_id"] or hashlib.sha256(raw).hexdigest()[:32]
        for other in (ids["parent"], *ids["references"]):
            if other:
                group[root(other)] = root(ids["record_id"])
        # (Gmail writes a message once per label in some exports.)
        date = utc_date(header(message, "Date")) or "9999"
        messages.setdefault(ids["record_id"], (date, position, key, ids))

    conversations: Dict[str, List[tuple]] = {}
    for message_id, message in messages.items():
        conversations.setdefault(root(message_id), []).append(message)
    return [([m[2] for m in sorted(c, key=lambda m: m[:2])], min(c, key=lambda m: m[:2])[3])
            for c in conversations.values()]


def _document(box: mailbox.mbox, keys: list, ids: dict) -> ExportedDocument:
    """The conversation, named after its first message in this mailbox. When
    that one answers a message the mailbox does not have, ``parent`` and
    ``thread`` tell."""
    external_id = f"mail/{ids['record_id']}"
    try:
        messages = []
        for key in keys:
            message = email.message_from_bytes(box.get_bytes(key), policy=policy.default)
            body, attachments = message_body(message)
            fields = {"sender": header(message, "From"), "to": header(message, "To"),
                      "cc": header(message, "Cc"), "date": header(message, "Date"),
                      "subject": header(message, "Subject"), "attachments": attachments,
                      "text": body}
            messages.append({k: v for k, v in fields.items() if v})
    except Exception as error:  # the email package raises all kinds on broken messages
        return ExportedDocument("message.json", external_id,
                                error=f"The message can not be read: {error}")
    title = messages[0].get("subject") or "No subject"
    day = (utc_date(messages[0].get("date")) or "")[:10]
    record = {RECORD_TYPE: "email", "record_id": ids["record_id"],
              "thread": (ids["references"] or [ids["parent"] or ids["record_id"]])[0],
              "parent": ids["parent"], "title": title, "messages": messages}
    return ExportedDocument(f"{day} {name_part(title)}".strip() + ".json", external_id,
                            {k: v for k, v in record.items() if v})
