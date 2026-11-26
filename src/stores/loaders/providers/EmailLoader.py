import email
import mailbox
from email import policy
from email.message import EmailMessage

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, decode_bytes
from .HTMLLoader import html_to_markdown

_HEADERS = ("From", "To", "Cc", "Date", "Subject")


class EmailLoader(LoaderInterface):
    """Emails: a single message (.eml) or a mailbox (.mbox, one section per
    message). Each section has the headers and the body (HTML converted to
    Markdown); attachment names are listed, not read."""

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
                              attachments=attachments[:100])


def message_text(message: EmailMessage):
    """(headers + body, attachment file names) of one message."""
    lines = [f"{name}: {message.get(name)}" for name in _HEADERS if message.get(name)]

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
    if names:
        lines.append("Attachments: " + ", ".join(names))
    return clean_text("\n".join(lines) + "\n\n" + clean_text(body)), names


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
        finally:
            message.close()

        lines = [f"{k}: {v}" for k, v in headers.items() if v]
        if names:
            lines.append("Attachments: " + ", ".join(str(n) for n in names))
        text = clean_text("\n".join(lines) + "\n\n" + clean_text(body or ""))
        return self._document([Section(text=text, page=1, title=headers["Subject"] or None)],
                              title=headers["Subject"], author=headers["From"],
                              attachments=[str(n) for n in names][:100])
