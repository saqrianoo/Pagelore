from typing import Iterator, Optional

from .ExportReader import ExportedDocument
from .SlackExport import SlackExport
from .mailbox_export import mailbox_documents
from .ticket_export import csv_tickets, json_tickets


def open_export(path: str, file_name: str) -> Optional[Iterator[ExportedDocument]]:
    """The documents of a mailbox or a ticket export; None for any other
    file. (A Slack export is a ZIP: ``SlackExport``.)"""
    extension = file_name.lower().rsplit(".", 1)[-1]
    if extension in ("mbox", "mbx"):
        return mailbox_documents(path)
    if extension == "csv":
        return csv_tickets(path)
    if extension == "json":
        return json_tickets(path)
    return None
