"""Optical character recognition with Tesseract (uv sync --extra ocr, plus
the tesseract program: apt install tesseract-ocr / brew install tesseract)."""
import importlib.util
import shutil

OCR_MODULES = ("pytesseract", "PIL")


def ocr_available() -> bool:
    return (all(importlib.util.find_spec(m) is not None for m in OCR_MODULES)
            and shutil.which("tesseract") is not None)


def ocr_image(image, languages: str = "eng") -> str:
    """Text of a PIL image. ``languages`` is Tesseract's ``-l`` value,
    e.g. ``eng`` or ``eng+ara`` (each needs its traineddata installed)."""
    import pytesseract

    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    return pytesseract.image_to_string(image, lang=languages or "eng")
