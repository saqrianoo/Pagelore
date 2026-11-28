import bisect
import logging
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional

from ..loaders.LoaderEnums import ExtractorEnums
from ..loaders.LoaderInterface import LoadedDocument, Section
from .ChunkingEnums import (SEMANTIC_DEFAULT_AMOUNTS, ChunkingStrategyEnums, LengthUnitEnums,
                            SemanticThresholdEnums, TableFormatEnums)
from .splitting import (DEFAULT_SEPARATORS, ChunkingError, LengthFunction, Span,
                        compile_separators, split_and_merge)

MIN_CHUNK_SIZE = 20
MAX_CHUNK_SIZE = 100_000


def _enum_value(enum, value, setting: str) -> str:
    try:
        return enum(str(value).lower()).value
    except ValueError:
        raise ChunkingError(f"Unsupported {setting} '{value}'. "
                            f"Supported: {[item.value for item in enum]}")


@dataclass
class ChunkingConfig:
    """How to extract and split documents. Stored with every document
    (``documents.chunking``)."""

    # The main text extractor: native | docling (DOCUMENT_EXTRACTOR). A
    # document extracted with another one is extracted again from its file.
    extractor: str = ExtractorEnums.NATIVE.value
    strategy: str = ChunkingStrategyEnums.AUTO.value
    chunk_size: int = 1000
    chunk_overlap: int = 200
    length_unit: str = LengthUnitEnums.CHARS.value
    token_encoding: str = "cl100k_base"
    # Custom separators for the recursive strategy, tried in order ("" = hard split).
    separators: Optional[List[str]] = None
    separators_regex: bool = False
    # Programming language for the code strategy (default: from the file extension).
    language: Optional[str] = None
    # Table strategy: a fixed number of rows per chunk (default: fill chunk_size).
    rows_per_chunk: Optional[int] = None
    table_format: str = TableFormatEnums.CSV.value
    # Semantic strategy.
    semantic_threshold_type: str = SemanticThresholdEnums.PERCENTILE.value
    semantic_threshold_amount: Optional[float] = None
    semantic_buffer_size: int = 1
    # Prefix each chunk's embedding text with a <document_metadata> block
    # (file name, title, pages, headings). The stored chunk text stays clean.
    contextual_header: bool = False
    # Contextual retrieval: an LLM-written context situating each chunk in
    # its document, embedded and keyword-indexed with it (stored apart).
    llm_context: bool = False
    # Small-to-big retrieval: also group consecutive chunks into parents of
    # about this size (length_unit). The chunks are embedded and searched;
    # searches return their parent. None (or 0) = no parents.
    parent_chunk_size: Optional[int] = None

    @classmethod
    def from_settings(cls, settings=None, **overrides) -> "ChunkingConfig":
        """Defaults from CHUNKING_* / CHUNK_* settings; ``None`` overrides are ignored."""
        values = {}
        if settings is not None:
            for name, setting in (("extractor", "DOCUMENT_EXTRACTOR"),
                                  ("strategy", "CHUNKING_STRATEGY"), ("chunk_size", "CHUNK_SIZE"),
                                  ("chunk_overlap", "CHUNK_OVERLAP"),
                                  ("length_unit", "CHUNK_LENGTH_UNIT"),
                                  ("token_encoding", "CHUNK_TOKEN_ENCODING"),
                                  ("contextual_header", "CHUNK_CONTEXTUAL_HEADER"),
                                  ("llm_context", "CHUNK_LLM_CONTEXT"),
                                  ("parent_chunk_size", "PARENT_CHUNK_SIZE")):
                value = getattr(settings, setting, None)
                if value is not None:
                    values[name] = value
        known = {f.name for f in fields(cls)}
        for name, value in overrides.items():
            if name not in known:
                raise ChunkingError(f"Unknown chunking option '{name}'.")
            if value is not None:
                values[name] = value
        # A smaller chunk_size than the default overlap: shrink the default
        # overlap instead of rejecting a request that never set one.
        size = values.get("chunk_size", cls.chunk_size)
        if overrides.get("chunk_overlap") is None and isinstance(size, int) and \
                values.get("chunk_overlap", cls.chunk_overlap) >= size:
            values["chunk_overlap"] = size // 5
        # Likewise a default parent size the request's chunk_size outgrew: no
        # parents, rather than an error the request did not cause.
        parent = values.get("parent_chunk_size")
        if overrides.get("parent_chunk_size") is None and isinstance(size, int) and \
                isinstance(parent, int) and 0 < parent <= size:
            values["parent_chunk_size"] = None
        return cls(**values).validate()

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ChunkingConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known}).validate()

    def validate(self) -> "ChunkingConfig":
        self.extractor = _enum_value(ExtractorEnums, self.extractor, "extractor")
        self.strategy = _enum_value(ChunkingStrategyEnums, self.strategy, "chunking strategy")
        self.length_unit = _enum_value(LengthUnitEnums, self.length_unit, "length unit")
        self.table_format = _enum_value(TableFormatEnums, self.table_format, "table format")
        self.semantic_threshold_type = _enum_value(
            SemanticThresholdEnums, self.semantic_threshold_type, "semantic threshold type")
        if self.strategy == ChunkingStrategyEnums.TOKEN.value:
            self.length_unit = LengthUnitEnums.TOKENS.value

        if not isinstance(self.chunk_size, int) or not MIN_CHUNK_SIZE <= self.chunk_size <= MAX_CHUNK_SIZE:
            raise ChunkingError(f"chunk_size must be between {MIN_CHUNK_SIZE} and {MAX_CHUNK_SIZE}.")
        if not isinstance(self.chunk_overlap, int) or not 0 <= self.chunk_overlap < self.chunk_size:
            raise ChunkingError("chunk_overlap must be at least 0 and smaller than chunk_size.")
        if self.parent_chunk_size == 0:
            self.parent_chunk_size = None
        if self.parent_chunk_size is not None and (
                not isinstance(self.parent_chunk_size, int) or
                not self.chunk_size < self.parent_chunk_size <= MAX_CHUNK_SIZE):
            raise ChunkingError(f"parent_chunk_size must be larger than chunk_size and at most "
                                f"{MAX_CHUNK_SIZE} (or 0 for no parent chunks).")
        if self.rows_per_chunk is not None and self.rows_per_chunk < 1:
            raise ChunkingError("rows_per_chunk must be a positive integer.")
        if not 0 <= self.semantic_buffer_size <= 10:
            raise ChunkingError("semantic_buffer_size must be between 0 and 10.")
        if self.semantic_threshold_amount is None:
            self.semantic_threshold_amount = SEMANTIC_DEFAULT_AMOUNTS[
                SemanticThresholdEnums(self.semantic_threshold_type)]
        if self.semantic_threshold_amount < 0:
            raise ChunkingError("semantic_threshold_amount must not be negative.")
        if self.separators is not None:
            if not self.separators or not all(isinstance(s, str) for s in self.separators):
                raise ChunkingError("separators must be a non-empty list of strings.")
            compile_separators(self.separators, self.separators_regex)
        if self.language:
            self.language = self.language.lower()
        return self

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Chunk:
    """A piece of a document. ``char_start``/``char_end`` locate it in the
    document text (the sections joined by blank lines); table and JSON
    chunks re-render their text, so the range covers their source rows."""

    text: str
    char_start: int
    char_end: int
    metadata: Dict[str, Any] = field(default_factory=dict)
    chunk_index: int = 0


@dataclass
class SectionSpan:
    start: int
    end: int
    index: int
    section: Section


class DocumentText:
    """A document's sections joined into one text, with each section's range."""

    SEPARATOR = "\n\n"

    def __init__(self, document: LoadedDocument):
        self.document = document
        parts, self.spans, position = [], [], 0
        for index, section in enumerate(document.sections):
            if parts:
                parts.append(self.SEPARATOR)
                position += len(self.SEPARATOR)
            parts.append(section.text)
            self.spans.append(SectionSpan(position, position + len(section.text), index, section))
            position += len(section.text)
        self.text = "".join(parts)
        self._starts = [span.start for span in self.spans]

    def sections_in(self, start: int, end: int) -> List[SectionSpan]:
        """Sections overlapping ``[start, end)``."""
        first = max(bisect.bisect_right(self._starts, start) - 1, 0)
        found = []
        for span in self.spans[first:]:
            if span.start >= end and found:
                break
            if span.end > start and span.start < max(end, start + 1):
                found.append(span)
        return found


class ChunkerInterface(ABC):
    """One chunking strategy. ``split`` returns chunks with their character
    ranges and strategy-specific metadata; ChunkerFactory adds the pages,
    titles, timestamps and indexes."""

    STRATEGY: ChunkingStrategyEnums
    DESCRIPTION: str = ""
    # Calls the embedding model while chunking (semantic).
    NEEDS_EMBEDDINGS = False

    def __init__(self, config: ChunkingConfig, embedding_client=None):
        self.config = config
        self.embedding_client = embedding_client
        self.length = LengthFunction(config.length_unit, config.token_encoding)
        self.logger = logging.getLogger(self.__class__.__name__)

    @abstractmethod
    def split(self, document: DocumentText) -> List[Chunk]:
        ...

    # ------------------------- helpers -------------------------

    def default_patterns(self):
        if self.config.separators:
            return compile_separators(self.config.separators, self.config.separators_regex)
        return compile_separators(DEFAULT_SEPARATORS, True)

    def split_range(self, text: str, start: int, end: int, patterns=None) -> List[Span]:
        """``[start, end)`` split recursively into chunk-sized, overlapping spans."""
        return split_and_merge(text, start, end, patterns or self.default_patterns(),
                               self.length, self.config.chunk_size, self.config.chunk_overlap)

    @staticmethod
    def chunks_from_spans(text: str, spans: List[Span], **metadata) -> List[Chunk]:
        return [Chunk(text=text[a:b], char_start=a, char_end=b, metadata=dict(metadata))
                for a, b in spans]
