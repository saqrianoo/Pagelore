"""The date a file itself gives for its last change: the properties of Office,
OpenDocument, EPUB and PDF files, and the meta tags of web pages. Read here
and not in each loader, so it does not depend on the extractor."""
import logging
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Optional

from utils.dates import utc_date

OFFICE_EXTENSIONS = frozenset(
    ("docx", "docm", "dotx", "dotm", "pptx", "pptm", "ppsx", "ppsm", "potx", "potm",
     "xlsx", "xlsm", "xltx", "xltm"))
OPENDOCUMENT_EXTENSIONS = frozenset(("odt", "ott", "odp", "otp", "ods", "ots"))
HTML_EXTENSIONS = frozenset(("html", "htm", "xhtml", "shtml"))

# The dates inside the blank templates of python-docx and python-pptx: every
# file these libraries create has them.
TEMPLATE_DATES = ("2013-12-23T23:15:00Z", "2013-01-27T09:14:16Z", "2013-01-27T09:15:58Z")
# Earlier ones are an empty clock (1601, 1970, 1980), not a date.
EARLIEST = "1981"
MAX_XML_BYTES = 1_000_000
HTML_HEAD_BYTES = 500_000

# Best first. Names and properties are compared in lower case.
_HTML_NAMES = ("article:modified_time", "og:updated_time", "datemodified", "dcterms.modified",
               "dc.date.modified", "last-modified", "article:published_time", "datepublished",
               "dcterms.date", "dc.date", "date")
_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"

logger = logging.getLogger("pagelore.loaders")


def file_modified(file_path: str, extension: str) -> Optional[str]:
    """When the file says it last changed (``utc_date`` format); None when it
    does not say, or says what can't be true."""
    try:
        if extension in OFFICE_EXTENSIONS:
            dates = _xml_dates(_member(file_path, "docProps/core.xml"), "modified", "created")
        elif extension in OPENDOCUMENT_EXTENSIONS:
            dates = _xml_dates(_member(file_path, "meta.xml"), "date", "creation-date")
        elif extension == "epub":
            dates = _epub_dates(file_path)
        elif extension == "pdf":
            dates = _pdf_dates(file_path)
        elif extension in HTML_EXTENSIONS:
            dates = _html_dates(file_path)
        else:
            return None
    except Exception as error:  # the date is extra: its absence must not fail the document
        logger.debug(f"No date read from a .{extension} file: {type(error).__name__}: {error}")
        return None
    return next((date for date in map(_plausible, dates) if date), None)


def _plausible(value: Any) -> Optional[str]:
    date = utc_date(value)
    now = utc_date(datetime.now(timezone.utc))
    return date if date and EARLIEST < date <= now and date not in TEMPLATE_DATES else None


def _member(file_path: str, name: str) -> bytes:
    with zipfile.ZipFile(file_path) as archive, archive.open(name) as member:
        return member.read(MAX_XML_BYTES)


def _xml_dates(data: bytes, *names: str) -> list:
    """The text of the elements with these names, in this order."""
    found = {}
    for element in ET.fromstring(data).iter():
        found.setdefault(str(element.tag).rpartition("}")[2], element.text)
    return [found.get(name) for name in names]


def _epub_dates(file_path: str) -> list:
    container = ET.fromstring(_member(file_path, "META-INF/container.xml"))
    path = container.find(f".//{_CONTAINER}rootfile").get("full-path")
    package = ET.fromstring(_member(file_path, posixpath.normpath(path)))
    return [element.text for element in package.iter()
            if element.get("property") == "dcterms:modified"]


def _pdf_dates(file_path: str) -> list:
    from pypdf import PdfReader

    info = PdfReader(file_path).metadata
    dates = []
    for name in ("modification_date", "creation_date"):
        try:
            dates.append(getattr(info, name, None))
        except ValueError:  # not written the way PDF dates are
            continue
    return dates


class _MetaTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        attrs = dict(attrs)
        for key in ("property", "name", "itemprop", "http-equiv"):
            if attrs.get(key) and attrs.get("content"):
                self.found.setdefault(attrs[key].strip().lower(), attrs["content"])


def _html_dates(file_path: str) -> list:
    with open(file_path, "rb") as f:
        head = f.read(HTML_HEAD_BYTES)
    # The names and dates are ASCII in every encoding but UTF-16.
    encoding = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "latin-1"
    page = head.decode(encoding, errors="replace")
    tags = _MetaTags()
    for tag in re.findall(r"<meta\b[^>]{0,2000}>", page, re.IGNORECASE):
        tags.feed(tag)
    return [tags.found.get(name) for name in _HTML_NAMES]
