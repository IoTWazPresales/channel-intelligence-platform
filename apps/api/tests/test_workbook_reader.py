"""The shared workbook reader (D-069): calamine grids equal openpyxl grids cell for cell, type for type."""

from __future__ import annotations

import io
import math
from datetime import date, datetime, time, timedelta

import openpyxl
import pandas as pd
import pytest
from app.services.imports import workbook_reader as R


def _edge_workbook() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    rows = [
        [None, None, None],
        [None, "Barcode", "Qty", "Date", "When", "Time", "Dur", "Flag", "Txt", "Err", "Err2", "Pct", "Lead"],
        [None, 6001234567890, 3, date(2025, 1, 6), datetime(2025, 1, 6, 13, 45, 12, 500000), time(9, 30),
         timedelta(hours=26, minutes=5), True, "NA", "#N/A", "#DIV/0!", 0.125, "00123"],
        [None, 4711636577038, 2.0, datetime(2023, 1, 9), datetime(1900, 3, 1), time(0, 0, 1), timedelta(0),
         False, "", None, "  spaced  ", -1e-9, "é ü"],
        [None, 1.5, -7, None, None, None, None, None, "null", 1e20, 123456789012345678, 3.14159265358979, "x"],
    ]
    for r in rows:
        ws.append(r)
    ws["J3"].data_type = "e"
    ws["K3"].data_type = "e"
    ws["E3"].number_format = "yyyy-mm-dd hh:mm:ss.000"
    wb.create_sheet("Empty")
    tail = wb.create_sheet("Tail")
    tail.append(["a", 1])
    tail["A10"] = "far"
    bio = io.BytesIO()
    wb.save(bio)
    return bio.getvalue()


def _same(x: object, y: object) -> bool:
    if type(x) is not type(y):
        return False
    if isinstance(x, float) and math.isnan(x):
        return math.isnan(y)  # type: ignore[arg-type]
    return x == y


@pytest.mark.parametrize("max_rows", [None, 2, 4])
def test_calamine_grid_is_the_openpyxl_grid(max_rows: int | None) -> None:
    data = _edge_workbook()
    a = R.read_sheets(data, "f.xlsx", max_rows=max_rows, xlsx_engine=R.OPENPYXL)
    b = R.read_sheets(data, "f.xlsx", max_rows=max_rows, xlsx_engine=R.CALAMINE)
    assert [n for n, _ in a] == [n for n, _ in b] == ["Data", "Empty", "Tail"]
    for (_, da), (_, dbf) in zip(a, b):
        assert da.shape == dbf.shape
        diffs = [
            (i, j, da.iat[i, j], dbf.iat[i, j])
            for i in range(da.shape[0])
            for j in range(da.shape[1])
            if not _same(da.iat[i, j], dbf.iat[i, j])
        ]
        assert diffs == []


def test_the_engine_follows_the_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = R._ExcelFile

    class _Spy(real):  # type: ignore[misc, valid-type]
        def __init__(self, path_or_buffer, engine=None, **kw):  # noqa: ANN001
            seen.append(engine)
            super().__init__(path_or_buffer, engine=engine, **kw)

    monkeypatch.setattr(R, "_ExcelFile", _Spy)
    data = _edge_workbook()
    R.read_sheets(data, "f.xlsx")
    R.read_sheets(data, "f.xlsm", max_rows=10)
    R.sniff_sheets(data, "f.xlsx", 10, sheet_name="Data")
    R.sheet_names(data, "f.xlsx")
    _heads, rest, close = R.open_head_and_rows(data, "f.xlsx", 2)
    assert [r[1] for r in rest("Data")] == [6001234567890, 4711636577038, 1.5]
    close()
    assert seen == [R.CALAMINE, R.OPENPYXL, R.OPENPYXL, R.CALAMINE, R.OPENPYXL]


def test_dates_stay_datetimes_and_numbers_stay_ints() -> None:
    (_, grid), *_ = R.read_sheets(_edge_workbook(), "f.xlsx", sheet_name="Data")
    assert grid.iat[2, 3] == datetime(2025, 1, 6) and type(grid.iat[2, 3]) is datetime
    assert grid.iat[2, 4] == datetime(2025, 1, 6, 13, 45, 12, 500000)
    assert type(grid.iat[2, 1]) is int and grid.iat[2, 1] == 6001234567890
    assert type(grid.iat[3, 2]) is int and grid.iat[3, 2] == 2
    assert grid.iat[2, 6] == timedelta(hours=26, minutes=5)
    assert isinstance(grid.iat[2, 9], float) and math.isnan(grid.iat[2, 9])  # error cell
    assert isinstance(grid.iat[2, 8], float) and math.isnan(grid.iat[2, 8])  # "NA" reads as NaN, as before


def test_csv_missing_sheet_and_unsupported() -> None:
    raw = b"SKU,Units\nA1,1\nA2,2\n"
    (name, grid), = R.read_sheets(raw, "a.csv")
    assert name == "Sheet1" and grid.shape == (3, 2)
    assert R.sheet_names(raw, "a.csv") == ["Sheet1"]
    with pytest.raises(ValueError, match="does not exist"):
        R.read_sheets(raw, "a.csv", sheet_name="Data")
    with pytest.raises(ValueError, match="does not exist"):
        R.read_sheets(_edge_workbook(), "f.xlsx", sheet_name="Nope")
    with pytest.raises(ValueError, match="Unsupported file type"):
        R.read_sheets(raw, "a.txt")


def test_a_path_reads_like_bytes(tmp_path) -> None:  # noqa: ANN001
    data = _edge_workbook()
    path = tmp_path / "f.xlsx"
    path.write_bytes(data)
    assert R.sheet_names(path, "f.xlsx") == ["Data", "Empty", "Tail"]
    a = dict(R.read_sheets(str(path), "f.xlsx"))
    b = dict(R.read_sheets(data, "f.xlsx"))
    pd.testing.assert_frame_equal(a["Data"], b["Data"])
