import re
from typing import List, Tuple

from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText
from ..ChunkingEnums import ChunkingStrategyEnums
from ..splitting import trim_span

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def markdown_blocks(text: str) -> List[Tuple[int, int, List[str]]]:
    """``(start, end, heading_path)`` for each heading section of ``text``,
    ignoring '#' lines inside fenced code blocks."""
    blocks, stack, fence = [], [], None
    block_start, block_path, position = 0, [], 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        fence_match = _FENCE.match(stripped)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
        elif fence is None:
            heading = _HEADING.match(stripped)
            if heading:
                if position > block_start:
                    blocks.append((block_start, position, block_path))
                level = len(heading.group(1))
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, heading.group(2).strip()))
                block_start, block_path = position, [title for _, title in stack]
        position += len(line)
    if len(text) > block_start:
        blocks.append((block_start, len(text), block_path))
    return blocks


class MarkdownChunker(ChunkerInterface):
    """Splits at markdown headings (outside code fences). Short sections
    under the same parent are merged up to ``chunk_size``; long ones are
    split recursively. Each chunk's ``headings`` metadata is its heading
    path, e.g. ["Guide", "Install"]."""

    STRATEGY = ChunkingStrategyEnums.MARKDOWN
    DESCRIPTION = "Markdown heading sections, with the heading path kept in the metadata"

    def split(self, document: DocumentText) -> List[Chunk]:
        text = document.text
        blocks = self._merge_heading_only(text, markdown_blocks(text))

        # Units: (start, end, path, splittable-alone). Long blocks are split now.
        units = []
        for start, end, path in blocks:
            if self.length(text[start:end]) <= self.config.chunk_size:
                units.append((start, end, path, False))
            else:
                units.extend((a, b, path, True) for a, b in self.split_range(text, start, end))

        chunks, group = [], []
        size = self.config.chunk_size

        def flush():
            if group:
                span = trim_span(text, group[0][0], group[-1][1])
                if span:
                    chunks.append(Chunk(text=text[span[0]:span[1]], char_start=span[0],
                                        char_end=span[1], metadata=self._headings(group[0][2])))
                group.clear()

        for unit in units:
            start, end, path, standalone = unit
            if standalone:
                flush()
                group.append(unit)
                flush()
                continue
            parent = group[0][2][:-1] if group else []
            if group and (self.length(text[group[0][0]:end]) > size
                          or path[:len(parent)] != parent):
                flush()
            group.append(unit)
        flush()
        return chunks

    @staticmethod
    def _headings(path):
        return {"headings": path} if path else {}

    @staticmethod
    def _merge_heading_only(text, blocks):
        """A heading with no text of its own joins the block after it."""
        merged, carried = [], None
        for number, (start, end, path) in enumerate(blocks):
            if carried is not None:
                start, carried = carried, None
            line_end = text.find("\n", start, end)
            heading_only = (line_end == -1 or not text[line_end:end].strip()) and \
                bool(_HEADING.match(text[start:line_end if line_end != -1 else end].strip()))
            if heading_only and number < len(blocks) - 1:
                carried = start
                continue
            merged.append((start, end, path))
        return merged
