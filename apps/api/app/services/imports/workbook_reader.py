"""The shared workbook reader (D-069, workbook read): sheet list, header sniff, streamed rows, full read.

One module opens every import workbook. Callers get what they used before: raw grids as pandas
DataFrames (``header=None, dtype=object``, empty cells NaN, integral numbers as ``int``, dates as
``datetime.datetime``), and plain value tuples for streamed rows.

Engine per operation, chosen by timing on job 1712's (60 MB) and job 1703's (11 MB) stored
workbooks against pandas' openpyxl reader and the CPOR historical streaming opener (13 Dec 2026,
D-069 amendment a; ``scripts/ops/import_speed/bench_engines.py`` and ``bench_sniff.py``):

==========================  =================  =======================================
Operation                   ``.xlsx``/``.xlsm``  Job 1712: chosen vs others
==========================  =================  =======================================
Full read (``read_sheets``)  python-calamine    26.7 s vs openpyxl 106.8 s, CPOR opener 78.4 s
Sheet list                  python-calamine     0.13 s vs openpyxl 0.79 s
Header sniff (``max_rows``)  openpyxl           0.22 s vs calamine 11.1 s (parses the whole sheet)
Head + streamed rows        openpyxl            0.59 s vs calamine 22.2 s
==========================  =================  =======================================

The calamine grid converts each cell exactly as pandas' openpyxl reader does (:func:`_openpyxl_cell`):
on both workbooks every cell is equal in value and type to the openpyxl grid (17,039,692 and
3,989,136 cells). The CPOR opener was not identical: it skips the stylesheet, so date cells come
back as serial numbers. ``.xls`` stays on xlrd and ``.csv`` on pandas' CSV reader.

``xlsx_engine`` overrides the choice ("openpyxl" or :data:`CALAMINE`) for parity proofs only.

Nothing here touches the database: callers read files with no transaction open.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Union

import pandas as pd
from pandas.io.excel._calamine import CalamineReader

Source = Union[bytes, str, Path]

XLSX_SUFFIXES = (".xlsx", ".xlsm")
XLS_SUFFIXES = (".xls",)
CALAMINE = "cip_calamine"
OPENPYXL = "openpyxl"
UNSUPPORTED_MESSAGE = "Unsupported file type; use .csv, .xlsx, .xlsm, or .xls"


def _openpyxl_cell(value: Any) -> Any:
    """A calamine cell as pandas' openpyxl reader returns it (``OpenpyxlReader._convert_cell``).

    Empty is ``""`` (pandas then reads it as NaN), an integral number is an ``int``, a date or
    datetime is a ``datetime.datetime`` (openpyxl has no date-only cell), and a time or duration
    stays a ``datetime.time`` / ``datetime.timedelta``. python-calamine reports an Excel error cell
    as empty; openpyxl's reader makes it NaN, which pandas also gives an empty cell.
    """
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        as_int = int(value)
        return as_int if as_int == value else value
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if value is None:
        return ""
    return value


class _OpenpyxlCompatibleCalamineReader(CalamineReader):
    """pandas' calamine reader with openpyxl's cell conversion (see :func:`_openpyxl_cell`)."""

    def get_sheet_data(self, sheet: Any, file_rows_needed: int | None = None) -> list[list[Any]]:
        # Trimmed and padded as OpenpyxlReader.get_sheet_data does: trailing empty cells per row,
        # trailing empty rows, then every row padded to the widest.
        data: list[list[Any]] = []
        last_row_with_data = -1
        for row_number, raw in enumerate(sheet.to_python(skip_empty_area=False, nrows=file_rows_needed)):
            row = [_openpyxl_cell(c) for c in raw]
            while row and row[-1] == "":
                row.pop()
            if row:
                last_row_with_data = row_number
            data.append(row)
        data = data[: last_row_with_data + 1]
        if data:
            width = max(len(r) for r in data)
            for r in data:
                if len(r) < width:
                    r.extend([""] * (width - len(r)))
        return data


class _ExcelFile(pd.ExcelFile):
    _engines = {**pd.ExcelFile._engines, CALAMINE: _OpenpyxlCompatibleCalamineReader}


def _kind(filename: str) -> str | None:
    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(XLSX_SUFFIXES):
        return "xlsx"
    if lower.endswith(XLS_SUFFIXES):
        return "xls"
    return None


def _engine(filename: str, *, whole: bool, xlsx_engine: str | None) -> str:
    kind = _kind(filename)
    if kind == "xlsx":
        return xlsx_engine or (CALAMINE if whole else OPENPYXL)
    if kind == "xls":
        return "xlrd"
    raise ValueError(UNSUPPORTED_MESSAGE)


def _buffer(source: Source) -> Any:
    if isinstance(source, (bytes, bytearray)):
        return io.BytesIO(source)
    return str(source)


def sheet_names(source: Source, filename: str, *, xlsx_engine: str | None = None) -> list[str]:
    """Worksheet names in file order; a CSV is one sheet, ``Sheet1``."""
    if _kind(filename) == "csv":
        return ["Sheet1"]
    with _ExcelFile(_buffer(source), engine=_engine(filename, whole=True, xlsx_engine=xlsx_engine)) as book:
        return list(book.sheet_names)


def read_sheets(
    source: Source,
    filename: str,
    *,
    max_rows: int | None = None,
    sheet_name: str | None = None,
    xlsx_engine: str | None = None,
) -> list[tuple[str, pd.DataFrame]]:
    """Every sheet (or ``sheet_name`` only) as a raw grid: no header, ``dtype=object``.

    ``max_rows`` reads only the top of each sheet (the header sniff); ``None`` reads it whole.
    """
    if _kind(filename) == "csv":
        if sheet_name and sheet_name != "Sheet1":
            raise ValueError(f"Worksheet {sheet_name!r} does not exist.")
        return [("Sheet1", pd.read_csv(_buffer(source), header=None, dtype=object, nrows=max_rows))]
    engine = _engine(filename, whole=max_rows is None, xlsx_engine=xlsx_engine)
    with _ExcelFile(_buffer(source), engine=engine) as book:
        if sheet_name and sheet_name not in book.sheet_names:
            raise ValueError(f"Worksheet {sheet_name!r} does not exist.")
        return [
            (name, pd.read_excel(book, sheet_name=name, header=None, dtype=object, nrows=max_rows))
            for name in ([sheet_name] if sheet_name else book.sheet_names)
        ]


def sniff_sheets(
    source: Source, filename: str, rows: int, *, sheet_name: str | None = None
) -> list[tuple[str, pd.DataFrame]]:
    """The header sniff: the top ``rows`` rows of each sheet, as :func:`read_sheets` reads them."""
    return read_sheets(source, filename, max_rows=rows, sheet_name=sheet_name)


def open_head_and_rows(
    source: Source,
    filename: str,
    head_rows: int,
    *,
    sheet_name: str | None = None,
) -> tuple[list[tuple[str, pd.DataFrame]], Callable[[str], Iterator[Sequence[Any]]], Callable[[], None]]:
    """Open a file once: the top ``head_rows`` of every sheet as :func:`read_sheets` reads them,
    and the rows below that of one sheet, one by one, from the same open file.

    Returns ``(heads, rest, close)``. ``rest(sheet)`` yields each further row of the sheet as a
    tuple (position ``i`` = column ``i``), from row ``head_rows + 1`` on, until the sheet ends.
    """
    if _kind(filename) == "csv":
        if sheet_name and sheet_name != "Sheet1":
            raise ValueError("Choose Sheet1 for a CSV file.")
        reader = pd.read_csv(_buffer(source), header=None, dtype=object, iterator=True)
        try:
            head = reader.get_chunk(head_rows)
        except StopIteration:
            head = pd.DataFrame()

        def rest_csv(_sheet: str) -> Iterator[Sequence[Any]]:
            while True:
                try:
                    chunk = reader.get_chunk(5_000)
                except StopIteration:
                    return
                yield from chunk.itertuples(index=False, name=None)

        return [("Sheet1", head)], rest_csv, reader.close
    engine = _engine(filename, whole=False, xlsx_engine=None)
    book = _ExcelFile(_buffer(source), engine=engine)
    heads = [
        (n, pd.read_excel(book, sheet_name=n, header=None, dtype=object, nrows=head_rows))
        for n in book.sheet_names
        if sheet_name is None or n == sheet_name
    ]
    if engine == OPENPYXL:
        wb = book.book  # read only, cached values: the options pandas opens a workbook with

        def rest_xlsx(sheet: str) -> Iterator[Sequence[Any]]:
            ws = wb[sheet]
            ws.reset_dimensions()  # no padding rows past the sheet's real end
            yield from ws.iter_rows(min_row=head_rows + 1, values_only=True)

        return heads, rest_xlsx, book.close
    xbook = book.book

    def rest_xls(sheet: str) -> Iterator[Sequence[Any]]:
        sh = xbook.sheet_by_name(sheet)
        for r in range(head_rows, sh.nrows):
            yield tuple(_xls_value(c, xbook.datemode) for c in sh.row(r))

    return heads, rest_xls, book.close


def _xls_value(cell: Any, datemode: int) -> Any:
    """An .xls cell as pandas reads it: dates as datetimes, errors as no value."""
    import xlrd

    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate.xldate_as_datetime(cell.value, datemode)
        except Exception:  # noqa: BLE001 - an odd date is still shown as its number
            return cell.value
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return None
    return cell.value
