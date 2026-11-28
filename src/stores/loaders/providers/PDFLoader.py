import importlib.util

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text
from ..page_furniture import remove_headers_footers
from .ocr import ocr_available, ocr_image


class PDFLoader(LoaderInterface):
    """One section per page with pypdf. Pages without a text layer (scans)
    are OCR'd when the ``ocr`` extra and Tesseract are installed. Running
    headers and footers (lines repeated at the top or bottom of the pages,
    page numbers) are removed unless PDF_REMOVE_HEADERS_FOOTERS is off."""

    LOADER = LoaderEnums.PDF
    EXTENSIONS = ("pdf",)
    CONTENT_TYPE = ContentTypeEnums.TEXT
    PAGE_UNIT = PageUnitEnums.PAGE
    REQUIRES = ("pypdf",)
    DESCRIPTION = ("PDF, one section per page, without running headers and footers "
                   "(OCR for scanned pages with the ocr extra)")

    # A page with less text than this is treated as scanned.
    OCR_MIN_CHARS = 20
    OCR_RENDER_SCALE = 300 / 72  # 300 dpi

    def load(self, file_path: str, file_name: str):
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(file_path)
            if reader.is_encrypted and not reader.decrypt(""):
                raise LoaderError("The PDF is password protected.")
            pages = reader.pages
            page_count = len(pages)
        except LoaderError:
            raise
        except (PdfReadError, ValueError, KeyError, OSError) as error:
            raise LoaderError(f"The PDF could not be read: {error}")

        use_ocr = ocr_available() and importlib.util.find_spec("pypdfium2") is not None
        sections, ocr_pages, scanned_pages = [], [], []
        ocr_pdf = None  # opened on the first page that needs OCR
        try:
            for number, page in enumerate(pages, start=1):
                text, ocr_pdf = self._page_text(file_path, file_name, page, number,
                                                use_ocr, ocr_pdf, ocr_pages, scanned_pages)
                if text.strip():
                    sections.append(Section(text=text, page=number))
        finally:
            if ocr_pdf is not None:
                ocr_pdf.close()

        if not sections:
            hint = ("" if use_ocr else
                    " It may be a scanned PDF: install the ocr extra and Tesseract to read it.")
            raise LoaderError("The PDF has no extractable text." + hint)

        furniture = None
        if self._setting("PDF_REMOVE_HEADERS_FOOTERS", True):
            sections, removed = remove_headers_footers(sections)
            furniture = removed.to_metadata()

        info = reader.metadata or {}
        return self._document(
            sections,
            title=_str(info.get("/Title")),
            author=_str(info.get("/Author")),
            page_count=page_count,
            ocr_pages=ocr_pages,
            pages_without_text=scanned_pages,
            headers_footers_removed=furniture,
        )

    def _page_text(self, file_path, file_name, page, number, use_ocr, ocr_pdf,
                         ocr_pages, scanned_pages):
        try:
            text = clean_text(page.extract_text())
        except Exception as error:  # one broken page must not lose the document
            self.logger.warning(f"{file_name}: page {number}: {error}")
            text = ""
        if len(text.strip()) >= self.OCR_MIN_CHARS:
            return text, ocr_pdf
        if not use_ocr:
            if not text.strip():
                scanned_pages.append(number)
            return text, ocr_pdf

        try:
            if ocr_pdf is None:
                import pypdfium2 as pdfium
                ocr_pdf = pdfium.PdfDocument(file_path)
            image = ocr_pdf[number - 1].render(scale=self.OCR_RENDER_SCALE).to_pil()
            ocr_text = clean_text(ocr_image(image, self._setting("OCR_LANGUAGES", "eng")))
        except Exception as error:
            self.logger.warning(f"{file_name}: OCR of page {number} failed: {error}")
            ocr_text = ""
        if len(ocr_text.strip()) > len(text.strip()):
            ocr_pages.append(number)
            return ocr_text, ocr_pdf
        if not text.strip():
            scanned_pages.append(number)
        return text, ocr_pdf


def _str(value):
    return str(value).strip() if value else None
