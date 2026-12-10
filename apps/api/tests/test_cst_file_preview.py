"""Column-mapping preview: one early-stopping read, in a child process (7 Dec 2026, job 1702).

- the preview's columns are the upload's (top 200 rows, same layout signature);
- examples are read on, once, row by row, until every column has three or the 50,000-row cap;
  the rows read are recorded and a column with no value in them is listed as empty;
- child reads come back one per file, by position: two files may share a name;
- a file whose read fails gets its own error; the other files keep their results.
"""

from __future__ import annotations

import asyncio
import io

import pandas as pd
import pytest
from app.services.imports import cst_file_preview, cst_layouts
from app.services.imports.cst_layouts import (
    PREVIEW_ROW_CAP,
    PREVIEW_SAMPLE_COUNT,
    SNIFF_MAX_ROWS,
    layout_signature,
    sniff_columns,
    sniff_preview,
)

EXPECTED = {"units_sold": {"aliases": ["units"]}, "raw_product_token": {"aliases": ["sku"]}}


def _xlsx(sheets: dict[str, list[list]]) -> bytes:
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as xw:
        for name, rows in sheets.items():
            pd.DataFrame(rows).to_excel(xw, sheet_name=name, header=False, index=False)
    return bio.getvalue()


def _csv(rows: list[list]) -> bytes:
    return "".join(",".join("" if v is None else str(v) for v in r) + "\n" for r in rows).encode()


def _late_rows(n: int, late_from: int) -> list[list]:
    """SKU, Units, and a column blank until row ``late_from`` of the body."""
    return [[f"A{i}", i, None if i < late_from else f"L{i}"] for i in range(n)]


HEADER = ["SKU", "Units", "Late col"]


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_examples_are_read_on_until_every_column_has_three(kind: str) -> None:
    body = _late_rows(5_000, late_from=700)
    raw = _csv([HEADER, *body]) if kind == "csv" else _xlsx({"Data": [HEADER, *body]})
    info = sniff_preview(f"f.{kind}", raw, EXPECTED)
    assert info is not None
    assert info["samples"]["Late col"] == ["L700", "L701", "L702"]
    assert info["samples"]["SKU"] == ["A0", "A1", "A2"]
    assert info["empty_sample_columns"] == []
    # Stopped at the third late value (header row + 703 body rows), not at the end of the file.
    assert info["rows_scanned"] == 704
    assert info["whole_file"] is False


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_a_column_with_no_value_is_listed_and_the_read_stops_at_the_cap(kind: str) -> None:
    body = _late_rows(3_000, late_from=10**9)
    raw = _csv([HEADER, *body]) if kind == "csv" else _xlsx({"Data": [HEADER, *body]})
    info = sniff_preview(f"f.{kind}", raw, EXPECTED, row_cap=1_000)
    assert info is not None
    assert info["empty_sample_columns"] == ["Late col"]
    assert info["rows_scanned"] == 1_000 and info["whole_file"] is False


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_a_short_file_is_read_to_its_end(kind: str) -> None:
    body = _late_rows(450, late_from=10**9)
    raw = _csv([HEADER, *body]) if kind == "csv" else _xlsx({"Data": [HEADER, *body]})
    info = sniff_preview(f"f.{kind}", raw, EXPECTED)
    assert info is not None
    assert info["empty_sample_columns"] == ["Late col"]
    assert info["rows_scanned"] == 451 and info["whole_file"] is True


def test_the_file_is_opened_once_and_never_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.imports.parsers import customer_sell_through_flat as flat

    opened: list[str] = []
    real_open = cst_layouts._open_for_preview

    def _spy(filename, raw, head_rows, sheet_name=None):
        opened.append(filename)
        return real_open(filename, raw, head_rows, sheet_name)

    def _no_whole_read(*_a, **_k):
        raise AssertionError("the preview must not read the sheets again")

    monkeypatch.setattr(cst_layouts, "_open_for_preview", _spy)
    monkeypatch.setattr(cst_layouts, "_read_workbook_sheets", _no_whole_read)
    monkeypatch.setattr(flat, "_read_workbook_sheets", _no_whole_read)
    raw = _xlsx({"Data": [HEADER, *_late_rows(3_000, late_from=2_500)]})
    info = sniff_preview("f.xlsx", raw, EXPECTED)
    assert opened == ["f.xlsx"]
    assert info is not None and info["samples"]["Late col"][0] == "L2500"


def test_the_preview_finds_the_upload_columns() -> None:
    body = _late_rows(SNIFF_MAX_ROWS * 3, late_from=SNIFF_MAX_ROWS + 50)
    cases = {
        # Header found by its aliases under a title block, on the second sheet.
        "aliased.xlsx": _xlsx(
            {"Read me": [["About this report"]], "Data": [["Weekly sales"], [], HEADER, *body]}
        ),
        # No alias known: the fullest of the first rows.
        "unknown.xlsx": _xlsx({"Sheet1": [["Report"], ["Artikel", "Stuks", "Voorraad"], *body]}),
        "plain.csv": _csv([HEADER, *body]),
    }
    for name, raw in cases.items():
        upload = sniff_columns(name, raw, EXPECTED, max_rows=SNIFF_MAX_ROWS)
        preview = sniff_preview(name, raw, EXPECTED)
        assert upload is not None and preview is not None, name
        assert preview["columns"] == upload["columns"], name
        assert layout_signature(preview["columns"]) == layout_signature(upload["columns"]), name
        # The column blank at the top has examples in the preview (read on past the top).
        assert len(preview["samples"][preview["columns"][2]]) == PREVIEW_SAMPLE_COUNT, name


def test_unreadable_files_preview_as_none() -> None:
    assert sniff_preview("junk.xlsx", b"not a workbook", EXPECTED) is None
    assert sniff_preview("notes.txt", b"hello", EXPECTED) is None
    assert PREVIEW_ROW_CAP == 50_000


# --- child processes -----------------------------------------------------------------------------


def _run(coro):
    return asyncio.run(coro)


def test_child_reads_come_back_by_position_for_same_named_files() -> None:
    first = _csv([["SKU", "Units"], ["A1", 1]])
    second = _csv([["Barcode", "Qty", "Store"], ["600", 2, "S1"]])
    files = [("week.csv", first), ("week.csv", second)]
    out = _run(cst_file_preview.read_in_child(cst_file_preview.preview_file, files, EXPECTED))
    assert len(out) == 2
    assert out[0]["sniff"]["columns"] == ["SKU", "Units"]
    assert out[1]["sniff"]["columns"] == ["Barcode", "Qty", "Store"]


def test_one_failing_read_does_not_fail_the_others() -> None:
    good = _csv([["SKU", "Units"], ["A1", 1]])
    files = [("good.csv", good), ("boom.csv", b"x"), ("good.csv", good)]
    out = _run(cst_file_preview.read_in_child(raise_for_boom, files, EXPECTED))
    assert out[0] == {"columns": ["SKU", "Units"]}
    assert out[1] == {"error": "the reader failed (RuntimeError)"}
    assert out[2] == {"columns": ["SKU", "Units"]}


def raise_for_boom(path: str, filename: str, expected_columns: dict) -> dict:
    """Child-side reader for the test above (module level: picklable under spawn)."""
    if filename == "boom.csv":
        raise RuntimeError("cannot read this one")
    from pathlib import Path

    info = sniff_columns(filename, Path(path).read_bytes(), expected_columns)
    return {"columns": info["columns"]} if info else {}


def test_read_errors_are_worded_for_the_dialog() -> None:
    from concurrent.futures.process import BrokenProcessPool

    assert "longer than 600 s" in cst_file_preview.read_error(TimeoutError())
    assert "process reading it stopped" in cst_file_preview.read_error(BrokenProcessPool())
    worded = cst_file_preview.read_error(ValueError("secret cell text"))
    assert worded == "the reader failed (ValueError)"

def test_selected_sheet_drives_both_preview_and_upload(tmp_path):
    raw = _xlsx({"Comparison": [["SKU", "Units"], ["A", 9]], "Detail": [["Barcode", "Qty", "Chain"], ["B", 2, "Retailer"]]})
    path = tmp_path / "report.xlsx"
    path.write_bytes(raw)
    assert cst_file_preview.worksheet_names(str(path), path.name, {})["sheets"] == ["Comparison", "Detail"]
    preview = cst_file_preview.preview_file(str(path), path.name, EXPECTED, "Detail")
    upload = cst_file_preview.upload_columns(str(path), path.name, EXPECTED, "Detail")
    assert preview["sniff"]["columns"] == upload["columns"] == ["Barcode", "Qty", "Chain"]
    assert preview["sniff"]["samples"]["Chain"] == ["Retailer"]
    assert cst_file_preview.upload_columns(str(path), path.name, EXPECTED, "Missing") is None
