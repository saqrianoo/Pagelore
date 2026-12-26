import email
import mailbox
import re
from email import policy
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

from utils.record_fields import RECORD_TYPE

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, decode_bytes
from ..records import addresses, merged_fields, record_fields
from .HTMLLoader import html_to_markdown

_HEADERS = ("From", "To", "Cc", "Date", "Subject")
_MESSAGE_ID = re.compile(r"<([^<>\s]+)>")


class EmailLoader(LoaderInterface):
    """Emails: a single message (.eml) or a mailbox (.mbox, one section per
    message). Each section has the headers and the body (HTML converted to
    Markdown); attachment names are listed, not read. Who wrote and got it,
    when, and the message it answers become typed fields (``records``)."""

    LOADER = LoaderEnums.EMAIL
    EXTENSIONS = ("eml", "mbox", "mbx")
    CONTENT_TYPE = ContentTypeEnums.TEXT
    PAGE_UNIT = PageUnitEnums.MESSAGE
    DESCRIPTION = "Emails (.eml) and mailboxes (.mbox), one section per message"

    def load(self, file_path: str, file_name: str):
        if file_name.lower().endswith((".mbox", ".mbx")):
            box = mailbox.mbox(file_path, factory=None, create=False)
            try:
                messages = [email.message_from_bytes(box.get_bytes(key), policy=policy.default)
                            for key in box.keys()]
            finally:
                box.close()
            if not messages:
                raise LoaderError("The mailbox has no messages.")
        else:
            with open(file_path, "rb") as f:
                messages = [email.message_from_binary_file(f, policy=policy.default)]

        sections = []
        attachments = []
        for number, message in enumerate(messages, start=1):
            text, names = message_text(message)
            attachments.extend(names)
            if text.strip():
                sections.append(Section(text=text, page=number,
                                        title=str(message.get("Subject") or "") or None))
        first = messages[0]
        return self._document(sections, message_count=len(messages),
                              title=str(first.get("Subject") or "") or None,
                              author=str(first.get("From") or "") or None,
                              attachments=attachments[:100],
                              **merged_fields(email_fields(m) for m in messages))


def header(message: Any, name: str) -> str:
    """A header's text on one line; "" when it is missing or unreadable."""
    try:
        return " ".join(str(message.get(name) or "").split())
    except Exception:  # the email package raises all kinds on broken headers
        return ""


def message_ids(value: str) -> List[str]:
    return [i for i in _MESSAGE_ID.findall(value)] or value.split()[:1]


def reply_ids(message: Any) -> Dict[str, Any]:
    """A message's id, the one it answers (``parent``), and all that it says
    come before it, oldest first (``references``)."""
    own = message_ids(header(message, "Message-ID"))
    references = message_ids(header(message, "References"))
    parent = message_ids(header(message, "In-Reply-To"))[:1] or references[-1:]
    return {"record_id": own[0] if own else None, "parent": parent[0] if parent else None,
            "references": references}


def email_fields(message: Any) -> Dict[str, Any]:
    """The typed fields of one message, from its headers."""
    ids = reply_ids(message)
    sender = addresses(header(message, "From"))
    return record_fields({
        RECORD_TYPE: "email", **ids,
        # The first message of the conversation, as far as this one tells.
        "thread": (ids["references"] or [ids["parent"] or ids["record_id"]])[0],
        "sender": sender,
        "participants": [*sender, *addresses(header(message, "To"), header(message, "Cc"))],
        "date": header(message, "Date"), "last_date": header(message, "Date")})


def message_body(message: EmailMessage):
    """(body, attachment file names) of one message."""
    body = ""
    part = message.get_body(preferencelist=("plain", "html")) if hasattr(message, "get_body") \
        else None
    if part is not None:
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            content = decode_bytes(part.get_payload(decode=True) or b"")
        body = html_to_markdown(content)[0] if part.get_content_type() == "text/html" else content

    names = [p.get_filename() for p in message.iter_attachments()
             if p.get_filename()] if hasattr(message, "iter_attachments") else []
    return clean_text(body), names


def message_text(message: EmailMessage):
    """(headers + body, attachment file names) of one message."""
    lines = [f"{name}: {message.get(name)}" for name in _HEADERS if message.get(name)]
    body, names = message_body(message)
    if names:
        lines.append("Attachments: " + ", ".join(names))
    return clean_text("\n".join(lines) + "\n\n" + body), names


class OutlookMsgLoader(LoaderInterface):
    """Outlook .msg files with extract-msg (uv sync --extra outlook).
    extract-msg is GPL-licensed, so it is optional."""

    LOADER = LoaderEnums.OUTLOOK_MSG
    EXTENSIONS = ("msg",)
    CONTENT_TYPE = ContentTypeEnums.TEXT
    PAGE_UNIT = PageUnitEnums.MESSAGE
    REQUIRES = ("extract_msg",)
    EXTRA = "outlook"
    DESCRIPTION = "Outlook messages (needs the outlook extra)"

    def load(self, file_path: str, file_name: str):
        import extract_msg

        try:
            message = extract_msg.openMsg(file_path)
        except Exception as error:
            raise LoaderError(f"The Outlook message could not be read: {error}")
        try:
            headers = {"From": message.sender, "To": message.to, "Cc": message.cc,
                       "Date": message.date, "Subject": message.subject}
            body = message.body
            if not (body or "").strip() and getattr(message, "htmlBody", None):
                body = html_to_markdown(message.htmlBody)[0]
            names = [a.getFilename() for a in getattr(message, "attachments", [])
                     if hasattr(a, "getFilename")]
            fields = outlook_fields(message)
        finally:
            message.close()

        lines = [f"{k}: {v}" for k, v in headers.items() if v]
        if names:
            lines.append("Attachments: " + ", ".join(str(n) for n in names))
        text = clean_text("\n".join(lines) + "\n\n" + clean_text(body or ""))
        return self._document([Section(text=text, page=1, title=headers["Subject"] or None)],
                              title=headers["Subject"], author=headers["From"],
                              attachments=[str(n) for n in names][:100], **fields)


def outlook_fields(message: Any) -> Dict[str, Any]:
    """The typed fields of an Outlook message: from its internet headers, or
    what Outlook stores itself for one that was never sent through them."""
    headers = getattr(message, "header", None)
    fields = email_fields(headers) if headers is not None else {}

    def own(name: str) -> Optional[str]:
        return getattr(message, name, None) or None

    if "record_id" not in fields and own("messageId"):
        fields["record_id"] = (message_ids(str(own("messageId"))) or [None])[0]
    if "parent" not in fields and own("inReplyTo"):
        fields["parent"] = (message_ids(str(own("inReplyTo"))) or [None])[0]
    sender = fields.get("sender") or addresses(own("sender"))
    recipients = fields.get("participants") or \
        [*addresses(own("sender")),
         # Outlook separates recipients with ";".
         *addresses(*str(own("to") or "").split(";"), *str(own("cc") or "").split(";"))]
    date = fields.get("date") or own("date")
    return record_fields({
        RECORD_TYPE: "email", **fields, "sender": sender, "participants": recipients,
        "date": date, "last_date": date,
        "thread": fields.get("thread") or fields.get("parent") or fields.get("record_id")})
