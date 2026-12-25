import logging
from typing import Dict, List, Optional, Type

from utils.record_fields import RECORD_TYPE

from ..loaders.LoaderEnums import ContentTypeEnums
from ..loaders.LoaderInterface import LoadedDocument
from .ChunkerInterface import Chunk, ChunkerInterface, ChunkingConfig, DocumentText
from .ChunkingEnums import ChunkingStrategyEnums
from .providers.CodeChunker import CodeChunker
from .providers.JSONChunker import JSONChunker
from .providers.MarkdownChunker import MarkdownChunker
from .providers.SemanticChunker import SemanticChunker
from .providers.TableChunker import TableChunker
from .providers.TextChunkers import (FixedChunker, PageChunker, ParagraphChunker,
                                     RecursiveChunker, SentenceChunker, TokenChunker)

CHUNKERS: Dict[ChunkingStrategyEnums, Type[ChunkerInterface]] = {
    chunker.STRATEGY: chunker for chunker in (
        FixedChunker, TokenChunker, RecursiveChunker, SentenceChunker, ParagraphChunker,
        PageChunker, MarkdownChunker, CodeChunker, SemanticChunker, TableChunker, JSONChunker)
}

# What ``auto`` picks for each content type (anything else: recursive).
AUTO_STRATEGIES = {
    ContentTypeEnums.MARKDOWN.value: ChunkingStrategyEnums.MARKDOWN,
    ContentTypeEnums.CODE.value: ChunkingStrategyEnums.CODE,
    ContentTypeEnums.TABLE.value: ChunkingStrategyEnums.TABLE,
    ContentTypeEnums.JSON.value: ChunkingStrategyEnums.JSON,
    ContentTypeEnums.SLIDES.value: ChunkingStrategyEnums.PAGE,
}

# Section titles kept per chunk (a chunk spanning many emails / sheets).
MAX_TITLES = 5


class ChunkerFactory:
    """Splits LoadedDocuments into Chunks with one chunking strategy and
    adds what citations need: ``page_start``/``page_end`` (and ``page_unit``),
    section ``titles``, ``start_time``/``end_time`` for transcripts."""

    def __init__(self, embedding_client=None):
        self.embedding_client = embedding_client
        self.logger = logging.getLogger(self.__class__.__name__)

    @staticmethod
    def resolve_strategy(config: ChunkingConfig, document: LoadedDocument) -> ChunkingStrategyEnums:
        strategy = ChunkingStrategyEnums(config.strategy)
        if strategy != ChunkingStrategyEnums.AUTO:
            return strategy
        return AUTO_STRATEGIES.get(document.content_type, ChunkingStrategyEnums.RECURSIVE)

    def chunk(self, document: LoadedDocument, config: ChunkingConfig) -> List[Chunk]:
        strategy = self.resolve_strategy(config, document)
        chunker = CHUNKERS[strategy](config, self.embedding_client)
        text = DocumentText(document)
        chunks = [chunk for chunk in chunker.split(text) if chunk.text.strip()]
        for index, chunk in enumerate(chunks):
            chunk.chunk_index = index
            chunk.metadata = {**self._location(text, chunk), **chunk.metadata}
        return chunks

    @staticmethod
    def _location(text: DocumentText, chunk: Chunk) -> dict:
        sections = text.sections_in(chunk.char_start, chunk.char_end)
        pages = [s.section.page for s in sections if s.section.page is not None]
        location = {}
        if pages:
            location["page_start"], location["page_end"] = min(pages), max(pages)
            if text.document.page_unit:
                location["page_unit"] = text.document.page_unit
        titles = []
        for span in sections:
            if span.section.title and span.section.title not in titles:
                titles.append(span.section.title)
        if titles:
            location["titles"] = titles[:MAX_TITLES]
        starts = [s.section.start_time for s in sections if s.section.start_time is not None]
        ends = [s.section.end_time for s in sections if s.section.end_time is not None]
        if starts:
            location["start_time"] = min(starts)
        if ends:
            location["end_time"] = max(ends)
        return location

    @staticmethod
    def strategies() -> List[dict]:
        return [{"strategy": ChunkingStrategyEnums.AUTO.value,
                 "description": "Picks from the file type: markdown, code, table, json, "
                                "page for slides, recursive for everything else",
                 "needs_embeddings": False}] + [
            {"strategy": strategy.value, "description": chunker.DESCRIPTION,
             "needs_embeddings": chunker.NEEDS_EMBEDDINGS}
            for strategy, chunker in CHUNKERS.items()]


def contextual_text(chunk: Chunk, file_name: str, document_metadata: Optional[dict] = None,
                    context: Optional[str] = None) -> str:
    """The chunk prefixed with a ``<document_metadata>`` block (and its
    LLM-written ``context``, if any), for embedding. Gives each vector the
    context its text lacks (which file, which page, which heading); the
    stored chunk text stays clean."""
    metadata, document_metadata = chunk.metadata, document_metadata or {}
    lines = [f"sourceDocument: {file_name}"]
    if document_metadata.get("title"):
        lines.append(f"title: {document_metadata['title']}")
    if document_metadata.get("author"):
        lines.append(f"author: {document_metadata['author']}")
    if document_metadata.get(RECORD_TYPE):
        lines += [f"{name}: {document_metadata[name]}" for name in ("channel", "status", "date")
                  if document_metadata.get(name)]
    if "page_start" in metadata:
        unit = metadata.get("page_unit") or "page"
        pages = metadata["page_start"] if metadata["page_start"] == metadata["page_end"] else \
            f"{metadata['page_start']}-{metadata['page_end']}"
        lines.append(f"{unit}: {pages}")
    if metadata.get("headings"):
        lines.append(f"section: {' > '.join(metadata['headings'])}")
    elif metadata.get("titles"):
        lines.append(f"section: {'; '.join(metadata['titles'])}")
    if metadata.get("row_start"):
        lines.append(f"rows: {metadata['row_start']}-{metadata['row_end']}")
    body = f"{context}\n\n{chunk.text}" if context else chunk.text
    return "<document_metadata>\n" + "\n".join(lines) + "\n</document_metadata>\n\n" + body
