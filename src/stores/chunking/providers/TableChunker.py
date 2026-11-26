import csv
import io
from typing import List, Tuple

from ...loaders.LoaderEnums import SectionKindEnums
from ...loaders.LoaderInterface import markdown_table
from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText, SectionSpan
from ..ChunkingEnums import ChunkingStrategyEnums, TableFormatEnums


def table_lines(text: str, start: int, end: int) -> List[Tuple[int, int, List[str]]]:
    """``(start, end, cells)`` for each line of a table section (CSV, one row per line)."""
    lines, position = [], start
    for line in text[start:end].split("\n"):
        if line.strip():
            lines.append((position, position + len(line), next(csv.reader([line]), [])))
        position += len(line) + 1
    return lines


class TableChunker(ChunkerInterface):
    """Table rows (spreadsheets, CSV, SQLite, Parquet, JSON records) grouped
    into chunks with the header repeated in each, so every chunk stands on
    its own. ``rows_per_chunk`` fixes the number of rows; otherwise rows are
    added until ``chunk_size``. ``table_format`` renders the rows as csv,
    a markdown table or "column: value" lines. Rows never overlap. Non-table
    sections are split recursively."""

    STRATEGY = ChunkingStrategyEnums.TABLE
    DESCRIPTION = ("Table rows grouped with the header repeated (rows_per_chunk, "
                   "table_format csv / markdown / key_value)")

    def split(self, document: DocumentText) -> List[Chunk]:
        chunks = []
        for span in document.spans:
            if span.section.kind == SectionKindEnums.TABLE.value:
                chunks.extend(self._table_chunks(document.text, span))
            else:
                chunks.extend(self.chunks_from_spans(
                    document.text, self.split_range(document.text, span.start, span.end)))
        return chunks

    def _table_chunks(self, text: str, span: SectionSpan) -> List[Chunk]:
        lines = table_lines(text, span.start, span.end)
        if not lines:
            return []
        header, rows = lines[0], lines[1:]
        title = span.section.title
        prefix = f"Table: {title}\n" if title else ""
        if not rows:
            return [Chunk(text=prefix + self._render(header[2], []), char_start=header[0],
                          char_end=header[1])]

        # Each row's rendered length is measured once; a chunk is full when
        # header + rows would pass chunk_size (or rows_per_chunk is reached).
        budget = self.config.chunk_size - self.length(prefix + self._render(header[2], []))
        groups, group, used = [], [], 0
        for number, row in enumerate(rows, start=1):
            size = self.length(self._render_row(header[2], row[2])) + 1
            if group and ((self.config.rows_per_chunk and len(group) >= self.config.rows_per_chunk)
                          or (not self.config.rows_per_chunk and used + size > budget)):
                groups.append(group)
                group, used = [], 0
            group.append((number, row))
            used += size
        groups.append(group)

        extra = {k: span.section.metadata[k] for k in ("sheet", "table")
                 if k in span.section.metadata}
        chunks = []
        for group in groups:
            body = self._render(header[2], [row[2] for _, row in group])
            chunks.append(Chunk(text=prefix + body, char_start=group[0][1][0],
                                char_end=group[-1][1][1],
                                metadata={"row_start": group[0][0], "row_end": group[-1][0],
                                          **extra}))
        return chunks

    def _render(self, header: List[str], rows: List[List[str]]) -> str:
        table_format = TableFormatEnums(self.config.table_format)
        if table_format == TableFormatEnums.MARKDOWN:
            return markdown_table([header] + rows)
        if table_format == TableFormatEnums.KEY_VALUE:
            records = [self._render_row(header, row) for row in rows]
            return "\n\n".join(r for r in records if r) or ", ".join(header)
        return "\n".join(_csv_line(cells) for cells in [header] + rows)

    def _render_row(self, header: List[str], row: List[str]) -> str:
        table_format = TableFormatEnums(self.config.table_format)
        if table_format == TableFormatEnums.KEY_VALUE:
            names = header + [""] * max(len(row) - len(header), 0)
            return "\n".join(f"{names[i] or f'column {i + 1}'}: {value}"
                             for i, value in enumerate(row) if value != "")
        if table_format == TableFormatEnums.MARKDOWN:
            return "| " + " | ".join(row) + " |"
        return _csv_line(row)


def _csv_line(cells: List[str]) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(cells)
    return buffer.getvalue()
