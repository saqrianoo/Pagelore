import zipfile
import xml.etree.ElementTree as ET

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import (LoaderError, LoaderInterface, LoadedDocument, Section,
                               clean_text, markdown_table, table_section)

_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
    "dc": "http://purl.org/dc/elements/1.1/",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
}


def _q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{_NS[prefix]}}}{local}"


# Spreadsheets mark millions of trailing empty rows / columns as "repeated".
_MAX_REPEAT = 1000


class OpenDocumentLoader(LoaderInterface):
    """LibreOffice / OpenOffice files, read with the standard library:
    text documents (pages from LibreOffice's soft page breaks), presentations
    (one section per slide) and spreadsheets (one table per sheet)."""

    LOADER = LoaderEnums.OPENDOCUMENT
    EXTENSIONS = ("odt", "ott", "odp", "otp", "ods", "ots")
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    PAGE_UNIT = PageUnitEnums.PAGE
    DESCRIPTION = "OpenDocument text, presentations and spreadsheets"

    def load(self, file_path: str, file_name: str):
        try:
            with zipfile.ZipFile(file_path) as archive:
                content = ET.fromstring(archive.read("content.xml"))
                meta = ET.fromstring(archive.read("meta.xml")) if "meta.xml" in \
                    archive.namelist() else None
        except (zipfile.BadZipFile, KeyError, ET.ParseError) as error:
            raise LoaderError(f"The OpenDocument file could not be read: {error}")

        body = content.find(_q("office:body"))
        if body is None:
            raise LoaderError("The OpenDocument file has no body.")
        metadata = self._metadata(meta)

        if body.find(_q("office:spreadsheet")) is not None:
            document = self._spreadsheet(body.find(_q("office:spreadsheet")), metadata)
        elif body.find(_q("office:presentation")) is not None:
            document = self._presentation(body.find(_q("office:presentation")), metadata)
        elif body.find(_q("office:text")) is not None:
            document = self._text(body.find(_q("office:text")), metadata)
        else:
            raise LoaderError("Unsupported OpenDocument type (only text, presentations "
                              "and spreadsheets).")
        return document

    # ------------------------- text documents -------------------------

    def _text(self, root, metadata) -> LoadedDocument:
        pages = {1: []}
        state = {"page": 1}

        def add(element, block):
            # LibreOffice puts a soft page break at the start of the paragraph
            # that begins the new page, so it is counted before the text.
            breaks = sum(1 for _ in element.iter(_q("text:soft-page-break")))
            leading = (breaks and not (element.text or "").strip() and len(element)
                       and element[0].tag == _q("text:soft-page-break"))
            if leading:
                new_page(breaks)
            if block:
                pages[state["page"]].append(block)
            if breaks and not leading:
                new_page(breaks)

        def new_page(count=1):
            state["page"] += count
            pages.setdefault(state["page"], [])

        def visit(element):
            tag = element.tag
            if tag == _q("text:soft-page-break"):
                new_page()
            elif tag == _q("text:h"):
                level = int(element.get(_q("text:outline-level"), "1") or 1)
                text = _inline_text(element).strip()
                add(element, f"{'#' * min(level, 6)} {text}" if text else "")
            elif tag == _q("text:p"):
                add(element, _inline_text(element).strip())
            elif tag == _q("text:list-item"):
                for child in element:
                    if child.tag == _q("text:p"):
                        text = _inline_text(child).strip()
                        add(child, f"- {text}" if text else "")
                    else:
                        visit(child)
            elif tag == _q("table:table"):
                pages[state["page"]].append(markdown_table(_table_rows(element)))
            else:
                for child in element:
                    visit(child)

        visit(root)
        sections = [Section(text=clean_text("\n\n".join(b for b in blocks if b)), page=number)
                    for number, blocks in pages.items() if blocks]
        self.CONTENT_TYPE = ContentTypeEnums.MARKDOWN
        self.PAGE_UNIT = PageUnitEnums.PAGE
        return self._document(sections, page_count=state["page"], pages_estimated=True,
                              **metadata)

    # ------------------------- presentations -------------------------

    def _presentation(self, root, metadata) -> LoadedDocument:
        sections = []
        for number, page in enumerate(root.iter(_q("draw:page")), start=1):
            blocks, notes = [], []
            for frame in page:
                target = notes if frame.tag == _q("presentation:notes") else blocks
                for p in frame.iter(_q("text:p")):
                    text = _inline_text(p).strip()
                    if text:
                        target.append(text)
            if notes:
                blocks.append("Notes: " + " ".join(notes))
            text = clean_text("\n".join(blocks))
            if text:
                title = blocks[0][:200] if blocks else None
                sections.append(Section(text=text, page=number, title=title))
        self.CONTENT_TYPE = ContentTypeEnums.SLIDES
        self.PAGE_UNIT = PageUnitEnums.SLIDE
        return self._document(sections, **metadata)

    # ------------------------- spreadsheets -------------------------

    def _spreadsheet(self, root, metadata) -> LoadedDocument:
        sections, sheets = [], []
        for number, table in enumerate(root.iter(_q("table:table")), start=1):
            name = table.get(_q("table:name")) or f"Sheet{number}"
            sheets.append(name)
            section = table_section(_table_rows(table), page=number, title=name, sheet=name)
            if section is not None:
                sections.append(section)
        self.CONTENT_TYPE = ContentTypeEnums.TABLE
        self.PAGE_UNIT = PageUnitEnums.SHEET
        return self._document(sections, sheets=sheets, **metadata)

    @staticmethod
    def _metadata(meta) -> dict:
        if meta is None:
            return {}
        title = meta.find(f".//{_q('dc:title')}")
        author = meta.find(f".//{_q('dc:creator')}")
        if author is None:
            author = meta.find(f".//{_q('meta:initial-creator')}")
        return {"title": title.text if title is not None else None,
                "author": author.text if author is not None else None}


def _inline_text(element) -> str:
    """Text of a paragraph, expanding <text:s/> spaces, tabs and line breaks."""
    parts = [element.text or ""]
    for child in element:
        if child.tag == _q("text:s"):
            parts.append(" " * int(child.get(_q("text:c"), "1") or 1))
        elif child.tag == _q("text:tab"):
            parts.append("\t")
        elif child.tag == _q("text:line-break"):
            parts.append("\n")
        elif child.tag in (_q("text:note"), _q("office:annotation")):
            pass
        else:
            parts.append(_inline_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _table_rows(table):
    rows = []
    for row in table.iter(_q("table:table-row")):
        cells = []
        for cell in row:
            if cell.tag not in (_q("table:table-cell"), _q("table:covered-table-cell")):
                continue
            value = (cell.get(_q("office:value")) if cell.get(_q("office:value-type")) in
                     ("float", "percentage", "currency") else None)
            if value is None:
                value = "\n".join(_inline_text(p) for p in cell.iter(_q("text:p")))
            repeat = int(cell.get(_q("table:number-columns-repeated"), "1") or 1)
            cells.extend([value] * min(repeat, _MAX_REPEAT))
        repeat = int(row.get(_q("table:number-rows-repeated"), "1") or 1)
        if any(str(c).strip() for c in cells):
            rows.extend([cells] * min(repeat, _MAX_REPEAT))
    return rows
