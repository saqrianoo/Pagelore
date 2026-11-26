import csv
import io
import sys

from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, read_text_file, table_section


class DelimitedLoader(LoaderInterface):
    """CSV / TSV / PSV files as one table. The delimiter is detected; the
    first row is the header."""

    LOADER = LoaderEnums.CSV
    EXTENSIONS = ("csv", "tsv", "tab", "psv")
    CONTENT_TYPE = ContentTypeEnums.TABLE
    DESCRIPTION = "Comma, tab or pipe separated values"

    def load(self, file_path: str, file_name: str):
        text = read_text_file(file_path)
        if not text.strip():
            raise LoaderError("The file is empty.")

        delimiter = self._delimiter(text, file_name)
        csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
        except csv.Error as error:
            raise LoaderError(f"The file is not valid CSV: {error}")

        section = table_section(rows)
        if section is None:
            raise LoaderError("The file has no rows.")
        return self._document([section], delimiter=delimiter)

    @staticmethod
    def _delimiter(text: str, file_name: str) -> str:
        lower = file_name.lower()
        if lower.endswith((".tsv", ".tab")):
            return "\t"
        if lower.endswith(".psv"):
            return "|"
        try:
            return csv.Sniffer().sniff(text[:65536], delimiters=",;\t|").delimiter
        except csv.Error:
            return ","
