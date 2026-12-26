import json

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums, SectionKindEnums
from ..LoaderInterface import (LoadedDocument, LoaderError, LoaderInterface, Section,
                               clean_text, read_text_file, table_section)
from ..exports.ticket_export import is_ticket, ticket_record
from ..records import is_record, record_metadata, record_sections


class JSONLoader(LoaderInterface):
    """JSON and JSON Lines.

    A list of objects (records: an API export, a JSONL file) becomes a table
    with one column per key, so the ``table`` strategy can keep rows whole.
    An email, chat or ticket record (``records``) becomes its text, and so
    does an issue as the Jira, Linear or GitHub API returns it.
    Any other JSON is kept as pretty-printed JSON for the ``json`` strategy,
    which splits it into valid JSON pieces.
    """

    LOADER = LoaderEnums.JSON
    EXTENSIONS = ("json", "jsonl", "ndjson", "geojson", "har")
    CONTENT_TYPE = ContentTypeEnums.JSON
    DESCRIPTION = "JSON and JSON Lines (records become a table)"

    def load(self, file_path: str, file_name: str):
        text = read_text_file(file_path)
        if not text.strip():
            raise LoaderError("The file is empty.")

        if file_name.lower().endswith((".jsonl", ".ndjson")):
            try:
                data = [json.loads(line) for line in text.splitlines() if line.strip()]
            except json.JSONDecodeError as error:
                raise LoaderError(f"Line {error.lineno} is not valid JSON: {error.msg}")
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as error:
                raise LoaderError(f"The file is not valid JSON (line {error.lineno}: {error.msg}).")

        if is_ticket(data):
            data = ticket_record(data)
        if is_record(data):
            return self._record(data)
        records = self._records(data)
        if records is not None:
            columns = list(dict.fromkeys(key for record in records for key in record))
            rows = [columns] + [[record.get(c) for c in columns] for record in records]
            section = table_section(rows, records=True)
            if section is not None:
                self.CONTENT_TYPE = ContentTypeEnums.TABLE
                return self._document([section], json_records=len(records))

        pretty = clean_text(json.dumps(data, indent=2, ensure_ascii=False))
        return self._document([Section(text=pretty, kind=SectionKindEnums.JSON.value)])

    @staticmethod
    def _record(data: dict) -> LoadedDocument:
        sections = record_sections(data)
        if not sections:
            raise LoaderError("The record has no text.")
        return LoadedDocument(
            sections=sections, loader=LoaderEnums.RECORD.value,
            content_type=ContentTypeEnums.TEXT.value, page_unit=PageUnitEnums.MESSAGE.value,
            metadata={k: v for k, v in record_metadata(data).items() if v})

    @staticmethod
    def _records(data):
        """The records of a list of flat-ish objects, or None."""
        if isinstance(data, dict):
            # {"data": [...]} / {"items": [...]}: one list of objects.
            lists = [v for v in data.values() if isinstance(v, list)]
            if len(data) <= 3 and len(lists) == 1:
                data = lists[0]
        if (isinstance(data, list) and data and all(isinstance(r, dict) for r in data)
                and len({k for r in data for k in r}) <= 200):
            return data
        return None


class NotebookLoader(LoaderInterface):
    """Jupyter notebooks: one section per cell (Markdown as is, code fenced,
    plus its text outputs)."""

    LOADER = LoaderEnums.NOTEBOOK
    EXTENSIONS = ("ipynb",)
    CONTENT_TYPE = ContentTypeEnums.MARKDOWN
    PAGE_UNIT = PageUnitEnums.CELL
    DESCRIPTION = "Jupyter notebooks, one section per cell"

    MAX_OUTPUT_CHARS = 2000

    def load(self, file_path: str, file_name: str):
        try:
            notebook = json.loads(read_text_file(file_path))
            cells = notebook["cells"]
        except (json.JSONDecodeError, KeyError, TypeError):
            raise LoaderError("The file is not a Jupyter notebook.")

        language = (notebook.get("metadata", {}).get("language_info", {}).get("name")
                    or notebook.get("metadata", {}).get("kernelspec", {}).get("language")
                    or "python")
        sections = []
        for number, cell in enumerate(cells, start=1):
            source = _joined(cell.get("source"))
            if not source.strip():
                continue
            if cell.get("cell_type") == "code":
                text = f"```{language}\n{source}\n```"
                outputs = "\n".join(self._output_text(o) for o in cell.get("outputs", []))
                if outputs.strip():
                    text += "\n\nOutput:\n" + outputs.strip()[:self.MAX_OUTPUT_CHARS]
            else:
                text = source
            sections.append(Section(text=clean_text(text), page=number,
                                    metadata={"cell_type": cell.get("cell_type")}))
        return self._document(sections, language=language)

    @staticmethod
    def _output_text(output) -> str:
        if "text" in output:
            return _joined(output["text"])
        data = output.get("data", {})
        return _joined(data.get("text/markdown") or data.get("text/plain") or "")


def _joined(value) -> str:
    return "".join(value) if isinstance(value, list) else (value or "")
