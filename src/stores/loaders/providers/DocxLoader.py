import re

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, markdown_table

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADING = re.compile(r"^(?:heading|überschrift|titre|título|titolo|kop)\s*(\d)$", re.I)


class DocxLoader(LoaderInterface):
    """Word documents as Markdown: headings, lists and tables, in document
    order.

    Word files store no fixed pages, but Word records where each page
    started when it last laid the document out (and explicit page breaks);
    sections follow those, so ``page`` matches what Word showed. Files
    written by other tools may have none: the whole document is then page 1.
    """

    LOADER = LoaderEnums.DOCX
    EXTENSIONS = ("docx",)
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    PAGE_UNIT = PageUnitEnums.PAGE
    REQUIRES = ("docx",)
    DESCRIPTION = "Word documents, as Markdown with pages where Word recorded them"

    def load(self, file_path: str, file_name: str):
        import docx
        from docx.opc.exceptions import PackageNotFoundError

        try:
            document = docx.Document(file_path)
        except (PackageNotFoundError, ValueError, KeyError) as error:
            raise LoaderError(f"The Word document could not be read: {error}")

        pages = {1: []}
        page = 1
        for element in _body_blocks(document.element.body):
            if element.tag == f"{_W}p":
                text, breaks = self._paragraph(element, document)
                if text:
                    pages[page].append(text)
                if breaks:
                    page += breaks
                    pages.setdefault(page, [])
            elif element.tag == f"{_W}tbl":
                table = self._table(element)
                if table:
                    pages[page].append(table)

        sections = [Section(text=clean_text("\n\n".join(blocks)), page=number)
                    for number, blocks in pages.items() if blocks]
        props = document.core_properties
        return self._document(sections, title=props.title, author=props.author,
                              page_count=page, pages_estimated=True)

    def _paragraph(self, element, document):
        """(Markdown of the paragraph, page breaks inside it)."""
        breaks = len(element.findall(f".//{_W}lastRenderedPageBreak"))
        breaks += sum(1 for br in element.iter(f"{_W}br")
                      if br.get(f"{_W}type") == "page")
        # A break at the very start of the paragraph puts it on the next page;
        # counting it after is close enough for citations.
        text = "".join(node.text or "" if node.tag == f"{_W}t" else
                       ("\t" if node.tag == f"{_W}tab" else "\n")
                       for node in element.iter(f"{_W}t", f"{_W}tab", f"{_W}br", f"{_W}cr"))
        text = text.strip()
        if not text:
            return "", breaks

        style = self._style_name(element, document)
        match = _HEADING.match(style)
        if style.lower() == "title":
            return f"# {text}", breaks
        if match:
            return f"{'#' * min(int(match.group(1)), 6)} {text}", breaks
        if element.find(f"{_W}pPr/{_W}numPr") is not None or style.lower().startswith("list"):
            return f"- {text}", breaks
        return text, breaks

    @staticmethod
    def _style_name(element, document) -> str:
        style = element.find(f"{_W}pPr/{_W}pStyle")
        if style is None:
            return ""
        style_id = style.get(f"{_W}val", "")
        try:
            return document.styles.element.get_by_id(style_id).name_val or style_id
        except Exception:
            return style_id

    def _table(self, element) -> str:
        rows = []
        for tr in element.iter(f"{_W}tr"):
            cells = []
            for tc in tr.findall(f"{_W}tc"):
                cells.append(" ".join("".join(t.text or "" for t in p.iter(f"{_W}t"))
                                      for p in tc.iter(f"{_W}p")).strip())
            rows.append(cells)
        return markdown_table(rows)


def _body_blocks(parent):
    """Paragraphs and tables in order, including those inside content controls."""
    for element in parent.iterchildren():
        if element.tag == f"{_W}sdt":
            content = element.find(f"{_W}sdtContent")
            if content is not None:
                yield from _body_blocks(content)
        else:
            yield element
