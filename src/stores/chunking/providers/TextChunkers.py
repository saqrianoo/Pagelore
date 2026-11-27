from typing import List

from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText
from ..ChunkingEnums import ChunkingStrategyEnums
from ..splitting import (PARAGRAPH_PATTERN, SENTENCE_PATTERN, compile_separators, trim_span)


class FixedChunker(ChunkerInterface):
    """Windows of exactly ``chunk_size`` characters (or tokens), each starting
    ``chunk_overlap`` before the end of the last; ignores sentence and word
    boundaries."""

    STRATEGY = ChunkingStrategyEnums.FIXED
    DESCRIPTION = "Fixed-size windows of chunk_size characters or tokens, with chunk_overlap"

    def split(self, document: DocumentText) -> List[Chunk]:
        text = document.text
        spans = []
        for a, b in self.length.windows(text, 0, len(text), self.config.chunk_size,
                                        self.config.chunk_overlap):
            trimmed = trim_span(text, a, b)
            if trimmed:
                spans.append(trimmed)
        return self.chunks_from_spans(text, spans)


class TokenChunker(FixedChunker):
    """Fixed windows counted in tokens (tiktoken, ``token_encoding``)."""

    STRATEGY = ChunkingStrategyEnums.TOKEN
    DESCRIPTION = "Fixed-size windows of chunk_size tokens (tiktoken), with chunk_overlap"


class RecursiveChunker(ChunkerInterface):
    """Splits by paragraphs, then sentences, lines, words and characters
    (or the configured ``separators``), only as far as needed, then merges
    neighbouring pieces up to ``chunk_size`` with ``chunk_overlap``."""

    STRATEGY = ChunkingStrategyEnums.RECURSIVE
    DESCRIPTION = ("Paragraphs, then sentences, lines and words, merged up to chunk_size "
                   "(custom separators supported)")

    def split(self, document: DocumentText) -> List[Chunk]:
        text = document.text
        return self.chunks_from_spans(text, self.split_range(text, 0, len(text)))


class SentenceChunker(ChunkerInterface):
    """Whole sentences merged up to ``chunk_size``; a sentence longer than
    that is split at words."""

    STRATEGY = ChunkingStrategyEnums.SENTENCE
    DESCRIPTION = "Whole sentences merged up to chunk_size (long sentences split at words)"

    def split(self, document: DocumentText) -> List[Chunk]:
        text = document.text
        patterns = compile_separators([SENTENCE_PATTERN, r"\n", r"\s+", ""], True)
        return self.chunks_from_spans(text, self.split_range(text, 0, len(text), patterns))


class ParagraphChunker(ChunkerInterface):
    """Whole paragraphs merged up to ``chunk_size``; a paragraph longer than
    that is split at lines, then sentences, then words."""

    STRATEGY = ChunkingStrategyEnums.PARAGRAPH
    DESCRIPTION = "Whole paragraphs merged up to chunk_size (long paragraphs split further)"

    def split(self, document: DocumentText) -> List[Chunk]:
        text = document.text
        patterns = compile_separators([PARAGRAPH_PATTERN, r"\n", SENTENCE_PATTERN, r"\s+", ""],
                                      True)
        return self.chunks_from_spans(text, self.split_range(text, 0, len(text), patterns))


class PageChunker(ChunkerInterface):
    """One chunk per section: a page, slide, sheet, chapter, message, cell
    or transcript segment. Sections longer than ``chunk_size`` are split
    recursively; short ones are never merged, so every chunk cites exactly
    one page."""

    STRATEGY = ChunkingStrategyEnums.PAGE
    DESCRIPTION = ("One chunk per page / slide / sheet / chapter / message "
                   "(long ones split recursively)")

    def split(self, document: DocumentText) -> List[Chunk]:
        text, chunks = document.text, []
        for span in document.spans:
            chunks.extend(self.chunks_from_spans(text, self.split_range(text, span.start, span.end)))
        return chunks
