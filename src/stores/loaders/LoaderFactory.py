import logging
import mimetypes
import os
import time
from typing import Dict, FrozenSet, List, Optional, Type

from utils import metrics, tracing
from utils.dates import MODIFIED

from .LoaderEnums import ExtractorEnums
from .LoaderInterface import (LoaderError, LoaderInterface, LoadedDocument,
                              UnsupportedFileTypeError, looks_like_text)
from .file_dates import file_modified
from .providers.AudioLoader import AudioLoader
from .providers.ColumnarLoader import ColumnarLoader
from .providers.DelimitedLoader import DelimitedLoader
from .providers.DoclingLoader import DOCLING_EXTENSIONS, DoclingLoader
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

# Types only Docling reads: they use it whenever it is installed, whatever
# the extractor.
DOCLING_ONLY_EXTENSIONS = tuple(e for e in DOCLING_EXTENSIONS if e not in _BY_EXTENSION)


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
    """Picks the loader of a file: the native loader of its type, or Docling
    when it is the extractor (DOCUMENT_EXTRACTOR, or a project's or an
    upload's ``extractor``) and reads the type."""

    def __init__(self, config=None):
        self.config = config
        self.logger = logging.getLogger("pagelore.loaders")

    def _setting(self, name: str, default=None):
        value = getattr(self.config, name, None) if self.config is not None else None
        return default if value is None else value

    # ------------------------- extractor -------------------------

    def resolve_extractor(self, extractor: Optional[str] = None) -> str:
        """The extractor asked for, else DOCUMENT_EXTRACTOR, else native."""
        value = extractor or self._setting("DOCUMENT_EXTRACTOR") or ExtractorEnums.NATIVE.value
        try:
            return ExtractorEnums(str(value).strip().lower()).value
        except ValueError:
            raise LoaderError(f"Unsupported extractor '{value}'. "
                              f"Supported: {[item.value for item in ExtractorEnums]}")

    def docling_extensions(self) -> FrozenSet[str]:
        """The types sent to Docling when it is the extractor (DOCLING_EXTENSIONS)."""
        chosen = self._setting("DOCLING_EXTENSIONS")
        if not chosen:
            return frozenset(DOCLING_EXTENSIONS)
        wanted = {e.strip().lower().lstrip(".") for e in str(chosen).split(",") if e.strip()}
        return frozenset(e for e in DOCLING_EXTENSIONS if e in wanted)

    def docling_available(self) -> bool:
        return not DoclingLoader.missing_requirements(self.config)

    def extractor_for(self, file_name: str, extractor: Optional[str] = None) -> str:
        """The extractor that reads this file: docling when it is the
        extractor and reads the type (or only Docling reads it), else native."""
        extension = file_extension(file_name)
        if extension in DOCLING_ONLY_EXTENSIONS:
            # Only Docling has a loader for it: without Docling the file can
            # still be read as text when its bytes look like text.
            return ExtractorEnums.DOCLING.value if self.docling_available() \
                else ExtractorEnums.NATIVE.value
        if self.resolve_extractor(extractor) == ExtractorEnums.DOCLING.value and \
                extension in self.docling_extensions():
            return ExtractorEnums.DOCLING.value
        return ExtractorEnums.NATIVE.value

    # ------------------------- loaders -------------------------

    def loader_class(self, file_name: str, file_path: Optional[str] = None,
                           extractor: Optional[str] = None) -> Type[LoaderInterface]:
        """The loader for a file name. Files of an unknown type are read as
        text when their bytes look like text (``file_path`` given)."""
        if self.extractor_for(file_name, extractor) == ExtractorEnums.DOCLING.value:
            return DoclingLoader
        return self.native_loader_class(file_name, file_path)

    def native_loader_class(self, file_name: str, file_path: Optional[str] = None
                            ) -> Type[LoaderInterface]:
        extension = file_extension(file_name)
        if extension in _BY_EXTENSION:
            return _BY_EXTENSION[extension]
        if os.path.basename(file_name).lower() in CODE_FILE_NAMES:
            return CodeLoader
        if file_path is not None:
            with open(file_path, "rb") as f:
                if looks_like_text(f.read(8192)):
                    return TextLoader
        if extension in DOCLING_ONLY_EXTENSIONS:
            raise UnsupportedFileTypeError(
                f"Unsupported file type '.{extension}': only Docling reads it, and it is "
                f"not installed on the server (uv sync --extra {DoclingLoader.EXTRA}).")
        raise UnsupportedFileTypeError(
            f"Unsupported file type '.{extension}'." if extension else
            "Files without an extension are only read when they contain text."
        )

    def create(self, file_name: str, file_path: Optional[str] = None,
                     extractor: Optional[str] = None) -> LoaderInterface:
        loader_class = self.loader_class(file_name, file_path, extractor)
        loader_class.check_available(self.config)
        return loader_class(self.config)

    def load(self, file_path: str, file_name: str,
                   extractor: Optional[str] = None) -> LoadedDocument:
        """Extract a file. ``metadata["extractor"]`` records the extractor
        that was to read it; when Docling fails (or is missing) and
        DOCLING_FALLBACK is on, the native loader reads it instead and
        ``metadata["docling_error"]`` says why."""
        chosen = self.extractor_for(file_name, extractor)
        extension = self._extension_label(file_name)
        started = time.perf_counter()
        with tracing.span("load", {"pagelore.extractor": chosen,
                                   "pagelore.extension": extension}) as current:
            try:
                if chosen == ExtractorEnums.NATIVE.value:
                    loaded = self.create(file_name, file_path, ExtractorEnums.NATIVE.value) \
                        .load(file_path, file_name)
                else:
                    loaded = self._load_with_docling(file_path, file_name)
            except Exception as error:
                loader = self._loader_label(file_name, file_path, chosen)
                elapsed = time.perf_counter() - started
                metrics.LOADER_DOCUMENTS.labels(loader=loader, extension=extension,
                                                outcome="failed").inc()
                metrics.LOADER_FAILURES.labels(loader=loader, extension=extension,
                                               error=type(error).__name__).inc()
                metrics.LOADER_DURATION.labels(loader=loader).observe(elapsed)
                tracing.mark_error(current, error)
                self.logger.warning(
                    f"'{file_name}': the {loader} loader failed after {elapsed * 1000:.0f}ms: "
                    f"{type(error).__name__}: {error}",
                    extra={"loader": loader, "extension": extension,
                           "duration_ms": round(elapsed * 1000, 1),
                           "error_type": type(error).__name__})
                raise
            elapsed = time.perf_counter() - started
            loader = loaded.loader or chosen
            metrics.LOADER_DOCUMENTS.labels(loader=loader, extension=extension,
                                            outcome="extracted").inc()
            metrics.LOADER_DURATION.labels(loader=loader).observe(elapsed)
            tracing.set_attributes(current, {"pagelore.loader": loader,
                                             "pagelore.sections": len(loaded.sections)})
            self.logger.debug(
                f"'{file_name}': {len(loaded.sections)} section(s) extracted by the {loader} "
                f"loader in {elapsed * 1000:.0f}ms",
                extra={"loader": loader, "extension": extension,
                       "sections": len(loaded.sections),
                       "duration_ms": round(elapsed * 1000, 1)})
        loaded.metadata = {**(loaded.metadata or {}), "extractor": chosen}
        modified = file_modified(file_path, file_extension(file_name))
        if modified:
            loaded.metadata[MODIFIED] = modified
        return loaded

    @staticmethod
    def _extension_label(file_name: str) -> str:
        """The file type as a metrics label: known types only (any other
        extension would make a series of its own)."""
        extension = file_extension(file_name)
        return extension if extension in _BY_EXTENSION or extension in DOCLING_EXTENSIONS \
            else "other"

    def _loader_label(self, file_name: str, file_path: Optional[str], chosen: str) -> str:
        if chosen != ExtractorEnums.NATIVE.value:
            return chosen
        try:
            return self.native_loader_class(file_name, file_path).LOADER.value
        except Exception:
            return "unsupported"

    def _load_with_docling(self, file_path: str, file_name: str) -> LoadedDocument:
        try:
            DoclingLoader.check_available(self.config)
            return DoclingLoader(self.config).load(file_path, file_name)
        except Exception as error:
            if not isinstance(error, LoaderError):
                self.logger.exception(f"'{file_name}': Docling failed: {error}")
                error = LoaderError(f"Docling failed ({type(error).__name__}); see the "
                                    "server logs.")
            if not self._setting("DOCLING_FALLBACK", True):
                raise error
            try:
                native = self.native_loader_class(file_name, file_path)
            except UnsupportedFileTypeError:
                raise error
            self.logger.warning(f"'{file_name}': {error} Extracting with the "
                                f"{native.LOADER.value} loader instead.")
            native.check_available(self.config)
            loaded = native(self.config).load(file_path, file_name)
            loaded.metadata = {**(loaded.metadata or {}), "docling_error": str(error)}
            return loaded

    def has_native_loader(self, file_name: str) -> bool:
        """Whether a native loader reads this type (by name; unknown types
        that turn out to be text are read too)."""
        return (file_extension(file_name) in _BY_EXTENSION
                or os.path.basename(file_name).lower() in CODE_FILE_NAMES)

    def is_supported(self, file_name: str) -> bool:
        extension = file_extension(file_name)
        return (extension in _BY_EXTENSION or is_archive(file_name)
                or os.path.basename(file_name).lower() in CODE_FILE_NAMES
                or (extension in DOCLING_ONLY_EXTENSIONS and self.docling_available()))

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
        missing = DoclingLoader.missing_requirements(self.config)
        types.append({
            "loader": DoclingLoader.LOADER.value,
            "description": DoclingLoader.DESCRIPTION,
            "extensions": sorted(self.docling_extensions() | set(DOCLING_ONLY_EXTENSIONS)),
            "content_type": DoclingLoader.CONTENT_TYPE.value,
            "page_unit": None,
            "available": not missing,
            "missing": missing,
            "extra": DoclingLoader.EXTRA,
        })
        types.append({
            "loader": "ARCHIVE",
            "description": "ZIP and TAR archives: each file inside becomes its own document",
            "extensions": list(ARCHIVE_EXTENSIONS),
            "content_type": None, "page_unit": None,
            "available": True, "missing": [], "extra": None,
        })
        return types
