"""The cost and reserve file: one sheet for one quarter, for everyone or for one customer.

``build_file`` writes the workbook a person fills in. ``read_file`` reads it back, or a CSV with the
same columns, into plain text cells. Percent cells keep their ``%``, so 1% can never be read as 100%.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ALL_CUSTOMERS = "All customers"
MAX_ROWS = 20_000

# key, heading, number format, width
COLUMNS: tuple[tuple[str, str, str | None, int], ...] = (
    ("quarter", "Quarter", None, 10),
    ("customer", "Customer", None, 22),
    ("customer_code", "Customer code", None, 16),
    ("sku", "SKU", None, 20),
    ("part_number", "Part number", None, 20),
    ("sales_model", "Sales model", None, 24),
    ("model_name", "Model", None, 24),
    ("controlled_cost_amount", "PM cost", "#,##0.00##", 12),
    ("landed_cost_amount", "Landed cost", "#,##0.00##", 12),
    ("controlled_cost_currency_code", "Cost currency", None, 14),
    ("fx_plan_currency_per_cost_currency", "Exchange rate", "0.00####", 14),
    ("exchange_rate_date", "Exchange rate date", None, 18),
    ("vat_rate_pct", "VAT %", "0.00%", 10),
    ("reserve_total_pct", "Reserve %", "0.00%", 11),
    ("promo_reserve_split_pct", "Promotion share %", "0.00%", 18),
    ("note", "Note", None, 60),
)
_HEADINGS = {re.sub(r"[^a-z0-9]+", "_", heading.lower()).strip("_"): key for key, heading, _f, _w in COLUMNS}
_ALIASES = {
    **_HEADINGS,
    **{key: key for key, *_ in COLUMNS},
    "campaign_support_reserve_split_pct": "promo_reserve_split_pct",
    "sales_model_name": "sales_model",
    "period_label": "quarter",
    "customer_name": "customer",
}
_FILL_IN = {"controlled_cost_amount", "reserve_total_pct", "promo_reserve_split_pct"}
_NOT_COST = ("dap", "rand_landed", "disti_cost", "landed_cost", "sell_in_price", "oem_buy", "evidence")


def build_file(rows: Iterable[dict[str, Any]]) -> bytes:
    """Rows keyed by column. Text is written as text: nothing in a name can become a formula."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Costs and reserves"
    sheet.append([heading for _k, heading, _f, _w in COLUMNS])
    for i, (_key, _heading, _format, width) in enumerate(COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(i)].width = width
        head = sheet.cell(row=1, column=i)
        head.font = Font(bold=True)
        head.alignment = Alignment(vertical="center")
    to_fill = PatternFill("solid", fgColor="FFF4CC")
    for r, row in enumerate(rows, start=2):
        for c, (key, _heading, number_format, _width) in enumerate(COLUMNS, start=1):
            value = row.get(key)
            cell = sheet.cell(row=r, column=c)
            if number_format:
                cell.number_format = number_format
                if value is not None:
                    cell.value = float(value)
            elif value not in (None, ""):
                cell.value = str(value)
                cell.data_type = "s"
            if key in _FILL_IN and value is None:
                cell.fill = to_fill
    sheet.freeze_panes = "E2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(sheet.max_row, 1)}"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _clean(value: Any) -> str:
    text = "" if value is None else str(value).replace("\u00a0", " ").strip()
    return "" if text.lower() in ("nan", "none", "null") else text


def _plain(number: float) -> str:
    return format(Decimal(repr(number)), "f")


def _excel_text(cell: Any) -> str:
    value = cell.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return _clean(value)
    if "%" in str(cell.number_format or ""):
        return f"{Decimal(repr(value)) * 100:f}%"
    return _plain(value)


def _excel_rows(content: bytes) -> list[list[str]]:
    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        rows = []
        for row in book.worksheets[0].iter_rows(max_col=60):
            rows.append([_excel_text(c) for c in row])
            if len(rows) > MAX_ROWS + 1:
                break
        return rows
    finally:
        book.close()


def _csv_rows(content: bytes) -> list[list[str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # what Excel writes for plain "CSV"
    first = text.lstrip("\r\n").split("\n", 1)[0]
    delimiter = max((",", ";", "\t"), key=first.count)
    rows = [[_clean(v) for v in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    if delimiter != ",":
        # Such a file comes from a computer with decimal commas.
        rows = [[re.sub(r"^(-?\d+),(\d+)(\s*%?)$", r"\1.\2\3", v) for v in row] for row in rows]
    return rows


def read_file(content: bytes) -> tuple[list[tuple[int, dict[str, str]]], str | None]:
    """((row number in the file, cells by column key), ...) or why the file cannot be read."""
    if not content.strip():
        return [], "The file is empty."
    try:
        table = _excel_rows(content) if content[:2] == b"PK" else _csv_rows(content)
    except Exception:
        return [], "This file cannot be opened. Upload the downloaded Excel file, or a CSV."
    if not table or not any(table[0]):
        return [], "The first row must hold the column headings."
    keys: list[str | None] = []
    for heading in table[0]:
        name = re.sub(r"[^a-z0-9]+", "_", heading.lower()).strip("_")
        key = _ALIASES.get(name)
        if key is None and any(word in name for word in _NOT_COST):
            return [], f'The column "{heading}" is not allowed: a DAP or evidence price is not a PM cost.'
        if key is not None and key in keys:
            return [], f'The column "{heading}" is in the file twice.'
        keys.append(key)
    if not {"sku", "part_number", "sales_model"} & set(keys):
        return [], "The file has no SKU or part number column."
    rows = [
        (n, {k: v for k, v in zip(keys, cells) if k is not None})
        for n, cells in enumerate(table[1:], start=2)
        if any(cells)
    ]
    if len(rows) > MAX_ROWS:
        return [], f"The file has more than {MAX_ROWS} rows."
    return rows, None


def parse_number(text: str) -> Decimal | None:
    """None when it is not a number. ``1,234.50``, ``1 234,50`` and ``18,61`` are all read."""
    t = re.sub(r"\s", "", text)
    if "," in t and "." in t:
        drop, point = (",", ".") if t.rfind(".") > t.rfind(",") else (".", ",")
        t = t.replace(drop, "").replace(point, ".")
    elif "," in t:
        t = t.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", t) else t.replace(",", ".", 1)
    try:
        number = Decimal(t)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def parse_share(text: str) -> tuple[Decimal | None, str | None]:
    """A share between 0 and 1, from ``10%``, ``10`` or ``0.10``. Returns (value, problem)."""
    percent = text.rstrip().endswith("%")
    number = parse_number(text.rstrip().rstrip("%"))
    if number is None:
        return None, "is not a number"
    if percent:
        number = number / 100
    elif number == 1:
        return None, "is 1: write 1% or 100%"
    elif number > 1:
        number = number / 100
    if not 0 <= number <= 1:
        return None, "must be between 0% and 100%"
    return number, None
