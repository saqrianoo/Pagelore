from enum import Enum


class LoaderEnums(Enum):
    """The loader that extracted a document (stored in ``documents.loader``)."""

    TEXT = "TEXT"
    MARKDOWN = "MARKDOWN"
    CODE = "CODE"
    HTML = "HTML"
    SUBTITLE = "SUBTITLE"
    PDF = "PDF"
    DOCX = "DOCX"
    RTF = "RTF"
    PPTX = "PPTX"
    OPENDOCUMENT = "OPENDOCUMENT"
    LEGACY_OFFICE = "LEGACY_OFFICE"
    XLSX = "XLSX"
    XLS = "XLS"
    CSV = "CSV"
    JSON = "JSON"
    NOTEBOOK = "NOTEBOOK"
    COLUMNAR = "COLUMNAR"
    SQLITE = "SQLITE"
    EPUB = "EPUB"
    EMAIL = "EMAIL"
    OUTLOOK_MSG = "OUTLOOK_MSG"
    # A conversation or ticket as a JSON record (records.py).
    RECORD = "RECORD"
    IMAGE = "IMAGE"
    AUDIO = "AUDIO"
    DOCLING = "DOCLING"


class ExtractorEnums(Enum):
    """The main text extractor (DOCUMENT_EXTRACTOR, or a project's or an
    upload's ``extractor`` option)."""

    # Pagelore's own loader of each file type.
    NATIVE = "native"
    # Docling for every file type it reads; the native loaders for the rest.
    DOCLING = "docling"


class ContentTypeEnums(Enum):
    """What a document's text looks like; picks the ``auto`` chunking strategy."""

    TEXT = "text"
    MARKDOWN = "markdown"
    CODE = "code"
    TABLE = "table"
    JSON = "json"
    SLIDES = "slides"
    TRANSCRIPT = "transcript"


class SectionKindEnums(Enum):
    TEXT = "text"
    # Rendered as CSV: the header on the first line, then one row per line.
    TABLE = "table"
    # Pretty-printed JSON (``json.loads(section.text)`` gives the data back).
    JSON = "json"


class PageUnitEnums(Enum):
    """What a section's ``page`` number counts."""

    PAGE = "page"
    SLIDE = "slide"
    SHEET = "sheet"
    TABLE = "table"
    CHAPTER = "chapter"
    MESSAGE = "message"
    CELL = "cell"
    FRAME = "frame"


class TranscriptionProviderEnums(Enum):
    # faster-whisper on this machine (uv sync --extra audio)
    LOCAL = "LOCAL"
    # Any OpenAI-compatible /audio/transcriptions endpoint (OpenAI, Groq,
    # LocalAI, a whisper.cpp or Speaches server, ...)
    OPENAI = "OPENAI"
