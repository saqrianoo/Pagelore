import json
from typing import Any, List, Tuple

from ...loaders.LoaderEnums import SectionKindEnums
from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText, SectionSpan
from ..ChunkingEnums import ChunkingStrategyEnums
from ..splitting import compile_separators, split_and_merge
from .TableChunker import table_lines

Path = Tuple[Any, ...]


def path_to_str(path: Path) -> str:
    """("config", "db", 0) -> "config.db[0]" ("$" for the whole document)."""
    text = ""
    for key in path:
        text += f"[{key}]" if isinstance(key, int) else (f".{key}" if text else str(key))
    return text or "$"


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _rebuild(items: List[Tuple[Path, Any]]):
    """Nested JSON from ``(path, value)`` items; levels keyed only by list
    indexes become lists again (in order)."""
    if len(items) == 1 and not items[0][0]:
        return items[0][1]
    root: dict = {}
    for path, value in items:
        node = root
        for key in path[:-1]:
            child = node.get(key)
            if not isinstance(child, dict):
                child = node[key] = {}
            node = child
        node[path[-1]] = value

    def convert(node):
        if isinstance(node, dict):
            converted = {k: convert(v) for k, v in node.items()}
            if converted and all(isinstance(k, int) for k in converted):
                return [converted[k] for k in sorted(converted)]
            return converted
        return node

    return convert(root)


class JSONChunker(ChunkerInterface):
    """JSON split into smaller pieces that are each valid JSON: objects and
    arrays are walked until each value fits ``chunk_size``, and neighbouring
    values are packed together with their parent keys. Each chunk lists the
    ``json_paths`` it holds (e.g. "config.db", "[12].name"). Table sections
    are chunked as arrays of row objects; other sections recursively."""

    STRATEGY = ChunkingStrategyEnums.JSON
    DESCRIPTION = "JSON split into smaller valid JSON objects, keeping each value's path"

    def split(self, document: DocumentText) -> List[Chunk]:
        chunks = []
        for span in document.spans:
            value = self._section_value(document.text, span)
            if value is None:
                chunks.extend(self.chunks_from_spans(
                    document.text, self.split_range(document.text, span.start, span.end)))
                continue
            for items in self._groups(self._items(value, ())):
                chunks.append(Chunk(text=_dumps(_rebuild(items)), char_start=span.start,
                                    char_end=span.end,
                                    metadata={"json_paths": [path_to_str(p) for p, _ in items]}))
        return chunks

    @staticmethod
    def _section_value(text: str, span: SectionSpan):
        kind = span.section.kind
        if kind == SectionKindEnums.JSON.value:
            try:
                return json.loads(text[span.start:span.end])
            except ValueError:
                return None
        if kind == SectionKindEnums.TABLE.value:
            lines = table_lines(text, span.start, span.end)
            if len(lines) < 2:
                return None
            header = lines[0][2]
            return [{(header[i] if i < len(header) and header[i] else f"column {i + 1}"): cell
                     for i, cell in enumerate(cells) if cell != ""} for _, _, cells in lines[1:]]
        return None

    def _items(self, value, path: Path) -> List[Tuple[Path, Any]]:
        """``(path, value)`` pieces that each fit chunk_size where possible."""
        size = self.config.chunk_size
        if self.length(_dumps(value)) <= size:
            return [(path, value)]
        if isinstance(value, dict) and value:
            return [item for key, child in value.items() for item in self._items(child, path + (key,))]
        if isinstance(value, list) and value:
            return [item for index, child in enumerate(value)
                    for item in self._items(child, path + (index,))]
        if isinstance(value, str):
            # A long string: split like text, each piece keeps the same path.
            patterns = compile_separators([r"\n\s*\n", r"\n", r"(?<=[.!?])\s+", r"\s+", ""], True)
            spans = split_and_merge(value, 0, len(value), patterns, self.length,
                                    max(size - self.length(path_to_str(path)) - 8, 1), 0)
            return [(path, value[a:b]) for a, b in spans]
        return [(path, value)]

    def _groups(self, items: List[Tuple[Path, Any]]) -> List[List[Tuple[Path, Any]]]:
        """Neighbouring items packed up to chunk_size (measured on the rebuilt JSON)."""
        groups, group, used = [], [], 0
        for path, value in items:
            # Key path + value + punctuation, an upper bound of what it adds.
            size = self.length(_dumps(value)) + sum(self.length(_dumps(str(k))) + 2 for k in path)
            duplicate = any(p == path for p, _ in group)  # pieces of one long string
            if group and (used + size > self.config.chunk_size or duplicate):
                groups.append(group)
                group, used = [], 0
            group.append((path, value))
            used += size
        if group:
            groups.append(group)
        return groups
