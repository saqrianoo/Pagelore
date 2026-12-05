"""The render scale for OCR of a scanned PDF page (PDFLoader.ocr_scale)."""
import pytest

pdfium = pytest.importorskip("pypdfium2")
Image = pytest.importorskip("PIL.Image")

from stores.loaders.providers.PDFLoader import PDFLoader, ocr_scale  # noqa: E402

MAX = PDFLoader.OCR_RENDER_SCALE


def page_of(tmp_path, image, resolution):
    path = tmp_path / f"scan-{resolution}.pdf"
    image.save(path, "PDF", resolution=resolution)
    return pdfium.PdfDocument(str(path))[0]


def test_a_scan_is_read_at_its_own_resolution(tmp_path):
    # A PNG saved as a PDF at 72 dpi: a 22-inch page. 300 dpi would draw the
    # letters 4x too large; the scan's own pixels are used instead.
    page = page_of(tmp_path, Image.new("RGB", (1600, 1600), "white"), 72)
    assert ocr_scale(page, MAX) == pytest.approx(1.0)
    page = page_of(tmp_path, Image.new("RGB", (1240, 1754), "white"), 150)
    assert ocr_scale(page, MAX) == pytest.approx(150 / 72)


def test_never_above_300_dpi(tmp_path):
    page = page_of(tmp_path, Image.new("RGB", (2480, 3508), "white"), 600)
    assert ocr_scale(page, MAX) == pytest.approx(MAX)


def test_a_page_without_a_scan_uses_300_dpi(tmp_path):
    path = tmp_path / "blank.pdf"
    document = pdfium.PdfDocument.new()
    document.new_page(595, 842)
    document.save(str(path))
    assert ocr_scale(pdfium.PdfDocument(str(path))[0], MAX) == MAX
