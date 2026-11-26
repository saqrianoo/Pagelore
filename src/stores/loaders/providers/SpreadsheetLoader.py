from ..LoaderEnums import ContentTypeEnums, LoaderEnums, PageUnitEnums
from ..LoaderInterface import LoaderError, LoaderInterface, table_section


class XlsxLoader(LoaderInterface):
    """Excel workbooks: one table section per sheet, with the computed cell
    values (what Excel last showed, not the formulas). The first non-empty
    row of a sheet is its header."""

    LOADER = LoaderEnums.XLSX
    EXTENSIONS = ("xlsx", "xlsm", "xltx", "xltm")
    CONTENT_TYPE = ContentTypeEnums.TABLE
    PAGE_UNIT = PageUnitEnums.SHEET
    REQUIRES = ("openpyxl",)
    DESCRIPTION = "Excel workbooks, one table per sheet"

    def load(self, file_path: str, file_name: str):
        import openpyxl
        from openpyxl.utils.exceptions import InvalidFileException
        import zipfile

        try:
            workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError) as error:
            raise LoaderError(f"The workbook could not be read: {error}")

        try:
            sections, sheets = [], []
            for number, sheet in enumerate(workbook.worksheets, start=1):
                sheets.append(sheet.title)
                rows = [list(row) for row in sheet.iter_rows(values_only=True)]
                section = table_section(rows, page=number, title=sheet.title, sheet=sheet.title)
                if section is not None:
                    sections.append(section)
            props = workbook.properties
            title, author = props.title, props.creator
        finally:
            workbook.close()
        return self._document(sections, sheets=sheets, title=title, author=author)


class XlsLoader(LoaderInterface):
    """Excel 97-2003 workbooks (.xls) with xlrd."""

    LOADER = LoaderEnums.XLS
    EXTENSIONS = ("xls", "xlt")
    CONTENT_TYPE = ContentTypeEnums.TABLE
    PAGE_UNIT = PageUnitEnums.SHEET
    REQUIRES = ("xlrd",)
    DESCRIPTION = "Excel 97-2003 workbooks, one table per sheet"

    def load(self, file_path: str, file_name: str):
        import xlrd

        try:
            workbook = xlrd.open_workbook(file_path, on_demand=True)
        except xlrd.XLRDError as error:
            raise LoaderError(f"The workbook could not be read: {error}")

        try:
            sections, sheets = [], []
            for number in range(workbook.nsheets):
                sheet = workbook.sheet_by_index(number)
                sheets.append(sheet.name)
                rows = [[self._value(cell, workbook.datemode) for cell in sheet.row(r)]
                        for r in range(sheet.nrows)]
                section = table_section(rows, page=number + 1, title=sheet.name, sheet=sheet.name)
                if section is not None:
                    sections.append(section)
                workbook.unload_sheet(number)
        finally:
            workbook.release_resources()
        return self._document(sections, sheets=sheets)

    @staticmethod
    def _value(cell, datemode):
        import xlrd

        if cell.ctype == xlrd.XL_CELL_DATE:
            try:
                return xlrd.xldate.xldate_as_datetime(cell.value, datemode)
            except Exception:
                return cell.value
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return bool(cell.value)
        if cell.ctype in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        return cell.value
