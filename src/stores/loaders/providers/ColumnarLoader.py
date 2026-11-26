from ..LoaderEnums import ContentTypeEnums, LoaderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, table_section


class ColumnarLoader(LoaderInterface):
    """Parquet, Feather / Arrow IPC and ORC files as one table, with pyarrow
    (uv sync --extra parquet)."""

    LOADER = LoaderEnums.COLUMNAR
    EXTENSIONS = ("parquet", "pq", "feather", "arrow", "ipc", "orc")
    CONTENT_TYPE = ContentTypeEnums.TABLE
    REQUIRES = ("pyarrow",)
    EXTRA = "parquet"
    DESCRIPTION = "Parquet, Feather/Arrow and ORC (needs the parquet extra)"

    def load(self, file_path: str, file_name: str):
        import pyarrow as pa

        extension = file_name.lower().rsplit(".", 1)[-1]
        try:
            if extension in ("parquet", "pq"):
                import pyarrow.parquet as pq
                table = pq.read_table(file_path)
            elif extension == "orc":
                import pyarrow.orc as orc
                table = orc.read_table(file_path)
            else:
                import pyarrow.feather as feather
                try:
                    table = feather.read_table(file_path)
                except pa.ArrowInvalid:
                    with pa.memory_map(file_path) as source:
                        table = pa.ipc.open_stream(source).read_all()
        except (pa.ArrowException, OSError) as error:
            raise LoaderError(f"The file could not be read: {error}")

        rows = [table.column_names] + [list(r.values()) for r in table.to_pylist()]
        section = table_section(rows)
        if section is None:
            raise LoaderError("The table is empty.")
        return self._document([section], schema=str(table.schema)[:2000], row_count=table.num_rows)
