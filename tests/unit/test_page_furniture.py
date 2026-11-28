"""Running headers, footers and page numbers are removed from PDF pages."""
from types import SimpleNamespace

from fakes import write_pdf
from stores.loaders.LoaderInterface import Section
from stores.loaders.page_furniture import line_key, remove_headers_footers
from stores.loaders.providers.PDFLoader import PDFLoader

BODIES = [
    "The survey covers travel planning habits.\nMost travelers use several apps.",
    "Hosts were interviewed in Cairo.\nThe Acme Institute Report was cited twice.",
    "Prices were compared across sites.\nResults are in the appendix.",
    "Group trips need shared budgets.\nVoting on activities helps.",
    "Translation was the top request.\nVoice input came second.",
]


def pages(header=None, footer=None, number=None, first_page=1):
    """Sections with a header line, body lines and a footer line per page;
    ``number(page)`` is the printed page number line, if any."""
    sections = []
    for offset, body in enumerate(BODIES):
        page = first_page + offset
        lines = [header] if header else []
        if number:
            lines.append(number(page))
        lines.append(body)
        if footer:
            lines.append(footer.format(page=page))
        sections.append(Section(text="\n".join(lines), page=page))
    return sections


def test_header_and_page_numbers_are_removed_body_kept():
    cleaned, removed = remove_headers_footers(
        pages(header="Acme Institute Report", number=lambda page: str(page - 1)))
    assert [s.text for s in cleaned] == BODIES
    assert removed.line_count == 10
    assert removed.lines == ["Acme Institute Report", "<page number>"]
    # The same words in the body of a page are kept.
    assert "The Acme Institute Report was cited twice." in cleaned[1].text


def test_footers_with_numbers_are_removed():
    cleaned, removed = remove_headers_footers(pages(footer="Page {page} of 5 | Confidential"))
    assert [s.text for s in cleaned] == BODIES
    assert removed.lines == ["Page 1 of 5 | Confidential"]


def test_roman_and_arabic_page_numbers():
    def number(page):
        return ["i", "ii", "iii"][page - 2] if page < 5 else str(page - 1)

    cleaned, _ = remove_headers_footers(pages(number=number, first_page=2))
    assert [s.text for s in cleaned] == BODIES


def test_numbers_that_do_not_follow_the_pages_are_kept():
    sections = pages(number=lambda page: str(page - 1))
    sections[0].text = sections[0].text + "\n2026"  # a year at the bottom of the cover
    cleaned, _ = remove_headers_footers(sections)
    assert cleaned[0].text == BODIES[0] + "\n2026"
    assert line_key("2026", 1) != line_key("4", 5)
    assert line_key("- 4 -", 5) == line_key("iii", 4) == ("page-number", 1)


def test_page_with_only_furniture_is_dropped():
    sections = pages(header="Acme Institute Report", number=str)
    sections.insert(2, Section(text="Acme Institute Report\n\n3", page=3))
    for later in sections[3:]:
        later.page += 1
        later.text = later.text.replace(f"\n{later.page - 1}\n", f"\n{later.page}\n")
    cleaned, _ = remove_headers_footers(sections)
    assert [s.page for s in cleaned] == [1, 2, 4, 5, 6]
    assert [s.text for s in cleaned] == BODIES


def test_short_documents_and_unrepeated_lines_are_left_alone():
    two = pages(header="Acme Institute Report")[:2]
    assert remove_headers_footers(two)[0] == two
    plain = pages()
    cleaned, removed = remove_headers_footers(plain)
    assert cleaned == plain and removed.line_count == 0
    assert removed.to_metadata() is None


def test_pdf_loader_removes_them_unless_turned_off(tmp_path):
    path = tmp_path / "report.pdf"
    write_pdf(path, [f"Acme Institute Report\n{page}\n{body}"
                     for page, body in enumerate(BODIES, start=1)])

    loaded = PDFLoader().load(str(path), "report.pdf")
    assert [s.text for s in loaded.sections] == BODIES
    assert loaded.metadata["headers_footers_removed"] == {
        "removed_lines": 10, "examples": ["Acme Institute Report", "<page number>"]}

    kept = PDFLoader(SimpleNamespace(PDF_REMOVE_HEADERS_FOOTERS=False)).load(str(path),
                                                                             "report.pdf")
    assert kept.sections[0].text.startswith("Acme Institute Report\n1\n")
    assert "headers_footers_removed" not in kept.metadata
