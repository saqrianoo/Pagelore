import sqlite3
from urllib.parse import quote

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, table_section

_MAGIC = b"SQLite format 3\x00"


class SQLiteLoader(LoaderInterface):
    """SQLite databases, opened read-only: one table section per table."""

    LOADER = LoaderEnums.SQLITE
    EXTENSIONS = ("sqlite", "sqlite3", "db", "db3", "s3db", "sl3")
    CONTENT_TYPE = ContentTypeEnums.TABLE
    PAGE_UNIT = PageUnitEnums.TABLE
    DESCRIPTION = "SQLite databases, one table per database table"

    MAX_ROWS_PER_TABLE = 1_000_000

    def load(self, file_path: str, file_name: str):
        with open(file_path, "rb") as f:
            if f.read(16) != _MAGIC:
                raise LoaderError("The file is not a SQLite database.")

        uri = f"file:{quote(file_path)}?mode=ro&immutable=1"
        try:
            connection = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as error:
            raise LoaderError(f"The database could not be opened: {error}")
        try:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            sections = []
            for number, table in enumerate(tables, start=1):
                quoted = '"' + table.replace('"', '""') + '"'
                cursor = connection.execute(f"SELECT * FROM {quoted} LIMIT ?",
                                            (self.MAX_ROWS_PER_TABLE,))
                rows = [[d[0] for d in cursor.description]] + [list(r) for r in cursor]
                section = table_section(rows, page=number, title=table, table=table)
                if section is not None:
                    sections.append(section)
        except sqlite3.Error as error:
            raise LoaderError(f"The database could not be read: {error}")
        finally:
            connection.close()
        return self._document(sections, tables=tables)
