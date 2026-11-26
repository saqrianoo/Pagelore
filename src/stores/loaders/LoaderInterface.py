from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import codecs
import csv
import importlib.util
import io
import logging
import re
import shutil

from .LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums, SectionKindEnums


class LoaderError(ValueError):
    """The file can not be read: corrupt, encrypted, empty, or the wrong type.
    The message is safe to show to the user."""


class UnsupportedFileTypeError(LoaderError):
    pass


class LoaderUnavailableError(LoaderError):
    """The loader needs an optional extra or a system tool that is missing."""


@dataclass
class Section:
    """A piece of a document with its own location: a PDF page, a slide, a
    sheet, an ebook chapter, an email, a transcript segment, ...

    ``page`` is 1-based and counts the document's ``page_unit``; None when
    the format has no pages (a text file, a CSV). Audio segments carry
    ``start_time``/``end_time`` in seconds instead.
    """

    text: str
    page: Optional[int] = None
    title: Optional[str] = None
    kind: str = SectionKindEnums.TEXT.value
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, {})}

    @classmethod
    def from_dict(cls, data: dict) -> "Section":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


@dataclass
class LoadedDocument:
    sections: List[Section]
    loader: str
    content_type: str = ContentTypeEnums.TEXT.value
    page_unit: Optional[str] = None
    # title, author, page_count, language, sheet names, ...
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def text_length(self) -> int:
        return sum(len(s.text) for s in self.sections)


class LoaderInterface(ABC):
    """Extracts the text of one file type into ``Section``s.

    Loaders are synchronous and read from a local path (the upload is
    streamed to a temporary file first). They raise ``LoaderError`` with a
    user-facing message when a file can not be read.
    """

    LOADER: LoaderEnums
    # Lower-case extensions without the dot.
    EXTENSIONS: Tuple[str, ...] = ()
    CONTENT_TYPE: ContentTypeEnums = ContentTypeEnums.TEXT
    PAGE_UNIT: Optional[PageUnitEnums] = None
    # Python modules the loader imports, the pip extra that installs them,
    # and executables it runs.
    REQUIRES: Tuple[str, ...] = ()
    EXTRA: Optional[str] = None
    SYSTEM_TOOLS: Tuple[str, ...] = ()
    DESCRIPTION: str = ""

    def __init__(self, settings=None):
        self.settings = settings
        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    def load(self, file_path: str, file_name: str) -> LoadedDocument:
        pass

    # ------------------------- availability -------------------------

    @classmethod
    def missing_requirements(cls, settings=None) -> List[str]:
        """What is missing to use this loader (empty when it is usable)."""
        missing = []
        modules = [m for m in cls.REQUIRES if importlib.util.find_spec(m) is None]
        if modules:
            extra = f" (uv sync --extra {cls.EXTRA})" if cls.EXTRA else ""
            missing.append(f"Python packages {modules}{extra}")
        for tool in cls.SYSTEM_TOOLS:
            if shutil.which(tool) is None:
                missing.append(f"the '{tool}' program")
        return missing

    @classmethod
    def check_available(cls, settings=None):
        missing = cls.missing_requirements(settings)
        if missing:
            raise LoaderUnavailableError(
                f"{cls.LOADER.value} files need {' and '.join(missing)}, which "
                "is not installed on the server."
            )

    # ------------------------- helpers -------------------------

    def _document(self, sections: List[Section], **metadata) -> LoadedDocument:
        sections = [s for s in sections if s.text and s.text.strip()]
        if not sections:
            raise LoaderError("No text could be extracted from the file.")
        return LoadedDocument(
            sections=sections,
            loader=self.LOADER.value,
            content_type=self.CONTENT_TYPE.value,
            page_unit=self.PAGE_UNIT.value if self.PAGE_UNIT else None,
            metadata={k: v for k, v in metadata.items() if v not in (None, "", [], {})},
        )

    def _setting(self, name: str, default=None):
        value = getattr(self.settings, name, None) if self.settings is not None else None
        return default if value is None else value


# ------------------------- text helpers -------------------------

_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MANY_BLANK_LINES = re.compile(r"\n[ \t]*(?:\n[ \t]*){2,}")


def decode_bytes(data: bytes) -> str:
    """Decode a text file: a BOM's encoding, else UTF-8, else Windows-1252."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            return data.decode(encoding, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def looks_like_text(data: bytes) -> bool:
    """Whether a file of unknown type is text (no NUL bytes, decodes)."""
    sample = data[:8192]
    if any(sample.startswith(bom) for bom, _ in _BOMS):
        return True
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError as error:
        # A multi-byte character cut by the sample boundary is still text.
        return error.start >= len(sample) - 3


def read_text_file(file_path: str) -> str:
    with open(file_path, "rb") as f:
        return decode_bytes(f.read())


def clean_text(text: Optional[str]) -> str:
    """Normalize newlines, drop control characters (Postgres text rejects
    NUL) and collapse runs of blank lines. Keeps indentation."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = _CONTROL_CHARS.sub("", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = _MANY_BLANK_LINES.sub("\n\n", text)
    return text.strip("\n")


# ------------------------- table helpers -------------------------

def cell_to_str(value) -> str:
    """One spreadsheet / table cell as single-line text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if value != value:  # NaN
            return ""
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if hasattr(value, "isoformat"):  # date, datetime, time
        text = value.isoformat()
        return text[:-9] if text.endswith("T00:00:00") else text
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (dict, list, tuple)):
        import json
        return json.dumps(value, ensure_ascii=False, default=str)
    text = str(value)
    if "\n" in text or "\r" in text:
        text = " ".join(text.split())
    return _CONTROL_CHARS.sub("", text)


def trim_rows(rows: List[List[str]]) -> List[List[str]]:
    """Drop empty rows and the empty columns at the right of the table."""
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return []
    width = max(
        (max((i + 1 for i, cell in enumerate(row) if cell.strip()), default=0) for row in rows),
        default=0,
    )
    return [(row + [""] * width)[:width] for row in rows]


def render_table(rows: List[List[str]]) -> str:
    """CSV text, one row per line (cells never contain newlines); the first
    row is the header. ``TableChunker`` parses it back line by line."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([cell_to_str(cell) if not isinstance(cell, str) else
                         (" ".join(cell.split()) if ("\n" in cell or "\r" in cell) else cell)
                         for cell in row])
    return buffer.getvalue().rstrip("\n")


def table_section(rows: List[List], page: Optional[int] = None,
                  title: Optional[str] = None, **metadata) -> Optional[Section]:
    rows = trim_rows([[cell_to_str(c) for c in row] for row in rows])
    if not rows:
        return None
    return Section(
        text=render_table(rows),
        page=page,
        title=title,
        kind=SectionKindEnums.TABLE.value,
        metadata={"rows": len(rows) - 1, "columns": len(rows[0]), **metadata},
    )


def markdown_table(rows: List[List[str]]) -> str:
    """A small table embedded in prose (Word, slides, ebooks)."""
    rows = trim_rows([[cell_to_str(c).replace("|", "\\|") for c in row] for row in rows])
    if not rows:
        return ""
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0])]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return "\n".join(lines)
