"""When a document's content last changed: the dates in files, and which of
a document's dates counts."""
import io
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from stores.loaders.file_dates import file_modified
from utils.dates import content_date

CORE = ('<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
        'core-properties" xmlns:dcterms="http://purl.org/dc/terms/">{}</cp:coreProperties>')
MODIFIED = "<dcterms:modified>{}</dcterms:modified>"
CREATED = "<dcterms:created>{}</dcterms:created>"


def zipped(**members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name.replace("__", "/"), data)
    return buffer.getvalue()


@pytest.fixture
def modified(tmp_path):
    def read(data, extension):
        path = tmp_path / f"file.{extension}"
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return file_modified(str(path), extension)
    return read


def office(*elements):
    return zipped(**{"docProps/core.xml": CORE.format("".join(elements))})


def test_office_files(modified):
    both = office(CREATED.format("2024-01-01T08:00:00Z"), MODIFIED.format("2026-03-12T10:30:00Z"))
    for extension in ("docx", "pptx", "xlsx"):
        assert modified(both, extension) == "2026-03-12T10:30:00Z"
    assert modified(office(CREATED.format("2024-01-01T08:00:00Z")), "docx") == \
        "2024-01-01T08:00:00Z"
    # An impossible change date: the creation date is the next best.
    for wrong in ("2999-01-01T00:00:00Z", "1980-01-01T00:00:00Z", "soon", ""):
        assert modified(office(CREATED.format("2024-01-01T08:00:00Z"), MODIFIED.format(wrong)),
                        "docx") == "2024-01-01T08:00:00Z"
    for broken in (b"", b"not a zip", zipped(other="x"), office("<open>")):
        assert modified(broken, "docx") is None


def test_the_dates_of_library_templates_are_not_the_files(modified):
    import docx
    import pptx
    for new, extension in ((docx.Document, "docx"), (pptx.Presentation, "pptx")):
        buffer = io.BytesIO()
        new().save(buffer)
        assert modified(buffer.getvalue(), extension) is None


def test_opendocument_and_epub(modified):
    meta = ('<office:document-meta xmlns:office="o" xmlns:dc="d" xmlns:meta="m"><office:meta>'
            '<meta:creation-date>2023-02-01T09:00:00.123456789</meta:creation-date>'
            '<dc:date>2025-02-01T09:00:00.123456789</dc:date></office:meta>'
            '</office:document-meta>')
    assert modified(zipped(**{"meta.xml": meta}), "odt") == "2025-02-01T09:00:00Z"
    container = ('<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
    package = ('<package xmlns="http://www.idpf.org/2007/opf"><metadata>'
               '<meta property="dcterms:modified">2022-05-06T07:08:09Z</meta>'
               '</metadata></package>')
    assert modified(zipped(**{"META-INF/container.xml": container, "OEBPS/book.opf": package}),
                    "epub") == "2022-05-06T07:08:09Z"


def test_pdf(modified):
    from pypdf import PdfWriter

    def pdf(**info):
        writer, buffer = PdfWriter(), io.BytesIO()
        writer.add_blank_page(72, 72)
        writer.add_metadata({f"/{k}": v for k, v in info.items()})
        writer.write(buffer)
        return buffer.getvalue()

    assert modified(pdf(CreationDate="D:20240101080000Z", ModDate="D:20260312123000+02'00'"),
                    "pdf") == "2026-03-12T10:30:00Z"
    assert modified(pdf(CreationDate="D:20240101080000Z", ModDate="yesterday"), "pdf") == \
        "2024-01-01T08:00:00Z"
    assert modified(pdf(), "pdf") is None
    assert modified(b"%PDF-1.7 broken", "pdf") is None


def test_html(modified):
    page = ('<html><head><META content="2024-01-01" name="date">'
            '<meta property="article:published_time" content="2025-01-01T00:00:00+02:00">{}'
            '</head></html>')
    changed = '<meta property="article:modified_time" content="2026-03-12T10:30:00+00:00" />'
    assert modified(page.format(changed), "html") == "2026-03-12T10:30:00Z"
    assert modified(page.format(""), "htm") == "2024-12-31T22:00:00Z"
    assert modified(page.format(changed).encode("utf-16"), "html") == "2026-03-12T10:30:00Z"
    assert modified("<p>No dates, last changed 2026-01-01</p>", "html") is None
    assert modified("2026-01-01", "txt") is None


def document(source="upload", user=None, found=None, **info):
    return SimpleNamespace(source=source, user_metadata=user, document_metadata=found,
                           source_info=info)


def test_which_date_counts():
    ticket = {"record_type": "ticket", "date": "2024-01-05T00:00:00Z",
              "last_date": "2024-02-01T00:00:00Z", "modified": "2025-01-01T00:00:00Z"}
    assert content_date(document()) is None
    assert content_date(document(found=ticket)) == "2024-02-01T00:00:00Z"
    assert content_date(document(found=ticket, user={"date": "2026-01-01"})) == \
        "2026-01-01T00:00:00Z"
    assert content_date(document(user={"date": "2026-01-01", "last_date": "2026-02-01"})) == \
        "2026-02-01T00:00:00Z"
    # What is not a date is passed over: a year, a word, a list.
    for value in (2024, "Q3", ["2026-01-01"], None, True, {"a": 1}):
        assert content_date(document(found=ticket, user={"date": value})) == \
            "2024-02-01T00:00:00Z"
    # A file's own field called "date" is not a typed one.
    assert content_date(document(found={"date": "2020-01-01"})) is None
    assert content_date(document(found={"modified": "2025-01-01T00:00:00Z"},
                                 last_modified="2026-01-01T00:00:00Z")) == "2025-01-01T00:00:00Z"


def test_a_servers_date():
    s3 = document("s3", last_modified="2026-03-12T10:30:00+00:00",
                  fetched_at="2026-03-12T10:30:20+00:00")
    assert content_date(s3) == "2026-03-12T10:30:00Z"

    def page(last_modified):
        return content_date(document("url", last_modified=last_modified,
                                     fetched_at="2026-03-12T10:30:20+00:00"))
    assert page("Wed, 11 Mar 2026 08:00:00 GMT") == "2026-03-11T08:00:00Z"
    # Made for this answer: it says nothing about the page.
    assert page("Thu, 12 Mar 2026 10:30:19 GMT") is None
    assert page("garbage") is None and page(None) is None
    assert content_date(document("url", last_modified=datetime(
        2026, 1, 1, tzinfo=timezone.utc))) == "2026-01-01T00:00:00Z"
