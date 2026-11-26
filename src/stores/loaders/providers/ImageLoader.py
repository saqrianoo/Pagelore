from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text
from .ocr import ocr_image


class ImageLoader(LoaderInterface):
    """Text in images, with Tesseract OCR. Multi-page TIFFs and animated
    images give one section per frame."""

    LOADER = LoaderEnums.IMAGE
    EXTENSIONS = ("png", "jpg", "jpeg", "jfif", "gif", "bmp", "tif", "tiff", "webp",
                  "pbm", "pgm", "ppm", "pnm")
    CONTENT_TYPE = ContentTypeEnums.TEXT
    PAGE_UNIT = PageUnitEnums.FRAME
    REQUIRES = ("pytesseract", "PIL")
    EXTRA = "ocr"
    SYSTEM_TOOLS = ("tesseract",)
    DESCRIPTION = "Images, read with OCR (needs the ocr extra and Tesseract)"

    MAX_FRAMES = 500

    def load(self, file_path: str, file_name: str):
        from PIL import Image, ImageSequence, UnidentifiedImageError

        languages = self._setting("OCR_LANGUAGES", "eng")
        try:
            with Image.open(file_path) as image:
                size = image.size
                sections = []
                for number, frame in enumerate(ImageSequence.Iterator(image), start=1):
                    if number > self.MAX_FRAMES:
                        break
                    text = clean_text(ocr_image(frame.copy(), languages))
                    if text.strip():
                        sections.append(Section(text=text, page=number))
        except UnidentifiedImageError:
            raise LoaderError("The image could not be read.")
        if not sections:
            raise LoaderError("No text was found in the image.")
        return self._document(sections, width=size[0], height=size[1], ocr=True)
