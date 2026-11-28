"""Docling (https://github.com/docling-project/docling, MIT) as the main text
extractor: layout analysis, reading order, table structure and OCR, with no
LLM. Runs in this process (uv sync --extra docling); its layout and table
models are downloaded from Hugging Face on first use unless
DOCLING_ARTIFACTS_PATH points at a copy."""
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text, table_section

PAGED_EXTENSIONS = ("pdf", "jpg", "jpeg", "png", "tif", "tiff", "bmp", "webp", "gif")
SLIDE_EXTENSIONS = ("pptx", "potx", "ppsx", "pptm", "potm", "ppsm", "ppt", "pot", "pps",
                    "odp", "otp", "key")
SHEET_EXTENSIONS = ("csv", "xlsx", "xlsm", "xltx", "xltm", "xls", "xlt", "ods", "ots",
                    "numbers")

# What Docling reads (its FormatToExtensions), less the types the native
# loaders handle better or Docling can not tell apart: plain text (.txt),
# ambiguous .xml, .json (Docling's own JSON only), archives, audio / video
# (the native loader transcribes with timestamps) and WebVTT.
DOCLING_EXTENSIONS = PAGED_EXTENSIONS + SLIDE_EXTENSIONS + SHEET_EXTENSIONS + (
    "docx", "dotx", "docm", "dotm", "doc", "dot", "rtf", "odt", "ott",
    "pages",
    "md", "markdown", "qmd", "rmd",
    "html", "htm", "xhtml", "mhtml", "mht",
    "adoc", "asciidoc", "asc", "tex", "latex",
    "epub", "eml", "msg",
    "nxml", "xbrl", "dclg", "dclx", "boxnote", "ebc", "ebcdic", "afp",
    "ics", "ical", "icalendar", "ifb",
)

MAX_REPORTED_ERRORS = 10

_converters = {}
_converters_lock = threading.Lock()
# One conversion at a time: each already uses every core, and the models'
# memory would add up.
_convert_lock = threading.Lock()


class DoclingLoader(LoaderInterface):
    """Docling's conversion as Markdown (headings, lists, tables): one
    section per page of a PDF or an image and per slide of a presentation,
    one section for documents without pages (Word, HTML, EPUB, ...).
    Spreadsheets give one table section per table, like the native loaders.
    Page headers and footers are left out (Docling's furniture layer)."""

    LOADER = LoaderEnums.DOCLING
    EXTENSIONS = DOCLING_EXTENSIONS
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    REQUIRES = ("docling",)
    EXTRA = "docling"
    DESCRIPTION = ("Docling (DOCUMENT_EXTRACTOR=docling or extractor=docling): layout analysis, "
                   "reading order, table structure and OCR, as Markdown per page or slide")

    def load(self, file_path: str, file_name: str):
        from ..LoaderFactory import file_extension

        extension = file_extension(file_name)
        result = self._convert(file_path, extension)
        document = result.document
        errors = [error.error_message for error in (result.errors or [])][:MAX_REPORTED_ERRORS]

        content_type, page_unit = ContentTypeEnums.MARKDOWN, None
        sections: List[Section] = []
        if extension in SHEET_EXTENSIONS:
            sections = self._table_sections(document)
            if sections:
                content_type, page_unit = ContentTypeEnums.TABLE, PageUnitEnums.SHEET
        if not sections:
            pages = sorted(document.pages or {})
            if pages and extension in PAGED_EXTENSIONS + SLIDE_EXTENSIONS:
                sections = [Section(text=self._markdown(document, page), page=page)
                            for page in pages]
                if extension in SLIDE_EXTENSIONS:
                    content_type, page_unit = ContentTypeEnums.SLIDES, PageUnitEnums.SLIDE
                else:
                    page_unit = PageUnitEnums.PAGE
            else:
                sections = [Section(text=self._markdown(document))]

        sections = [s for s in sections if s.text.strip()]
        if not sections:
            hint = "" if self._setting("DOCLING_OCR", True) else \
                " OCR is off (DOCLING_OCR=false): a scanned document has no text without it."
            raise LoaderError("Docling found no text in the file." + hint)

        pages = sorted(document.pages or {})
        loaded = self._document(
            sections,
            title=self._title(document),
            page_count=len(pages) if extension in PAGED_EXTENSIONS + SLIDE_EXTENSIONS and pages
            else None,
            tables=len(document.tables) or None,
            pictures=len(document.pictures) or None,
            docling_status=result.status.value,
            docling_errors=errors,
        )
        loaded.content_type = content_type.value
        loaded.page_unit = page_unit.value if page_unit else None
        return loaded

    # ------------------------- conversion -------------------------

    def _convert(self, file_path: str, extension: str):
        from docling.datamodel.base_models import ConversionStatus

        converter = self._converter()
        with _source_path(file_path, extension) as source, _convert_lock:
            try:
                result = converter.convert(source, raises_on_error=False)
            except Exception as error:  # unsupported format, model or backend failures
                self.logger.warning(f"Docling conversion failed: {type(error).__name__}: {error}")
                raise LoaderError(f"Docling could not convert the file: {error}")
        if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS) \
                or result.document is None:
            reasons = "; ".join(e.error_message for e in (result.errors or [])
                                [:MAX_REPORTED_ERRORS]) or result.status.value
            raise LoaderError(f"Docling could not convert the file: {reasons}")
        return result

    def _converter(self):
        """A converter per set of options, kept for the process: it loads
        its models once, on its first document of each kind."""
        ocr = bool(self._setting("DOCLING_OCR", True))
        tables = bool(self._setting("DOCLING_TABLE_STRUCTURE", True))
        timeout = self._setting("DOCLING_TIMEOUT")
        device = (self._setting("DOCLING_DEVICE") or "").strip().lower() or None
        artifacts = self._setting("DOCLING_ARTIFACTS_PATH") or None
        key = (ocr, tables, timeout, device, artifacts)
        with _converters_lock:
            if key not in _converters:
                _converters[key] = _build_converter(ocr, tables, timeout, device, artifacts)
            return _converters[key]

    # ------------------------- output -------------------------

    @staticmethod
    def _markdown(document, page: Optional[int] = None) -> str:
        return clean_text(document.export_to_markdown(
            page_no=page, image_placeholder="", escape_underscores=False, escape_html=False))

    @staticmethod
    def _table_sections(document) -> List[Section]:
        sections = []
        for number, table in enumerate(document.tables, start=1):
            rows = [[cell.text for cell in row] for row in table.data.grid]
            page = table.prov[0].page_no if table.prov else None
            section = table_section(rows, page=page or number)
            if section is not None:
                sections.append(section)
        return sections

    @staticmethod
    def _title(document) -> Optional[str]:
        for item in document.texts:
            label = getattr(item.label, "value", item.label)
            if label == "title" and (item.text or "").strip():
                return item.text.strip()[:500]
        return None


def _build_converter(ocr: bool, tables: bool, timeout: Optional[float],
                     device: Optional[str], artifacts: Optional[str]):
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import (DocumentConverter, ImageFormatOption,
                                            PdfFormatOption)

    options = PdfPipelineOptions(do_ocr=ocr, do_table_structure=tables,
                                 document_timeout=timeout, artifacts_path=artifacts)
    if device:
        try:
            options.accelerator_options = AcceleratorOptions(device=AcceleratorDevice(device))
        except ValueError:
            raise LoaderError(f"Unsupported DOCLING_DEVICE '{device}'. Supported: "
                              f"{[d.value for d in AcceleratorDevice]}")
    return DocumentConverter(format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_options=options),
        InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
    })


@contextmanager
def _source_path(file_path: str, extension: str):
    """The file as a path ending in its real extension (Docling picks the
    format from it); a link in a temporary folder when the name differs."""
    if not extension or file_path.lower().endswith("." + extension):
        yield Path(file_path)
        return
    with tempfile.TemporaryDirectory(prefix="pagelore-docling-") as folder:
        link = os.path.join(folder, "document." + extension)
        os.symlink(os.path.abspath(file_path), link)
        yield Path(link)
