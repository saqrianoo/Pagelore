import posixpath
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import unquote

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section
from .HTMLLoader import html_to_markdown

_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
_OPF = "{http://www.idpf.org/2007/opf}"
_DC = "{http://purl.org/dc/elements/1.1/}"


class EPUBLoader(LoaderInterface):
    """EPUB ebooks: one section per spine document (usually a chapter), in
    reading order, converted to Markdown."""

    LOADER = LoaderEnums.EPUB
    EXTENSIONS = ("epub",)
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    PAGE_UNIT = PageUnitEnums.CHAPTER
    REQUIRES = ("bs4", "markdownify")
    DESCRIPTION = "EPUB ebooks, one section per chapter"

    def load(self, file_path: str, file_name: str):
        try:
            with zipfile.ZipFile(file_path) as archive:
                container = ET.fromstring(archive.read("META-INF/container.xml"))
                rootfile = container.find(f".//{_CONTAINER}rootfile")
                opf_path = rootfile.get("full-path")
                opf = ET.fromstring(archive.read(opf_path))
                base = posixpath.dirname(opf_path)

                manifest = {item.get("id"): item for item in opf.iter(f"{_OPF}item")}
                sections = []
                for itemref in opf.iter(f"{_OPF}itemref"):
                    item = manifest.get(itemref.get("idref"))
                    if item is None or "html" not in (item.get("media-type") or ""):
                        continue
                    path = posixpath.normpath(posixpath.join(base, unquote(item.get("href"))))
                    try:
                        html = archive.read(path)
                    except KeyError:
                        continue
                    markdown, title = html_to_markdown(html)
                    if markdown.strip():
                        sections.append(Section(text=markdown, page=len(sections) + 1,
                                                title=title))
        except (zipfile.BadZipFile, KeyError, AttributeError, ET.ParseError) as error:
            raise LoaderError(f"The EPUB could not be read: {error}")

        title = opf.find(f".//{_DC}title")
        author = opf.find(f".//{_DC}creator")
        language = opf.find(f".//{_DC}language")
        return self._document(
            sections,
            title=title.text if title is not None else None,
            author=author.text if author is not None else None,
            language=language.text if language is not None else None,
            chapter_count=len(sections),
        )
