"""Docling as the main extractor: routing, fallback, re-extraction and the
loader's sections (with a fake conversion result; the tests marked
``needs_docling`` run the real library when it is installed)."""
import importlib.util
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from controllers.ProcessController import ProcessController, stored_extractor
from routes.schemas.data import ChunkingOptions
from stores.chunking.ChunkerInterface import ChunkingConfig
from stores.chunking.splitting import ChunkingError
from stores.loaders.LoaderFactory import DOCLING_ONLY_EXTENSIONS, LoaderFactory
from stores.loaders.LoaderInterface import LoadedDocument, LoaderError, Section
from stores.loaders.providers import DoclingLoader as docling_module
from stores.loaders.providers.DoclingLoader import DOCLING_EXTENSIONS, DoclingLoader
from stores.loaders.providers.PDFLoader import PDFLoader
from stores.loaders.providers.TextLoader import MarkdownLoader

needs_docling = pytest.mark.skipif(importlib.util.find_spec("docling") is None,
                                   reason="docling is not installed (uv sync --extra docling)")


SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src")


def in_subprocess(code: str):
    """Runs code that imports Docling in its own interpreter and returns the
    JSON it prints: Docling loads PyTorch, whose OpenMP runtime aborts the
    process next to faiss-cpu's on macOS (both bundle libomp)."""
    done = subprocess.run([sys.executable, "-c", code], cwd=SRC, capture_output=True,
                          text=True, timeout=600)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def load_in_subprocess(path, file_name, **values):
    return in_subprocess(f"""
import json
from types import SimpleNamespace
from stores.loaders.LoaderFactory import LoaderFactory
loaded = LoaderFactory(SimpleNamespace(**{values!r})).load({str(path)!r}, {file_name!r})
print(json.dumps({{"loader": loaded.loader, "page_unit": loaded.page_unit,
                  "metadata": loaded.metadata,
                  "sections": [[s.page, s.text] for s in loaded.sections]}}, default=str))
""")


def settings(**values):
    return SimpleNamespace(**values)


@pytest.fixture
def docling_installed(monkeypatch):
    monkeypatch.setattr(DoclingLoader, "missing_requirements", classmethod(lambda cls, s=None: []))


@pytest.fixture
def docling_missing(monkeypatch):
    monkeypatch.setattr(DoclingLoader, "missing_requirements",
                        classmethod(lambda cls, s=None: ["Python packages ['docling']"]))


# ------------------------- routing -------------------------

def test_native_is_the_default_extractor(docling_installed):
    factory = LoaderFactory(settings())
    assert factory.resolve_extractor() == "native"
    assert factory.loader_class("paper.pdf") is PDFLoader
    assert factory.extractor_for("paper.pdf") == "native"


def test_docling_reads_the_types_it_supports(docling_installed):
    factory = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling"))
    for name in ("paper.pdf", "report.DOCX", "deck.pptx", "page.html", "scan.png",
                 "book.xlsx", "notes.md", "mail.eml", "thesis.tex"):
        assert factory.loader_class(name) is DoclingLoader, name
    # Types Docling does not read (or reads worse) keep their native loader.
    for name in ("data.json", "notes.txt", "talk.mp3", "subs.vtt", "feed.xml", "main.py"):
        assert factory.loader_class(name) is not DoclingLoader, name


def test_the_request_extractor_overrides_the_setting(docling_installed):
    factory = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling"))
    assert factory.loader_class("paper.pdf", extractor="native") is PDFLoader
    factory = LoaderFactory(settings())
    assert factory.loader_class("paper.pdf", extractor="DOCLING") is DoclingLoader


def test_docling_extensions_limit_what_docling_reads(docling_installed):
    factory = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling",
                                     DOCLING_EXTENSIONS=" pdf, .PPTX ,unknown"))
    assert factory.docling_extensions() == {"pdf", "pptx"}
    assert factory.loader_class("paper.pdf") is DoclingLoader
    assert factory.loader_class("notes.md") is MarkdownLoader


def test_types_only_docling_reads_need_it_installed(docling_installed):
    factory = LoaderFactory(settings())
    assert DOCLING_ONLY_EXTENSIONS and all(e in DOCLING_EXTENSIONS for e in DOCLING_ONLY_EXTENSIONS)
    assert "xbrl" in DOCLING_ONLY_EXTENSIONS and "pdf" not in DOCLING_ONLY_EXTENSIONS
    assert factory.is_supported("filing.xbrl")
    assert factory.loader_class("filing.xbrl") is DoclingLoader
    assert factory.extractor_for("filing.xbrl", "native") == "docling"


def test_types_only_docling_reads_without_it(docling_missing, tmp_path):
    factory = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling"))
    assert not factory.is_supported("filing.xbrl")
    # Not routed to a loader that can not run: the usual text sniffing applies.
    path = tmp_path / "filing.xbrl"
    path.write_text("<xbrl>text</xbrl>")
    assert factory.loader_class("filing.xbrl", str(path)) is not DoclingLoader


def test_an_unknown_extractor_is_rejected():
    with pytest.raises(LoaderError, match="Unsupported extractor"):
        LoaderFactory(settings(DOCUMENT_EXTRACTOR="tika")).resolve_extractor()


def test_file_types_lists_docling(docling_missing):
    types = {t["loader"]: t for t in LoaderFactory(settings()).supported_file_types()}
    docling = types["DOCLING"]
    assert not docling["available"] and docling["extra"] == "docling"
    assert "pdf" in docling["extensions"] and "xbrl" in docling["extensions"]


# ------------------------- fallback -------------------------

def write_markdown(tmp_path, name="notes.md"):
    path = tmp_path / name
    path.write_text("# Notes\n\nNative text.\n")
    return str(path)


def test_load_records_the_extractor(tmp_path, docling_installed, monkeypatch):
    monkeypatch.setattr(DoclingLoader, "load", lambda self, path, name: LoadedDocument(
        sections=[Section(text="Docling text")], loader="DOCLING", content_type="markdown"))
    path = write_markdown(tmp_path)
    loaded = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling")).load(path, "notes.md")
    assert loaded.loader == "DOCLING" and loaded.metadata["extractor"] == "docling"
    loaded = LoaderFactory(settings()).load(path, "notes.md")
    assert loaded.loader == "MARKDOWN" and loaded.metadata["extractor"] == "native"


def test_a_docling_failure_falls_back_to_the_native_loader(tmp_path, docling_installed,
                                                          monkeypatch):
    def fail(self, path, name):
        raise LoaderError("Docling could not convert the file: broken")
    monkeypatch.setattr(DoclingLoader, "load", fail)
    path = write_markdown(tmp_path)
    loaded = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling")).load(path, "notes.md")
    assert loaded.loader == "MARKDOWN"
    assert loaded.metadata["extractor"] == "docling"
    assert "broken" in loaded.metadata["docling_error"]

    with pytest.raises(LoaderError, match="broken"):
        LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling", DOCLING_FALLBACK=False)) \
            .load(path, "notes.md")


def test_an_unexpected_docling_error_is_hidden_and_falls_back(tmp_path, docling_installed,
                                                             monkeypatch):
    def crash(self, path, name):
        raise RuntimeError("secret internals")
    monkeypatch.setattr(DoclingLoader, "load", crash)
    path = write_markdown(tmp_path)
    loaded = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling")).load(path, "notes.md")
    assert "RuntimeError" in loaded.metadata["docling_error"]
    assert "secret" not in loaded.metadata["docling_error"]


def test_docling_not_installed_falls_back(tmp_path, docling_missing):
    path = write_markdown(tmp_path)
    loaded = LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling")).load(path, "notes.md")
    assert loaded.loader == "MARKDOWN" and "docling" in loaded.metadata["docling_error"]
    with pytest.raises(LoaderError, match="not installed"):
        LoaderFactory(settings(DOCUMENT_EXTRACTOR="docling", DOCLING_FALLBACK=False)) \
            .load(path, "notes.md")


def test_no_fallback_for_types_only_docling_reads(tmp_path, docling_installed, monkeypatch):
    def fail(self, path, name):
        raise LoaderError("Docling could not convert the file: broken")
    monkeypatch.setattr(DoclingLoader, "load", fail)
    path = tmp_path / "sheet.numbers"
    path.write_bytes(b"\x00\x01binary")
    with pytest.raises(LoaderError, match="broken"):
        LoaderFactory(settings()).load(str(path), "sheet.numbers")


# ------------------------- Docling uninstalled -------------------------
# In an interpreter where the Docling packages can not be imported, as on a
# server without the extra: the real requirement check, no patching.

WITHOUT_DOCLING = """
import json, sys
for name in ("docling", "docling_core", "docling_parse", "docling_ibm_models"):
    sys.modules[name] = None  # find_spec() gives None, import raises ImportError
from types import SimpleNamespace
from stores.loaders.LoaderFactory import LoaderFactory
from stores.loaders.LoaderInterface import LoaderError
"""


def without_docling(code: str):
    return in_subprocess(WITHOUT_DOCLING + code)


def test_uninstalled_docling_is_reported():
    result = without_docling("""
factory = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling"))
docling = {t["loader"]: t for t in factory.supported_file_types()}["DOCLING"]
print(json.dumps({"available": factory.docling_available(),
                  "supported": factory.is_supported("filing.xbrl"),
                  "xbrl": factory.extractor_for("filing.xbrl"),
                  "pdf": factory.extractor_for("paper.pdf"),
                  "listed": docling["available"], "missing": docling["missing"]}))
""")
    assert result["available"] is False and result["listed"] is False
    assert result["supported"] is False
    assert result["xbrl"] == "native"   # nothing to fall back from
    assert result["pdf"] == "docling"   # chosen; its load falls back below
    assert "uv sync --extra docling" in result["missing"][0]


def test_uninstalled_docling_types_only_it_reads_are_read_as_text(tmp_path):
    path = tmp_path / "upload-7"
    path.write_text("<xbrl><context id='FY2025'/><Revenue>1200</Revenue></xbrl>\n")
    result = without_docling(f"""
factory = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling"))
loaded = factory.load({str(path)!r}, "filing.xbrl")
print(json.dumps({{"class": factory.loader_class("filing.xbrl", {str(path)!r}).__name__,
                  "loader": loaded.loader, "metadata": loaded.metadata,
                  "text": loaded.sections[0].text,
                  "docling_imported": any(m.startswith("docling") and sys.modules[m]
                                          for m in sys.modules)}}))
""")
    assert result["class"] == "TextLoader" and result["loader"] == "TEXT"
    assert "<Revenue>1200</Revenue>" in result["text"]
    assert result["metadata"]["extractor"] == "native"
    assert "docling_error" not in result["metadata"]
    assert result["docling_imported"] is False


def test_uninstalled_docling_binary_types_only_it_reads_say_what_is_missing(tmp_path):
    path = tmp_path / "upload-8"
    path.write_bytes(b"PK\x03\x04\x00\x00binary numbers file\x00\xff")
    result = without_docling(f"""
factory = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling"))
errors = []
for call in (lambda: factory.loader_class("sheet.numbers", {str(path)!r}),
             lambda: factory.load({str(path)!r}, "sheet.numbers")):
    try:
        call()
        errors.append(None)
    except LoaderError as error:
        errors.append([type(error).__name__, str(error)])
print(json.dumps(errors))
""")
    for error in result:
        assert error[0] == "UnsupportedFileTypeError"
        assert "'.numbers'" in error[1] and "uv sync --extra docling" in error[1]


def test_uninstalled_docling_falls_back_for_types_native_loaders_read(tmp_path):
    from fakes import write_pdf

    path = tmp_path / "upload-9"
    write_pdf(path, ["Quarterly revenue grew"])
    result = without_docling(f"""
loaded = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling")).load({str(path)!r},
                                                                         "paper.pdf")
try:
    LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling", DOCLING_FALLBACK=False)) \\
        .load({str(path)!r}, "paper.pdf")
    strict = None
except LoaderError as error:
    strict = [type(error).__name__, str(error)]
print(json.dumps({{"loader": loaded.loader, "metadata": loaded.metadata,
                  "text": loaded.sections[0].text, "strict": strict}}))
""")
    assert result["loader"] == "PDF" and "Quarterly revenue grew" in result["text"]
    assert result["metadata"]["extractor"] == "docling"
    assert "not installed" in result["metadata"]["docling_error"]
    assert result["strict"][0] == "LoaderUnavailableError"
    assert "uv sync --extra docling" in result["strict"][1]


def test_uninstalled_docling_keeps_what_it_extracted_before(tmp_path):
    kept_file = tmp_path / "upload-10"
    kept_file.write_bytes(b"PK\x03\x04\x00\x00binary numbers file\x00\xff")
    result = without_docling("""
from controllers.ProcessController import ProcessController

factory = LoaderFactory(SimpleNamespace(DOCUMENT_EXTRACTOR="docling"))
loads = []
real_load = factory.load
factory.load = lambda *args: loads.append(args[1]) or real_load(*args)
controller = ProcessController.__new__(ProcessController)
controller.loader_factory = factory
controller.data_controller = SimpleNamespace(get_document_file_path=lambda d: KEPT)
controller.document_model = SimpleNamespace(update_document=lambda *a, **k: None)
controller.logger = SimpleNamespace(warning=lambda message: None)

def document(file_name):
    # Indexed while Docling was installed.
    return SimpleNamespace(document_id=1, file_name=file_name, loader="DOCLING",
                           sections=[{"text": "Docling text", "page": 1}],
                           content_type="table", page_unit="sheet",
                           document_metadata={"extractor": "docling"})

kept = {name: controller._load(document(name), None, False, None).sections[0].text
        for name in ("sheet.numbers", "paper.pdf")}
try:
    controller._load(document("sheet.numbers"), None, True, None)
    reload_error = None
except LoaderError as error:
    reload_error = type(error).__name__
print(json.dumps({"kept": kept, "loads": loads, "reload_error": reload_error}))
""".replace("KEPT", repr(str(kept_file))))
    # Re-chunking reuses the stored Docling text instead of failing...
    assert result["kept"] == {"sheet.numbers": "Docling text", "paper.pdf": "Docling text"}
    # ...and only an explicit reload tries to read the file again.
    assert result["loads"] == ["sheet.numbers"]
    assert result["reload_error"] == "UnsupportedFileTypeError"


# ------------------------- options -------------------------

def test_chunking_config_carries_the_extractor():
    assert ChunkingConfig.from_settings(settings()).extractor == "native"
    config = ChunkingConfig.from_settings(settings(DOCUMENT_EXTRACTOR="docling"))
    assert config.extractor == "docling" and config.to_dict()["extractor"] == "docling"
    assert ChunkingConfig.from_settings(settings(DOCUMENT_EXTRACTOR="docling"),
                                        extractor="Native").extractor == "native"
    with pytest.raises(ChunkingError, match="extractor"):
        ChunkingConfig.from_settings(settings(), extractor="tika")


def test_chunking_options_accept_the_extractor():
    assert ChunkingOptions(extractor="docling").to_options() == {"extractor": "docling"}
    with pytest.raises(ValueError):
        ChunkingOptions(extractor="tika")


# ------------------------- re-extraction -------------------------

class FakeFactory(LoaderFactory):
    def __init__(self, config):
        super().__init__(config)
        self.loads = []

    def load(self, file_path, file_name, extractor=None):
        self.loads.append((file_path, file_name, extractor))
        return LoadedDocument(sections=[Section(text="fresh")], loader="DOCLING",
                              metadata={"extractor": self.extractor_for(file_name, extractor)})


def make_controller(kept_path, config):
    controller = ProcessController.__new__(ProcessController)
    controller.loader_factory = FakeFactory(config)
    controller.data_controller = SimpleNamespace(get_document_file_path=lambda d: kept_path)
    controller.document_model = SimpleNamespace(update_document=lambda *a, **k: None)
    controller.logger = SimpleNamespace(warning=lambda message: None)
    return controller


def stored_document(file_name="paper.pdf", extractor=None):
    metadata = {"extractor": extractor} if extractor else {"page_count": 1}
    return SimpleNamespace(document_id=1, file_name=file_name, sections=[{"text": "stored"}],
                           loader="PDF", content_type="text", page_unit="page",
                           document_metadata=metadata)


def test_stored_text_is_reused_for_the_same_extractor(docling_installed):
    controller = make_controller("/kept/paper.pdf", settings())
    loaded = controller._load(stored_document(), None, False, "native")
    assert loaded.sections[0].text == "stored" and not controller.loader_factory.loads
    assert stored_extractor(stored_document()) == "native"


def test_another_extractor_extracts_the_kept_file_again(docling_installed):
    controller = make_controller("/kept/paper.pdf", settings())
    loaded = controller._load(stored_document(), None, False, "docling")
    assert loaded.sections[0].text == "fresh"
    assert controller.loader_factory.loads == [("/kept/paper.pdf", "paper.pdf", "docling")]

    controller = make_controller("/kept/paper.pdf", settings(DOCUMENT_EXTRACTOR="native"))
    controller._load(stored_document(extractor="docling"), None, False, None)
    assert controller.loader_factory.loads  # back to native


def test_another_extractor_without_the_file_keeps_the_stored_text(docling_installed):
    controller = make_controller(None, settings())
    loaded = controller._load(stored_document(), None, False, "docling")
    assert loaded.sections[0].text == "stored" and not controller.loader_factory.loads


def test_types_only_docling_read_keep_their_text_without_it(docling_missing):
    controller = make_controller("/kept/filing.xbrl", settings())
    loaded = controller._load(stored_document("filing.xbrl", "docling"), None, False, None)
    assert loaded.sections[0].text == "stored" and not controller.loader_factory.loads


def test_reload_always_extracts(docling_installed):
    controller = make_controller("/kept/paper.pdf", settings())
    controller._load(stored_document(), None, True, "native")
    assert controller.loader_factory.loads


# ------------------------- the loader -------------------------

class FakeDoclingDocument:
    def __init__(self, pages=None, tables=(), texts=(), pictures=()):
        self.pages = {n: object() for n in pages or {}}
        self.page_text = pages or {}
        self.tables = list(tables)
        self.texts = list(texts)
        self.pictures = list(pictures)
        self.exports = []

    def export_to_markdown(self, page_no=None, **options):
        self.exports.append((page_no, options))
        if page_no is None:
            return "\n\n".join(self.page_text.values()) or "# Whole\n\nDocument  text"
        return self.page_text[page_no]


def fake_result(document, status="success", errors=()):
    return SimpleNamespace(document=document, status=SimpleNamespace(value=status),
                           errors=[SimpleNamespace(error_message=e) for e in errors])


def fake_table(rows, page=None):
    grid = [[SimpleNamespace(text=cell) for cell in row] for row in rows]
    prov = [SimpleNamespace(page_no=page)] if page else []
    return SimpleNamespace(data=SimpleNamespace(grid=grid), prov=prov)


def load_fake(monkeypatch, file_name, document, **result):
    monkeypatch.setattr(DoclingLoader, "_convert",
                        lambda self, path, extension: fake_result(document, **result))
    return DoclingLoader(settings()).load("/tmp/whatever", file_name)


def test_pdf_pages_become_sections(monkeypatch):
    title = SimpleNamespace(label=SimpleNamespace(value="title"), text=" Annual Report ")
    document = FakeDoclingDocument(pages={1: "# Annual Report\r\n\n\n\nIntro", 2: "  ", 3: "End"},
                                   texts=[title], pictures=[object()])
    loaded = load_fake(monkeypatch, "report.pdf", document)
    assert [(s.page, s.text) for s in loaded.sections] == [(1, "# Annual Report\n\nIntro"),
                                                           (3, "End")]
    assert loaded.loader == "DOCLING" and loaded.content_type == "markdown"
    assert loaded.page_unit == "page"
    assert loaded.metadata == {"title": "Annual Report", "page_count": 3, "pictures": 1,
                               "docling_status": "success"}
    # Searchable text: no escaped underscores or HTML, no image placeholders.
    options = document.exports[0][1]
    assert options == {"image_placeholder": "", "escape_underscores": False,
                       "escape_html": False}


def test_slides_become_slide_sections(monkeypatch):
    loaded = load_fake(monkeypatch, "deck.pptx",
                       FakeDoclingDocument(pages={1: "# Intro", 2: "# Results"}))
    assert [s.page for s in loaded.sections] == [1, 2]
    assert loaded.content_type == "slides" and loaded.page_unit == "slide"


def test_documents_without_pages_are_one_section(monkeypatch):
    loaded = load_fake(monkeypatch, "report.docx", FakeDoclingDocument())
    assert [(s.page, s.text) for s in loaded.sections] == [(None, "# Whole\n\nDocument  text")]
    assert loaded.page_unit is None and "page_count" not in loaded.metadata


def test_spreadsheet_tables_become_table_sections(monkeypatch):
    document = FakeDoclingDocument(tables=[fake_table([["Region", "Q1"], ["EMEA", "1"]], page=1),
                                           fake_table([["Item", "Cost"], ["Rent", "10"]])])
    loaded = load_fake(monkeypatch, "book.xlsx", document)
    assert [(s.page, s.kind, s.text) for s in loaded.sections] == [
        (1, "table", "Region,Q1\nEMEA,1"), (2, "table", "Item,Cost\nRent,10")]
    assert loaded.content_type == "table" and loaded.page_unit == "sheet"


def test_a_partial_conversion_reports_its_errors(monkeypatch):
    loaded = load_fake(monkeypatch, "report.pdf", FakeDoclingDocument(pages={1: "Text"}),
                       status="partial_success", errors=["Timeout on page 2"])
    assert loaded.metadata["docling_status"] == "partial_success"
    assert loaded.metadata["docling_errors"] == ["Timeout on page 2"]


def test_no_text_is_an_error(monkeypatch):
    with pytest.raises(LoaderError, match="no text"):
        load_fake(monkeypatch, "scan.png", FakeDoclingDocument(pages={1: " "}))


@needs_docling
def test_convert_errors_become_loader_errors(tmp_path):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-1.4")
    errors = in_subprocess(f"""
import json
from types import SimpleNamespace
from docling.datamodel.base_models import ConversionStatus
from stores.loaders.LoaderInterface import LoaderError
from stores.loaders.providers.DoclingLoader import DoclingLoader

class Converter:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error
    def convert(self, source, raises_on_error=True):
        assert raises_on_error is False and source.name.endswith(".pdf")
        if self.error:
            raise self.error
        return self.result

failed = SimpleNamespace(status=ConversionStatus.FAILURE, document=None,
                         errors=[SimpleNamespace(error_message="bad xref")])
errors = []
for converter in (Converter(failed), Converter(error=RuntimeError("no backend"))):
    loader = DoclingLoader(SimpleNamespace())
    loader._converter = lambda converter=converter: converter
    try:
        loader._convert({str(path)!r}, "pdf")
    except LoaderError as error:
        errors.append(str(error))
print(json.dumps(errors))
""")
    assert len(errors) == 2
    assert "bad xref" in errors[0] and "no backend" in errors[1]


def test_the_source_path_ends_in_the_real_extension(tmp_path):
    kept = tmp_path / "0a1b2c"
    kept.write_text("# Hi")
    with docling_module._source_path(str(kept), "md") as source:
        assert source.name == "document.md" and source.read_text() == "# Hi"
        folder = source.parent
    assert not folder.exists()
    same = tmp_path / "notes.MD"
    same.write_text("x")
    with docling_module._source_path(str(same), "md") as source:
        assert str(source) == str(same)


def test_converters_are_reused_per_options(monkeypatch):
    built = []
    monkeypatch.setattr(docling_module, "_converters", {})
    monkeypatch.setattr(docling_module, "_build_converter",
                        lambda *options: built.append(options) or object())
    first = DoclingLoader(settings())._converter()
    assert DoclingLoader(settings())._converter() is first
    DoclingLoader(settings(DOCLING_OCR=False, DOCLING_DEVICE=" CPU "))._converter()
    assert built == [(True, True, None, None, None), (False, True, None, "cpu", None)]


# ------------------------- the real library -------------------------

@needs_docling
def test_docling_reads_a_word_document(tmp_path):
    from docx import Document

    word = Document()
    word.add_heading("Quarterly Report", 0)
    word.add_paragraph("Revenue grew in the my_product_line segment.")
    table = word.add_table(rows=2, cols=2)
    for r, (a, b) in enumerate([("Region", "Sales"), ("EMEA", "100")]):
        table.cell(r, 0).text, table.cell(r, 1).text = a, b
    path = tmp_path / "upload-1.docx"
    word.save(path)

    loaded = load_in_subprocess(path, "report.docx", DOCUMENT_EXTRACTOR="docling")
    assert loaded["loader"] == "DOCLING" and loaded["metadata"]["extractor"] == "docling"
    text = loaded["sections"][0][1]
    assert "# Quarterly Report" in text and "my_product_line" in text
    assert "| Region" in text and "EMEA" in text
    assert loaded["metadata"]["title"] == "Quarterly Report"


@needs_docling
def test_docling_reads_spreadsheet_tables(tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Sales"
    for row in (("Region", "Q1"), ("EMEA", 1)):
        book.active.append(row)
    book.create_sheet("Costs").append(("Item", "Cost"))
    book["Costs"].append(("Rent", 10))
    path = tmp_path / "book.xlsx"
    book.save(path)

    loaded = load_in_subprocess(path, "book.xlsx", DOCUMENT_EXTRACTOR="docling")
    assert loaded["sections"] == [[1, "Region,Q1\nEMEA,1"], [2, "Item,Cost\nRent,10"]]
    assert loaded["loader"] == "DOCLING" and loaded["page_unit"] == "sheet"


@needs_docling
def test_docling_reads_slides(tmp_path):
    from pptx import Presentation

    deck = Presentation()
    for title, body in (("Intro", "Welcome"), ("Results", "Sales doubled")):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text, slide.placeholders[1].text = title, body
    path = tmp_path / "deck.pptx"
    deck.save(path)

    loaded = load_in_subprocess(path, "deck.pptx", DOCUMENT_EXTRACTOR="docling")
    assert [page for page, _ in loaded["sections"]] == [1, 2]
    assert "Sales doubled" in loaded["sections"][1][1] and loaded["page_unit"] == "slide"
