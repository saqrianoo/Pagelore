from enum import Enum


class ChunkingStrategyEnums(Enum):
    # Picks one from the document's content type (see ChunkerFactory).
    AUTO = "auto"
    # Fixed windows of chunk_size characters / tokens, chunk_overlap apart.
    FIXED = "fixed"
    # Fixed windows counted in tokens (same as fixed + length_unit=tokens).
    TOKEN = "token"
    # Paragraphs, then lines, then sentences, then words, merged up to chunk_size.
    RECURSIVE = "recursive"
    # Whole sentences merged up to chunk_size.
    SENTENCE = "sentence"
    # Whole paragraphs merged up to chunk_size.
    PARAGRAPH = "paragraph"
    # One chunk per page / slide / sheet / chapter / message (split if too long).
    PAGE = "page"
    # Markdown heading sections, with the heading path in the metadata.
    MARKDOWN = "markdown"
    # Source code split at class / function boundaries of its language.
    CODE = "code"
    # Sentences grouped where the embedding meaning shifts.
    SEMANTIC = "semantic"
    # Table rows grouped with the header repeated in every chunk.
    TABLE = "table"
    # JSON split into smaller valid JSON objects.
    JSON = "json"


class LengthUnitEnums(Enum):
    CHARS = "chars"
    # Counted with tiktoken (uv sync --extra tiktoken).
    TOKENS = "tokens"


class TableFormatEnums(Enum):
    # The header line, then one CSV row per line.
    CSV = "csv"
    # A markdown table.
    MARKDOWN = "markdown"
    # One "column: value" line per cell, rows separated by a blank line.
    KEY_VALUE = "key_value"


class SemanticThresholdEnums(Enum):
    # Split where the distance is above this percentile (default 95).
    PERCENTILE = "percentile"
    # Split where the distance is this many standard deviations above the mean (default 3).
    STANDARD_DEVIATION = "standard_deviation"
    # Split where the distance is this many interquartile ranges above the mean (default 1.5).
    INTERQUARTILE = "interquartile"
    # Split where the change in distance is above this percentile (default 95).
    GRADIENT = "gradient"


SEMANTIC_DEFAULT_AMOUNTS = {
    SemanticThresholdEnums.PERCENTILE: 95.0,
    SemanticThresholdEnums.STANDARD_DEVIATION: 3.0,
    SemanticThresholdEnums.INTERQUARTILE: 1.5,
    SemanticThresholdEnums.GRADIENT: 95.0,
}
