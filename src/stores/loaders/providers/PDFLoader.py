import importlib.util

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text
from ..page_furniture import remove_headers_footers
from .ocr import ocr_available, ocr_image
from .pdf_rtl import RTL_LETTERS, rtl_page_text, textpage_chars


class PDFLoader(LoaderInterface):
    """One section per page with pypdf. Pages in a right-to-left script
    (Arabic, Hebrew, ...) are rebuilt from pypdfium2's character positions
    instead (see ``pdf_rtl``): pypdf returns the words of their lines
    reversed. Pages without a text layer (scans) are OCR'd when the ``ocr``
    extra and Tesseract are installed. Running headers and footers (lines
    repeated at the top or bottom of the pages, page numbers) are removed
    unless PDF_REMOVE_HEADERS_FOOTERS is off."""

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

        has_pdfium = importlib.util.find_spec("pypdfium2") is not None
        use_ocr = has_pdfium and ocr_available()
        sections, ocr_pages, scanned_pages = [], [], []
        pdfium_pdf = [None]  # opened on the first page that needs pypdfium2
        try:
            for number, page in enumerate(pages, start=1):
                text = self._page_text(file_path, file_name, page, number, has_pdfium,
                                       use_ocr, pdfium_pdf, ocr_pages, scanned_pages)
                if text.strip():
                    sections.append(Section(text=text, page=number))
        finally:
            if pdfium_pdf[0] is not None:
                pdfium_pdf[0].close()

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

    def _page_text(self, file_path, file_name, page, number, has_pdfium, use_ocr,
                   pdfium_pdf, ocr_pages, scanned_pages) -> str:
        """The page's text. ``pdfium_pdf`` holds the pypdfium2 document,
        opened on first use and shared by the pages."""
        try:
            text = clean_text(page.extract_text())
        except Exception as error:  # one broken page must not lose the document
            self.logger.warning(f"{file_name}: page {number}: {error}")
            text = ""
        if has_pdfium and RTL_LETTERS.search(text):
            try:
                text_page = self._pdfium_page(file_path, pdfium_pdf, number).get_textpage()
                try:
                    logical = clean_text(rtl_page_text(textpage_chars(text_page)))
                finally:
                    text_page.close()
                if logical.strip():
                    text = logical
            except Exception as error:  # keep pypdf's text
                self.logger.warning(f"{file_name}: page {number}: {error}")
        if len(text.strip()) >= self.OCR_MIN_CHARS:
            return text
        if not use_ocr:
            if not text.strip():
                scanned_pages.append(number)
            return text

        try:
            pdf_page = self._pdfium_page(file_path, pdfium_pdf, number)
            image = pdf_page.render(scale=ocr_scale(pdf_page, self.OCR_RENDER_SCALE)).to_pil()
            ocr_text = clean_text(ocr_image(image, self._setting("OCR_LANGUAGES", "eng")))
        except Exception as error:
            self.logger.warning(f"{file_name}: OCR of page {number} failed: {error}")
            ocr_text = ""
        if len(ocr_text.strip()) > len(text.strip()):
            ocr_pages.append(number)
            return ocr_text
        if not text.strip():
            scanned_pages.append(number)
        return text

    @staticmethod
    def _pdfium_page(file_path, pdfium_pdf, number):
        if pdfium_pdf[0] is None:
            import pypdfium2 as pdfium
            pdfium_pdf[0] = pdfium.PdfDocument(file_path)
        return pdfium_pdf[0][number - 1]


def ocr_scale(page, max_scale: float) -> float:
    """Render scale for OCR of a pypdfium2 page. A scanned page (an image
    covering most of it) is rendered at the scan's own resolution, as an
    uploaded image would be read: rendering it larger adds no detail, and
    Tesseract misreads letters drawn too large (an image saved as a PDF at
    72 dpi makes a page 20+ inches wide). Never above ``max_scale``."""
    try:
        import pypdfium2.raw as pdfium_c

        width, height = page.get_size()
        native = None
        for image in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=3):
            px = image.get_px_size() if hasattr(image, "get_px_size") else image.get_size()
            left, bottom, right, top = (image.get_bounds() if hasattr(image, "get_bounds")
                                        else image.get_pos())
            shown_w, shown_h = abs(right - left), abs(top - bottom)
            if shown_w * shown_h < 0.5 * width * height:
                continue  # a logo or a figure, not a scan of the page
            scale = max(px[0] / shown_w, px[1] / shown_h)
            native = scale if native is None else max(native, scale)
    except Exception:  # an unusual page: the default resolution
        return max_scale
    return max_scale if not native else min(max_scale, native)


def _str(value):
    return str(value).strip() if value else None
