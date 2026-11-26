import mimetypes
import os
from typing import Dict, List, Optional, Type

from .LoaderInterface import (LoaderInterface, LoadedDocument, UnsupportedFileTypeError,
                              looks_like_text)
from .providers.AudioLoader import AudioLoader
from .providers.ColumnarLoader import ColumnarLoader
from .providers.DelimitedLoader import DelimitedLoader
from .providers.DocxLoader import DocxLoader
from .providers.EPUBLoader import EPUBLoader
from .providers.EmailLoader import EmailLoader, OutlookMsgLoader
from .providers.HTMLLoader import HTMLLoader
from .providers.ImageLoader import ImageLoader
from .providers.JSONLoader import JSONLoader, NotebookLoader
from .providers.LegacyOfficeLoader import LegacyOfficeLoader
from .providers.OpenDocumentLoader import OpenDocumentLoader
from .providers.PDFLoader import PDFLoader
from .providers.PptxLoader import PptxLoader
from .providers.RTFLoader import RTFLoader
from .providers.SQLiteLoader import SQLiteLoader
from .providers.SpreadsheetLoader import XlsLoader, XlsxLoader
from .providers.SubtitleLoader import SubtitleLoader
from .providers.TextLoader import CODE_FILE_NAMES, CodeLoader, MarkdownLoader, TextLoader

# Heavy parsing libraries are imported inside each loader's ``load``, so a
# missing optional extra only affects its own file types.
LOADERS: List[Type[LoaderInterface]] = [
    TextLoader, MarkdownLoader, CodeLoader, HTMLLoader, SubtitleLoader,
    PDFLoader, DocxLoader, RTFLoader, PptxLoader, OpenDocumentLoader, LegacyOfficeLoader,
    XlsxLoader, XlsLoader, DelimitedLoader, JSONLoader, NotebookLoader, ColumnarLoader,
    SQLiteLoader, EPUBLoader, EmailLoader, OutlookMsgLoader, ImageLoader, AudioLoader,
]

# Unpacked into one document per file (DataController); not a loader.
ARCHIVE_EXTENSIONS = ("zip", "tar", "tgz", "tar.gz", "tbz2", "tar.bz2", "txz", "tar.xz")

# Markup that is read as plain text.
XML_EXTENSIONS = ("xml", "xsd", "xsl", "xslt", "rss", "atom", "opml", "plist", "wsdl",
                  "csproj", "fsproj", "vbproj", "props", "targets", "resx", "xaml", "rdf",
                  "dita", "dbk", "fodt", "tei")

_BY_EXTENSION: Dict[str, Type[LoaderInterface]] = {}
for _loader in LOADERS:
    for _extension in _loader.EXTENSIONS:
        assert _extension not in _BY_EXTENSION, f"Two loaders for .{_extension}"
        _BY_EXTENSION[_extension] = _loader
for _extension in XML_EXTENSIONS:
    _BY_EXTENSION.setdefault(_extension, TextLoader)


def file_extension(file_name: str) -> str:
    """Lower-case extension without the dot; ``tar.gz`` style for archives."""
    name = os.path.basename(file_name).lower()
    for double in ("tar.gz", "tar.bz2", "tar.xz"):
        if name.endswith("." + double):
            return double
    return os.path.splitext(name)[1].lstrip(".")


def is_archive(file_name: str) -> bool:
    return file_extension(file_name) in ARCHIVE_EXTENSIONS


def guess_mime_type(file_name: str) -> Optional[str]:
    return mimetypes.guess_type(file_name, strict=False)[0]


class LoaderFactory:
    def __init__(self, config=None):
        self.config = config

    def loader_class(self, file_name: str, file_path: Optional[str] = None
                     ) -> Type[LoaderInterface]:
        """The loader for a file name. Files of an unknown type are read as
        text when their bytes look like text (``file_path`` given)."""
        extension = file_extension(file_name)
        if extension in _BY_EXTENSION:
            return _BY_EXTENSION[extension]
        if os.path.basename(file_name).lower() in CODE_FILE_NAMES:
            return CodeLoader
        if file_path is not None:
            with open(file_path, "rb") as f:
                if looks_like_text(f.read(8192)):
                    return TextLoader
        raise UnsupportedFileTypeError(
            f"Unsupported file type '.{extension}'." if extension else
            "Files without an extension are only read when they contain text."
        )

    def create(self, file_name: str, file_path: Optional[str] = None) -> LoaderInterface:
        loader_class = self.loader_class(file_name, file_path)
        loader_class.check_available(self.config)
        return loader_class(self.config)

    def load(self, file_path: str, file_name: str) -> LoadedDocument:
        return self.create(file_name, file_path).load(file_path, file_name)

    def is_supported(self, file_name: str) -> bool:
        return (file_extension(file_name) in _BY_EXTENSION or is_archive(file_name)
                or os.path.basename(file_name).lower() in CODE_FILE_NAMES)

    def supported_file_types(self) -> List[dict]:
        """Every loader with its extensions and whether it is usable here."""
        types = []
        for loader in LOADERS:
            extensions = list(loader.EXTENSIONS)
            if loader is TextLoader:
                extensions += list(XML_EXTENSIONS)
            missing = loader.missing_requirements(self.config)
            types.append({
                "loader": loader.LOADER.value,
                "description": loader.DESCRIPTION,
                "extensions": extensions,
                "content_type": loader.CONTENT_TYPE.value,
                "page_unit": loader.PAGE_UNIT.value if loader.PAGE_UNIT else None,
                "available": not missing,
                "missing": missing,
                "extra": loader.EXTRA,
            })
        types.append({
            "loader": "ARCHIVE",
            "description": "ZIP and TAR archives: each file inside becomes its own document",
            "extensions": list(ARCHIVE_EXTENSIONS),
            "content_type": None, "page_unit": None,
            "available": True, "missing": [], "extra": None,
        })
        return types
