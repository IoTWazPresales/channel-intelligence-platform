"""CST feed-owned layouts, header detection, column mapping and upload."""

from __future__ import annotations

import hashlib
import io
import re
from collections.abc import Callable, Iterator, Sequence
from datetime import date
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, joinedload

from app.models.dimensions import DimCustomer
from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_sellthrough_layout import CustomerSellthroughLayout
from app.models.ingestion import ImportTemplate, SourceDefinition
from app.services.customer_reporting import reporting_customer_clauses
from app.services.imports.cst_d1 import feed_profile_vat_basis
from app.services.imports.parsers.customer_sell_through_measures import (
    MONEY_FIELDS,
    PAIRED_MONEY_TARGETS,
    VAT_BASES,
    carry_over_money_targets,
    money_target,
    normalize_vat_basis,
)
from app.services.imports.parsers.customer_sell_through_flat import (
    CANONICAL_FIELDS,
    IDENTIFIER_SLOT_FIELDS,
    PRODUCT_IDENTIFIER_FIELDS,
    _build_alias_index,
    _excel_engine_for_filename,
    _normalize_text,
    _read_workbook_sheets,
    _resolve_source_columns,
    _select_sheet_with_header,
    normalize_cst_expected_columns,
)

CST_TEMPLATE_SLUG = "customer_sell_through"
ANCHOR_SOURCE_CODE = "cst_customer_upload"
ANCHOR_SOURCE_NAME = "Customer sell-through upload"
DEFAULT_STRUCTURE = "flat"

# Labels shown in the column-mapping step: the standard sell-through columns (Warren 2026-10-19).
# Main list first, then "More columns". The older single product column is not offered for a new
# mapping; it is listed (LEGACY_PRODUCT_TARGET) only so a layout that uses it still reads.
CANONICAL_LABELS: dict[str, str] = {
    "raw_period_ref": "Period (sale date, week or month)",
    "raw_sales_model_token": "Sales model / marketing name",
    "raw_part_number_token": "Part number",
    "raw_barcode_token": "Barcode (EAN or UPC)",
    "raw_article_token": "Customer product code",
    "units_sold": "Units sold",
    "reported_soh": "On-hand (stock)",
    "raw_location_token": "Store / site",
    "listing_external_id": "Listing ID (website listing, e.g. ASIN/TSIN)",
    # More columns
    "listing_marketplace": "Marketplace",
    "in_transit_units": "In-transit units",
    "on_order_units": "On-order units",
}
MORE_COLUMNS: frozenset[str] = frozenset({"listing_marketplace", "in_transit_units", "on_order_units"})

# "Prices & values" (Warren 2026-12-04): every money figure is offered as a pair, ex VAT and incl
# VAT, side by side. The basis-less targets are no longer offered; a saved layout that still uses
# one is carried over to the pair on the customer's VAT basis (``carry_over_money_targets``).
MONEY_LABELS: dict[str, str] = {
    "unit_cost": "Unit cost",
    "unit_sell_price": "Unit selling price",
    "unit_promo_price": "Unit promo price",
    "total_cost_amount": "Total cost",
    "total_sell_amount": "Total revenue",
    "total_soh_value": "Inventory value (on hand)",
    "unit_mac": "Unit MAC",
}
BASIS_LABELS: dict[str, str] = {"ex_vat": "ex VAT", "inc_vat": "incl VAT"}
MONEY_GROUP = "money"
# Every target a layout may name: the standard columns and the money pairs.
MAPPABLE_TARGETS: frozenset[str] = frozenset(CANONICAL_FIELDS) | frozenset(PAIRED_MONEY_TARGETS)


def money_target_label(target: str) -> str | None:
    pair = PAIRED_MONEY_TARGETS.get(target)
    if pair is None:
        return None
    return f"{MONEY_LABELS[pair[0]]} {BASIS_LABELS[pair[1]]}"
LEGACY_PRODUCT_TARGET = "raw_product_token"
LEGACY_PRODUCT_LABEL = "Product, any identifier (older layouts)"

# Header names the mapping step suggests for the identifier columns. The parser itself never guesses
# these: a column is a part number, barcode or sales model only because a layout maps it.
SLOT_SUGGESTIONS: dict[str, frozenset[str]] = {
    "raw_barcode_token": frozenset(
        {"barcode", "bar code", "ean", "ean code", "ean13", "ean 13", "upc", "upc code", "ean/upc", "upc/ean", "gtin"}
    ),
    "raw_part_number_token": frozenset(
        {"part number", "part no", "part no.", "partno", "part num", "part nr", "p/n", "mpn",
         "manufacturer part number", "mfr part no", "oem part number"}
    ),
    "raw_sales_model_token": frozenset(
        {"sales model", "sales model name", "model", "model name", "marketing name"}
    ),
}


def mapping_targets(*, variable_customer: bool = False) -> list[dict[str, Any]]:
    """The targets the column-mapping step offers: the standard columns, ``group`` main or more."""
    out = [
        {"value": k, "label": v, "group": "more" if k in MORE_COLUMNS else "main"}
        for k, v in CANONICAL_LABELS.items()
    ]
    if variable_customer:
        out.insert(0, {"value": "raw_customer_token", "label": "Customer", "group": "main"})
    out.extend(money_mapping_targets())
    out.append({"value": LEGACY_PRODUCT_TARGET, "label": LEGACY_PRODUCT_LABEL, "group": "more", "legacy": True})
    return out


def money_mapping_targets() -> list[dict[str, Any]]:
    """The "Prices & values" targets, each figure's ex VAT and incl VAT side by side."""
    return [
        {
            "value": money_target(field, basis),
            "label": f"{MONEY_LABELS[field]} {BASIS_LABELS[basis]}",
            "group": MONEY_GROUP,
            "field": field,
            "field_label": MONEY_LABELS[field],
            "basis": basis,
        }
        for field in MONEY_FIELDS
        for basis in VAT_BASES
    ]


_UNNAMED_RE = re.compile(r"^(unnamed:\s*\d+|col_\d+)$")
# Currency / unit stubs under a measure label in dual-header exports: not part of a layout.
_STUB_RE = re.compile(r"^(zar|usd|eur|gbp|r|\$|%|ea|each|uom|pc|pcs|unit)$")
# Columns named for a period (a week, a month, a day) change from file to file; the layout is the
# columns that stay. "49-2025", "027.2026", "2026-w14", "wk 14", "week 14 2026", "jan 2026", "2026-03-30".
_PERIOD_HEADER_RES = (
    re.compile(r"^\d{1,3}[-./]\d{4}$"),
    re.compile(r"^\d{4}[-./]w?\d{1,2}([-./]\d{1,2})?$"),
    re.compile(r"^(wk|w|week|wek)\s*\d{1,2}(\s*[-./]?\s*\d{2,4})?$"),
    re.compile(r"^(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[\s\-./]*\d{2,4}$"),
)
_MEASURE_PERIOD_RE = re.compile(r"^(?P<measure>.+?)\s+(\d{1,3}[-./]\d{4}|\d{4}-w\d{1,2})$")


def normalize_header(value: Any) -> str:
    """Case, spacing and blank-insensitive header text."""
    text = _normalize_text(value) or ""
    return re.sub(r"\s+", " ", text).strip().lower()


def meaningful_headers(columns: list[Any]) -> list[str]:
    """Normalised header labels with blank / auto-named columns left out, in file order."""
    out: list[str] = []
    for c in columns:
        n = normalize_header(c)
        if n and not _UNNAMED_RE.match(n):
            out.append(n)
    return out


def _signature_token(header: str) -> str | None:
    """What a header contributes to the layout fingerprint; ``None`` when it contributes nothing."""
    if _STUB_RE.match(header):
        return None
    if any(r.match(header) for r in _PERIOD_HEADER_RES):
        return "<period>"
    m = _MEASURE_PERIOD_RE.match(header)
    if m:
        return f"{m.group('measure')} <period>"
    return header


def signature_tokens(columns: list[Any]) -> set[str]:
    return {t for t in (_signature_token(h) for h in meaningful_headers(columns)) if t}


def layout_signature(columns: list[Any]) -> str:
    """Fingerprint of a header set: order, case, blank columns, unit stubs and period-named columns do not matter."""
    return hashlib.sha256("\n".join(sorted(signature_tokens(columns))).encode("utf-8")).hexdigest()[:16]


def cst_template_expected_columns(db: Session) -> dict[str, Any]:
    tpl = db.scalar(select(ImportTemplate).where(ImportTemplate.slug == CST_TEMPLATE_SLUG))
    return normalize_cst_expected_columns(tpl.expected_columns if tpl and tpl.expected_columns else {})


# Rows of each sheet read when only the columns are needed. Header detection looks at the first
# ten rows, so the columns (and the layout they match) come out the same; a whole read of an 11 MB
# workbook took 34 s in the upload request (6 Dec 2026, job 1702). Samples need the whole read: a
# compiled file can leave a column blank for its first thousands of rows, so the mapping step still
# reads everything.
SNIFF_MAX_ROWS = 200
# The column-mapping preview reads on, once, row by row, until every column has
# PREVIEW_SAMPLE_COUNT examples, and never past PREVIEW_ROW_CAP rows of the sheet. A column still
# empty then is reported as such (``empty_sample_columns``), not left blank.
PREVIEW_SAMPLE_COUNT = 3
PREVIEW_ROW_CAP = 50_000
# Excel error values: no example, as pandas reads them (NaN).
_EXCEL_ERRORS = frozenset({"#N/A", "#VALUE!", "#REF!", "#DIV/0!", "#NUM!", "#NAME?", "#NULL!"})


def _fallback_header_row(raw: pd.DataFrame) -> int | None:
    """Row of the first ten with the most filled cells (a header the aliases do not recognise)."""
    best_row, best_count = None, 1
    for i in range(min(10, len(raw))):
        filled = sum(1 for c in raw.iloc[i].tolist() if _normalize_text(c))
        if filled > best_count:
            best_row, best_count = i, filled
    return best_row


def sniff_columns(
    filename: str,
    raw_bytes: bytes,
    expected_columns: dict[str, Any],
    field_mapping: dict[str, str] | None = None,
    *,
    max_rows: int | None = None,
    sheet_name: str | None = None,
) -> dict[str, Any] | None:
    """Columns the parser would read: the header row its alias match finds, else the fullest of the first rows.

    Returns ``{"columns": [...], "samples": {column: [first values]}}`` or ``None`` when the file
    cannot be read or holds no header. ``max_rows`` (e.g. ``SNIFF_MAX_ROWS``) reads only the top of
    each sheet: the same columns, but samples only from those rows. ``None`` reads every row.
    """
    expected = normalize_cst_expected_columns(expected_columns)
    alias_index = _build_alias_index(dict(field_mapping or {}), expected)
    try:
        # Read once: the alias match and the fallback below look at the same sheets.
        sheets = _read_workbook_sheets(raw_bytes, filename, max_rows=max_rows, sheet_name=sheet_name)
        found = _header_frame(raw_bytes, filename, alias_index, sheets)
    except Exception:
        return None
    if found is None:
        return None
    _sheet, df = found
    columns = [str(c) for c in df.columns]
    samples = _first_samples(df, columns)
    return {"columns": columns, "samples": samples}


def _header_frame(
    raw_bytes: bytes,
    filename: str,
    alias_index: dict[str, set[str]],
    sheets: list[tuple[str, pd.DataFrame]],
) -> tuple[str, pd.DataFrame] | None:
    """The sheet the parser would read and its rows under the header (the header as column names).

    The alias match first (the parser's own, sheet by sheet in file order), else the fullest of the
    first rows of the first sheet that has one. Column ``i`` of the frame is column ``i`` of the
    sheet.
    """
    for name, raw in sheets:
        df, _first = _select_sheet_with_header(
            raw_bytes, filename, alias_index, sheets=[(name, raw)]
        )
        if df is not None:
            return name, df
    for name, raw in sheets:
        if raw is None or raw.empty:
            continue
        row = _fallback_header_row(raw)
        if row is None:
            continue
        headers = [_normalize_text(c) or f"col_{i}" for i, c in enumerate(raw.iloc[row].tolist())]
        df = raw.iloc[row + 1 :].copy()
        df.columns = headers
        return name, df.reset_index(drop=True)
    return None


def _first_positions(columns: list[str]) -> dict[str, int]:
    """Column name -> its first position (a repeated header takes its first column's values)."""
    out: dict[str, int] = {}
    for i, c in enumerate(columns):
        out.setdefault(c, i)
    return out


def _first_samples(df: pd.DataFrame, columns: list[str]) -> dict[str, list[str]]:
    samples: dict[str, list[str]] = {}
    for col, pos in _first_positions(columns).items():
        vals: list[str] = []
        for v in df.iloc[:, pos].tolist():
            text = _sample_text(v)
            if text:
                vals.append(text)
            if len(vals) >= PREVIEW_SAMPLE_COUNT:
                break
        samples[col] = vals
    return samples


def _sample_text(value: Any) -> str | None:
    """A cell as an example, as pandas reads it (whole numbers without ``.0``); 60 characters."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = _normalize_text(value)
    if not text or text in _EXCEL_ERRORS:
        return None
    return text[:60]


def _open_for_preview(filename: str, raw_bytes: bytes, head_rows: int, sheet_name: str | None = None) -> tuple[
    list[tuple[str, pd.DataFrame]], Callable[[str], Iterator[Sequence[Any]]], Callable[[], None]
]:
    """Open a file once: the top ``head_rows`` of every sheet as ``_read_workbook_sheets`` reads
    them, and the rows below that of one sheet, one by one, from the same open file.

    Returns ``(heads, rest, close)``. ``rest(sheet)`` yields each further row of the sheet as a
    tuple (position ``i`` = column ``i``), from row ``head_rows + 1`` on, until the sheet ends.
    """
    lower = (filename or "").lower()
    bio = io.BytesIO(raw_bytes)
    if lower.endswith(".csv"):
        if sheet_name and sheet_name != "Sheet1":
            raise ValueError("Choose Sheet1 for a CSV file.")
        reader = pd.read_csv(bio, header=None, dtype=object, iterator=True)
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
    engine = _excel_engine_for_filename(filename)
    if engine == "openpyxl":
        from openpyxl import load_workbook

        # The options pandas itself opens a workbook with: read only, cached values.
        wb = load_workbook(bio, read_only=True, data_only=True, keep_links=False)
        book = pd.ExcelFile(wb, engine="openpyxl")
        heads = [
            (n, pd.read_excel(book, sheet_name=n, header=None, dtype=object, nrows=head_rows))
            for n in book.sheet_names if sheet_name is None or n == sheet_name
        ]

        def rest_xlsx(sheet: str) -> Iterator[Sequence[Any]]:
            ws = wb[sheet]
            ws.reset_dimensions()  # no padding rows past the sheet's real end
            yield from ws.iter_rows(min_row=head_rows + 1, values_only=True)

        return heads, rest_xlsx, wb.close
    if engine == "xlrd":
        import xlrd

        xbook = xlrd.open_workbook(file_contents=raw_bytes)
        book = pd.ExcelFile(xbook, engine="xlrd")
        heads = [
            (n, pd.read_excel(book, sheet_name=n, header=None, dtype=object, nrows=head_rows))
            for n in book.sheet_names if sheet_name is None or n == sheet_name
        ]

        def rest_xls(sheet: str) -> Iterator[Sequence[Any]]:
            sh = xbook.sheet_by_name(sheet)
            for r in range(head_rows, sh.nrows):
                yield tuple(_xls_value(c, xbook.datemode) for c in sh.row(r))

        return heads, rest_xls, xbook.release_resources
    raise ValueError("Unsupported file type; use .csv, .xlsx, .xlsm, or .xls")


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


def sniff_preview(
    filename: str,
    raw_bytes: bytes,
    expected_columns: dict[str, Any],
    *,
    sheet_name: str | None = None,
    row_cap: int = PREVIEW_ROW_CAP,
    head_rows: int = SNIFF_MAX_ROWS,
) -> dict[str, Any] | None:
    """``sniff_columns`` for the column-mapping preview, in one pass that stops early.

    The columns come from the top ``head_rows`` rows, exactly as the upload reads them (so the
    layout signature is the same). Examples are then read on, row by row from the same open file,
    only while some column has fewer than ``PREVIEW_SAMPLE_COUNT``; the read stops at ``row_cap``
    rows of the sheet. Adds ``rows_scanned`` (rows of the sheet read), ``whole_file`` (the sheet
    ended within them) and ``empty_sample_columns`` (columns with no value in those rows).
    """
    expected = normalize_cst_expected_columns(expected_columns)
    alias_index = _build_alias_index({}, expected)
    close: Callable[[], None] | None = None
    rows: Iterator[Sequence[Any]] | None = None
    try:
        heads, rest, close = _open_for_preview(filename, raw_bytes, head_rows, sheet_name)
        found = _header_frame(raw_bytes, filename, alias_index, heads)
        if found is None:
            return None
        sheet, df = found
        columns = [str(c) for c in df.columns]
        samples = _first_samples(df, columns)
        head_len = len(dict(heads)[sheet])
        rows_scanned = head_len
        whole_file = head_len < head_rows
        wanting = {
            col: pos
            for col, pos in _first_positions(columns).items()
            if len(samples[col]) < PREVIEW_SAMPLE_COUNT
        }
        if wanting:
            # Read on even when the head looks short: pandas drops a sheet's trailing blank rows.
            whole_file = True
            rows = rest(sheet)
            try:
                for row in rows:
                    if rows_scanned < head_rows:
                        rows_scanned = head_rows  # the stream starts below the head
                    if rows_scanned >= row_cap:
                        whole_file = False
                        break
                    rows_scanned += 1
                    for col, pos in list(wanting.items()):
                        text = _sample_text(row[pos]) if pos < len(row) else None
                        if text:
                            samples[col].append(text)
                            if len(samples[col]) >= PREVIEW_SAMPLE_COUNT:
                                del wanting[col]
                    if not wanting:
                        whole_file = False
                        break
            except Exception:  # noqa: BLE001 - a bad row further down ends the examples, not the preview
                whole_file = False
    except Exception:
        return None
    finally:
        for closer in (getattr(rows, "close", None), close):
            if closer is not None:
                try:
                    closer()
                except Exception:  # noqa: BLE001 - closing a read-only file
                    pass
    return {
        "columns": columns,
        "samples": samples,
        "rows_scanned": int(rows_scanned),
        "whole_file": bool(whole_file),
        "empty_sample_columns": [c for c in columns if not samples.get(c)],
    }


def detect_mapping(
    columns: list[str], expected_columns: dict[str, Any], customer_basis: str | None = None
) -> dict[str, str]:
    """Header -> standard column, as the parser would resolve this file with no saved layout.

    The mapping step starts from this. Product columns are suggested by name only where the name says
    what the column is (barcode, part number, sales model); the older single product column is never
    suggested, so a new layout names each identifier itself.
    """
    resolved = _resolve_source_columns(list(columns), {}, normalize_cst_expected_columns(expected_columns))
    out: dict[str, str] = {}
    for canon, col in resolved.items():
        if col is not None and col not in out and canon != LEGACY_PRODUCT_TARGET:
            out[col] = canon
    taken = set(out.values())
    for col in columns:
        name = normalize_header(col).replace("_", " ")
        for slot, names in SLOT_SUGGESTIONS.items():
            if name in names and slot not in taken:
                out[col] = slot
                taken.add(slot)
                break
    # A money column found by the template's aliases is suggested on the customer's VAT basis; the
    # header text never decides ex or incl VAT.
    return carry_over_money_targets(out, customer_basis or "ex_vat")


def validate_field_mapping(columns: list[str], field_mapping: dict[str, str], *, variable_customer: bool = False) -> dict[str, str]:
    """Keep only entries whose header is in the file and whose target is a standard column; raise on a gap."""
    by_norm = {normalize_header(c): c for c in columns}
    clean: dict[str, str] = {}
    for header, target in (field_mapping or {}).items():
        if not target:
            continue
        if target in MONEY_FIELDS:
            raise ValueError(
                f"'{target}' needs its VAT basis: map the column to the ex VAT or the incl VAT target"
            )
        if target == "raw_customer_token" and not variable_customer:
            raise ValueError("The feed already specifies a customer")
        if target != "raw_customer_token" and target not in MAPPABLE_TARGETS:
            raise ValueError(f"'{target}' is not a standard sell-through column")
        file_header = by_norm.get(normalize_header(header))
        if file_header is None:
            raise ValueError(f"Column '{header}' is not in the file")
        clean[file_header] = target
    targets = set(clean.values())
    if variable_customer and list(clean.values()).count("raw_customer_token") != 1:
        raise ValueError("Map exactly one customer column for this feed")
    if not targets & set(PRODUCT_IDENTIFIER_FIELDS):
        raise ValueError(
            "Map at least one product identifier (part number, barcode, sales model or customer product code) before uploading"
        )
    revenue = {money_target("total_sell_amount", b) for b in VAT_BASES}
    if not targets & ({"units_sold", "reported_soh"} | revenue):
        raise ValueError("Map at least units sold or on-hand before uploading")
    return clean


# ---------------------------------------------------------------- reporting customers

def list_reporting_customers(db: Session) -> list[dict[str, Any]]:
    """Customers ticked as reporting customers.

    The tick is ``customer_report_config.reports_expected`` - the same list
    ``cst_d1.advance_cst_report_slots`` walks to open the due / late / missing slots (that job also
    skips customers that are not key accounts; the picker does not, so a ticked customer can always
    be uploaded for). A customer merged into another is not listed.
    """
    rows = db.execute(
        select(DimCustomer.id, DimCustomer.name, DimCustomer.is_key_account, CustomerReportConfig.expected_cadence)
        .join(CustomerReportConfig, CustomerReportConfig.customer_id == DimCustomer.id)
        .where(*reporting_customer_clauses())
        .order_by(DimCustomer.name)
    ).all()
    counts: dict[int, int] = {}
    for cid, n in db.execute(
        select(SourceDefinition.cst_fixed_customer_id, CustomerSellthroughLayout.id)
        .join(SourceDefinition, SourceDefinition.id == CustomerSellthroughLayout.source_id)
        .where(CustomerSellthroughLayout.is_hidden.is_(False))
    ).all():
        if cid is not None:
            counts[int(cid)] = counts.get(int(cid), 0) + 1
    return [
        {
            "id": int(r.id),
            "name": r.name,
            "is_key_account": bool(r.is_key_account),
            "expected_cadence": r.expected_cadence,
            "layout_count": counts.get(int(r.id), 0),
        }
        for r in rows
    ]


def is_reporting_customer(db: Session, customer_id: int) -> bool:
    return any(c["id"] == int(customer_id) for c in list_reporting_customers(db))


def upload_customer_query(tenant_id: str):
    return select(DimCustomer).where(
        DimCustomer.tenant_id == tenant_id,
        DimCustomer.merged_into_customer_id.is_(None),
        DimCustomer.customer_status == "active",
    )


def upload_customer(db: Session, customer_id: int, tenant_id: str) -> DimCustomer:
    from app.services.merge_redirect import follow_customer_merge_redirect_sync

    canonical = follow_customer_merge_redirect_sync(db, customer_id)
    customer = db.scalar(upload_customer_query(tenant_id).where(DimCustomer.id == canonical))
    if customer is None:
        raise ValueError("Choose an active customer from Customer Master")
    return customer


# ---------------------------------------------------------------- layouts

def fixed_customer_feed(db: Session, customer_id: int) -> SourceDefinition:
    """Find or create the fixed feed used by a customer-based upload."""
    match = SourceDefinition.cst_fixed_customer_id == customer_id
    feed = db.scalar(select(SourceDefinition).where(match))
    if feed is not None:
        return feed
    customer = db.get(DimCustomer, customer_id)
    template = db.scalar(select(ImportTemplate.id).where(ImportTemplate.slug == CST_TEMPLATE_SLUG))
    if customer is None or template is None:
        raise ValueError("Customer or customer sell-through import template is missing")
    db.execute(
        insert(SourceDefinition)
        .values(tenant_id=customer.tenant_id, import_template_id=template, code=f"cst_fixed_{customer_id}",
                name=customer.name, source_kind="file", cst_fixed_customer_id=customer_id,
                expected_template={"customer_id": customer_id}, is_active=True, is_hidden=False)
        .on_conflict_do_nothing(index_elements=[SourceDefinition.cst_fixed_customer_id],
                                index_where=SourceDefinition.cst_fixed_customer_id.is_not(None))
    )
    return db.scalars(select(SourceDefinition).where(match)).one()


def uses_legacy_product_slot(field_mapping: dict[str, str] | None) -> bool:
    """True for a layout that maps the older single product column and none of the identifier columns."""
    targets = set((field_mapping or {}).values())
    return LEGACY_PRODUCT_TARGET in targets and not targets & set(IDENTIFIER_SLOT_FIELDS)


def customer_vat_basis(db: Session, customer_id: int | None) -> str:
    """The customer's feed VAT basis (``feed_profile_json.vat_basis``, else ex VAT)."""
    if customer_id is None:
        return "ex_vat"
    cfg = db.scalar(select(CustomerReportConfig).where(CustomerReportConfig.customer_id == int(customer_id)))
    return normalize_vat_basis(feed_profile_vat_basis(cfg)) or "ex_vat"


def layout_to_dict(layout: CustomerSellthroughLayout, customer_basis: str | None = None) -> dict[str, Any]:
    mapping = dict(layout.field_mapping or {})
    return {
        "id": int(layout.id),
        "customer_id": layout.fixed_customer_id,
        "source_id": layout.source_id,
        "name": layout.name,
        "header_signature": layout.header_signature,
        "headers": list(layout.headers or []),
        "field_mapping": carry_over_money_targets(mapping, customer_basis) if customer_basis else mapping,
        "report_structure_type": layout.report_structure_type or DEFAULT_STRUCTURE,
        "origin": layout.origin,
        "is_hidden": bool(layout.is_hidden),
        "uses_legacy_product_slot": uses_legacy_product_slot(layout.field_mapping),
    }


def list_layouts(db: Session, customer_id: int | None = None, *, source_id: int | None = None, include_hidden: bool = False) -> list[CustomerSellthroughLayout]:
    stmt = select(CustomerSellthroughLayout).where(_layout_owner(customer_id, source_id))
    if not include_hidden:
        stmt = stmt.where(CustomerSellthroughLayout.is_hidden.is_(False))
    return list(db.scalars(stmt.order_by(CustomerSellthroughLayout.id)).all())


def customer_feed_layouts(customer_id: int):
    """Where-clause: the layouts of the customer's fixed feed (the feed is the owner, D3)."""
    feed_id = (
        select(SourceDefinition.id)
        .where(SourceDefinition.cst_fixed_customer_id == int(customer_id))
        .scalar_subquery()
    )
    return CustomerSellthroughLayout.source_id == feed_id


def _layout_owner(customer_id: int | None, source_id: int | None):
    if source_id is not None:
        return CustomerSellthroughLayout.source_id == source_id
    if customer_id is None:
        raise ValueError("Choose a sell-through feed")
    return customer_feed_layouts(customer_id)


def find_matching_layout(db: Session, customer_id: int | None, columns: list[str], *, source_id: int | None = None) -> CustomerSellthroughLayout | None:
    sig = layout_signature(columns)
    return db.scalar(
        select(CustomerSellthroughLayout).where(
            _layout_owner(customer_id, source_id),
            CustomerSellthroughLayout.header_signature == sig,
            CustomerSellthroughLayout.is_hidden.is_(False),
        )
    )


def closest_layout(
    db: Session, customer_id: int | None, columns: list[str], *, source_id: int | None = None, minimum: float = 0.5
) -> CustomerSellthroughLayout | None:
    """The customer's saved layout whose header set is most like this file's (to prefill the mapping step)."""
    mine = signature_tokens(columns)
    best, best_score = None, minimum
    for lay in list_layouts(db, customer_id, source_id=source_id):
        theirs = signature_tokens(list(lay.headers or []))
        if not mine or not theirs:
            continue
        score = len(mine & theirs) / len(mine | theirs)
        if score >= best_score:
            best, best_score = lay, score
    return best


def _free_name(db: Session, source_id: int, name: str) -> str:
    base = (name or "").strip()[:240] or "Layout"
    taken = {n.lower() for n in db.scalars(
        select(CustomerSellthroughLayout.name).where(CustomerSellthroughLayout.source_id == source_id)
    ).all()}
    if base.lower() not in taken:
        return base
    n = 2
    while f"{base} ({n})".lower() in taken:
        n += 1
    return f"{base} ({n})"


def save_layout(
    db: Session,
    *,
    customer_id: int | None = None,
    source_id: int | None = None,
    name: str,
    columns: list[str],
    field_mapping: dict[str, str],
    report_structure_type: str | None = None,
    origin: str = "upload",
    origin_source_id: int | None = None,
    origin_import_job_id: int | None = None,
) -> tuple[CustomerSellthroughLayout, bool]:
    """Save a layout for a customer and header set. Returns ``(layout, created)``.

    A header set the customer already has is returned unchanged (never overwritten); a hidden one is
    brought back with the mapping given.
    """
    if source_id is None:
        if customer_id is None:
            raise ValueError("Choose a sell-through feed")
        source_id = fixed_customer_feed(db, customer_id).id
    sig = layout_signature(columns)
    existing = db.scalar(
        select(CustomerSellthroughLayout).where(
            CustomerSellthroughLayout.source_id == source_id,
            CustomerSellthroughLayout.header_signature == sig,
        )
    )
    if existing is not None:
        if existing.is_hidden:
            existing.is_hidden = False
            existing.field_mapping = dict(field_mapping)
            db.add(existing)
            db.flush()
        return existing, False
    layout = CustomerSellthroughLayout(
        source_id=source_id,
        name=_free_name(db, source_id, name),
        header_signature=sig,
        headers=meaningful_headers(columns),
        field_mapping=dict(field_mapping),
        report_structure_type=report_structure_type or DEFAULT_STRUCTURE,
        origin=origin,
        origin_source_id=origin_source_id,
        origin_import_job_id=origin_import_job_id,
    )
    db.add(layout)
    db.flush()
    return layout, True


# ---------------------------------------------------------------- money column review (2026-12-04)

def _layout_money_rows(layout: CustomerSellthroughLayout, basis: str) -> list[dict[str, Any]]:
    """Each money column of a layout: its file column, the stored target and the carried-over one."""
    rows: list[dict[str, Any]] = []
    for header, target in (layout.field_mapping or {}).items():
        if target in MONEY_FIELDS:
            carried = money_target(target, basis)
            rows.append(
                {"column": header, "stored_target": target, "target": carried,
                 "target_label": money_target_label(carried), "carried_over": True}
            )
        elif target in PAIRED_MONEY_TARGETS:
            rows.append(
                {"column": header, "stored_target": target, "target": target,
                 "target_label": money_target_label(target), "carried_over": False}
            )
    return rows


def _unmapped_headers(layout: CustomerSellthroughLayout) -> list[str]:
    """The layout's stored headers that no column of its mapping names (period-named ones left out)."""
    mapped = {normalize_header(h) for h in (layout.field_mapping or {})}
    out: list[str] = []
    for h in layout.headers or []:
        n = normalize_header(h)
        if n and n not in mapped and _signature_token(n) == n and n not in out:
            out.append(n)
    return out


def money_review(db: Session, *, include_hidden: bool = False) -> dict[str, Any]:
    """Every saved layout's money columns, carried over to the customer's VAT basis, for review.

    Read only: a carried-over target is what the layout loads as today; saving it is the steward's
    call (``update_layout_money_mapping``).
    """
    stmt = select(CustomerSellthroughLayout, SourceDefinition.name).join(
        SourceDefinition, SourceDefinition.id == CustomerSellthroughLayout.source_id
    )
    if not include_hidden:
        stmt = stmt.where(CustomerSellthroughLayout.is_hidden.is_(False))
    layouts: list[dict[str, Any]] = []
    bases: dict[int | None, str] = {}
    for lay, cust_name in db.execute(stmt.order_by(SourceDefinition.name, CustomerSellthroughLayout.id)).all():
        cid = lay.fixed_customer_id
        if cid not in bases:
            bases[cid] = customer_vat_basis(db, cid)
        layouts.append(
            {
                "layout_id": int(lay.id),
                "layout_name": lay.name,
                "source_id": lay.source_id,
                "customer_id": cid,
                "customer_name": cust_name,
                "customer_vat_basis": bases[cid],
                "report_structure_type": lay.report_structure_type or DEFAULT_STRUCTURE,
                "is_hidden": bool(lay.is_hidden),
                "money_columns": _layout_money_rows(lay, bases[cid]),
                "unmapped_headers": _unmapped_headers(lay),
            }
        )
    return {
        "layouts": layouts,
        "targets": money_mapping_targets(),
        "money_column_count": sum(len(x["money_columns"]) for x in layouts),
        "layouts_with_money": sum(1 for x in layouts if x["money_columns"]),
    }


def update_layout_money_mapping(
    db: Session,
    layout: CustomerSellthroughLayout,
    changes: dict[str, str | None],
) -> CustomerSellthroughLayout:
    """Save a layout's money columns: re-point one, switch its basis, or map an unmapped header.

    ``changes`` is ``{file column: money target or None}``; None unmaps a money column. Every money
    column of the layout is stored with its basis in the name (the carried-over ones included).
    Only money targets are written here; other columns of the layout stay as they are.
    """
    basis = customer_vat_basis(db, layout.fixed_customer_id)
    mapping = carry_over_money_targets(dict(layout.field_mapping or {}), basis)
    by_norm = {normalize_header(h): h for h in mapping}
    allowed = {normalize_header(h) for h in (layout.headers or [])} | set(by_norm)
    for header, target in (changes or {}).items():
        key = normalize_header(header)
        if not key:
            continue
        if key not in allowed:
            raise ValueError(f"Column '{header}' is not one of this layout's columns")
        existing = by_norm.get(key)
        if existing is not None and mapping.get(existing) not in PAIRED_MONEY_TARGETS:
            raise ValueError(f"Column '{header}' is mapped to a non-money column; change it in the upload mapping")
        if target is None or target == "":
            if existing is not None:
                mapping.pop(existing)
                by_norm.pop(key, None)
            continue
        if target not in PAIRED_MONEY_TARGETS:
            raise ValueError(f"'{target}' is not a money target with its VAT basis")
        mapping[existing if existing is not None else header] = target
        by_norm[key] = existing if existing is not None else header
    layout.field_mapping = mapping
    db.add(layout)
    db.flush()
    return layout


# ---------------------------------------------------------------- the one internal source

def get_or_create_anchor_source(db: Session, tenant_id: str = "default") -> SourceDefinition:
    """The single internal source every sell-through upload hangs its job on (never shown to users).

    A job needs a source row; the customer is carried on the job (``staged_metadata.customer_id``).
    """
    src = db.scalar(
        select(SourceDefinition)
        .options(joinedload(SourceDefinition.import_template))
        .where(SourceDefinition.code == ANCHOR_SOURCE_CODE, SourceDefinition.tenant_id == tenant_id)
    )
    if src is not None:
        return src
    tpl = db.scalar(select(ImportTemplate).where(ImportTemplate.slug == CST_TEMPLATE_SLUG))
    if tpl is None:
        raise ValueError("The customer sell-through import template is missing")
    src = SourceDefinition(
        tenant_id=tenant_id,
        import_template_id=tpl.id,
        code=ANCHOR_SOURCE_CODE,
        name=ANCHOR_SOURCE_NAME,
        source_kind="file",
        expected_template=None,
        is_active=True,
        is_hidden=True,
    )
    db.add(src)
    db.flush()
    db.refresh(src)
    return src


# ---------------------------------------------------------------- upload: inspect and create

def inspect_files_for_customer(
    db: Session,
    customer_id: int | None,
    files: list[tuple[str, bytes]],
    *,
    source_id: int | None = None,
    sniffed: list[dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Per file: its columns, the customer's saved layout that matches them, else a detected mapping.

    ``sniffed`` (one ``sniff_preview`` result per file, in the order of ``files``, read elsewhere,
    e.g. in a child process) skips reading the files here. An entry ``{"error": reason}`` marks a
    file whose read failed; that file alone is reported unreadable.
    """
    expected = cst_template_expected_columns(db)
    basis = customer_vat_basis(db, customer_id)
    infos = _sniffed_by_position(files, sniffed)
    if infos is None:
        # The HTTP endpoint supplies its child-process reads. Direct callers also
        # finish database work before scanning every file and then query layouts.
        db.commit()
        infos = [sniff_preview(filename, raw, expected) for filename, raw in files]
    out: list[dict[str, Any]] = []
    for index, (filename, raw) in enumerate(files):
        info = infos[index]
        if info is None or "error" in info:
            out.append(
                {
                    "index": index,
                    "filename": filename,
                    "readable": False,
                    "unreadable_reason": _unreadable_reason(info),
                    "columns": [],
                    "layout_signature": None,
                    "layout": None,
                    "detected_mapping": {},
                    "samples": {},
                }
            )
            continue
        columns = info["columns"]
        layout = find_matching_layout(db, customer_id, columns, source_id=source_id)
        detected: dict[str, str] = {}
        similar = None
        layout_info = None
        if layout is None:
            detected = detect_mapping(columns, expected, basis)
            if customer_id is None:
                choices = [c for c in columns if normalize_header(c) in {"customer", "customer name", "customer code", "chain", "chain name", "retailer", "retailer name"}]
                if len(choices) == 1:
                    detected[choices[0]] = "raw_customer_token"
            similar = closest_layout(db, customer_id, columns, source_id=source_id)
            if similar is not None:
                by_norm = {normalize_header(c): c for c in columns}
                for header, target in carry_over_money_targets(similar.field_mapping, basis).items():
                    present = by_norm.get(normalize_header(header))
                    # A new layout names each identifier itself; the older single column is not carried over.
                    if present is not None and target in MAPPABLE_TARGETS and target != LEGACY_PRODUCT_TARGET:
                        detected[present] = target
        else:
            by_norm = {normalize_header(c): c for c in columns}
            layout_info = {
                "id": int(layout.id),
                "name": layout.name,
                # N-0111: a layout that maps the older single product column can be re-mapped into the
                # separate identifier columns; the mapping below is what it maps today, by this file's headers.
                "legacy_product_slot": uses_legacy_product_slot(layout.field_mapping),
                "mapping": {
                    by_norm[normalize_header(h)]: t
                    for h, t in carry_over_money_targets(layout.field_mapping, basis).items()
                    if normalize_header(h) in by_norm and (t in MAPPABLE_TARGETS or (customer_id is None and t == "raw_customer_token"))
                },
            }
        out.append(
            {
                "index": index,
                "filename": filename,
                "readable": True,
                "unreadable_reason": None,
                "columns": columns,
                "layout_signature": layout_signature(columns),
                "layout": layout_info,
                "similar_layout": {"id": int(similar.id), "name": similar.name} if similar else None,
                "detected_mapping": detected,
                "samples": info["samples"],
                # Rows read for the examples, and columns with no value in them (shown as such).
                "sample_rows_scanned": info.get("rows_scanned"),
                "samples_whole_file": info.get("whole_file"),
                "empty_sample_columns": info.get(
                    "empty_sample_columns", [c for c in columns if not info["samples"].get(c)]
                ),
            }
        )
    return out


UNREADABLE_FILE = "The file could not be read or has no header row"


def _unreadable_reason(info: dict[str, Any] | None) -> str:
    if info and info.get("error"):
        return f"The file could not be read: {info['error']}"
    return UNREADABLE_FILE


def _sniffed_by_position(
    files: list[tuple[str, bytes]], sniffed: list[dict[str, Any] | None] | None
) -> list[dict[str, Any] | None] | None:
    """``sniffed`` checked against ``files``: one entry per file, by position (never by name)."""
    if sniffed is None:
        return None
    if len(sniffed) != len(files):
        raise ValueError(f"{len(sniffed)} file reads for {len(files)} files")
    return list(sniffed)


def create_customer_upload_jobs(
    db: Session,
    *,
    customer_id: int | None = None,
    source_id: int | None = None,
    sheet_name: str | None = None,
    report_week: date | None = None,
    filenames_and_bytes: list[tuple[str, bytes]],
    new_layouts: list[dict[str, Any]] | None = None,
    sales_only: bool = False,
    stock_only: bool = False,
    confirmed_year: int | None = None,
    import_mode: str = "validate",
    process: bool = True,
    sniffed: list[dict[str, Any] | None] | None = None,
    tenant_id: str = "default",
) -> list[dict[str, Any]]:
    """Upload files for one customer.

    Each file takes the customer's saved layout that matches its headers; a file with no match needs
    an entry in ``new_layouts`` (``signature``, ``name``, ``field_mapping``) from the column-mapping
    step, saved on the feed before the job is made. Each file gets one job.
    ``process=False`` stores the jobs without parsing them (see ``create_cst_batch_job_sync``); the
    caller dispatches them. ``sniffed`` (one ``sniff_columns`` result per file, in the order of
    ``filenames_and_bytes``, read elsewhere, e.g. in a child process) skips reading the files'
    headers here; an entry ``{"error": reason}`` fails that file alone.
    """
    from app.services.imports.cst_batch import create_cst_batch_job_sync
    infos = _sniffed_by_position(filenames_and_bytes, sniffed)
    if infos is None:
        expected = cst_template_expected_columns(db)
        db.commit()
        infos = [
            sniff_columns(filename, raw, expected, max_rows=SNIFF_MAX_ROWS, sheet_name=sheet_name)
            for filename, raw in filenames_and_bytes
        ]
    if source_id is None:
        if customer_id is None:
            raise ValueError("Choose a sell-through feed")
        cid = int(upload_customer(db, customer_id, tenant_id).id)
        feed = fixed_customer_feed(db, cid)
    else:
        feed = db.scalar(select(SourceDefinition).join(ImportTemplate).where(
            SourceDefinition.id == source_id, SourceDefinition.tenant_id == tenant_id,
            SourceDefinition.is_active.is_(True), ImportTemplate.slug == CST_TEMPLATE_SLUG,
        ))
        if feed is None:
            raise ValueError("Choose an active sell-through feed")
        cid = feed.cst_fixed_customer_id
        if cid is not None:
            cid = int(upload_customer(db, cid, tenant_id).id)
    source_id = int(feed.id)

    spec_by_sig = {str(s.get("signature")): s for s in (new_layouts or []) if isinstance(s, dict)}
    outcomes: list[dict[str, Any]] = []
    placed: list[tuple[str, bytes, CustomerSellthroughLayout]] = []

    for index, (filename, raw) in enumerate(filenames_and_bytes):
        # Only the columns are used here (layout match and mapping check): read the top of the file.
        info = infos[index]
        if info is None or "error" in info:
            outcomes.append(
                {"outcome": "error", "filenames": [filename], "error": _unreadable_reason(info)}
            )
            continue
        columns = info["columns"]
        layout = find_matching_layout(db, cid, columns, source_id=source_id)
        spec = spec_by_sig.get(layout_signature(columns))
        if layout is not None and spec is not None and spec.get("layout_id") == int(layout.id):
            # N-0111: the uploader re-mapped a saved layout (e.g. into the separate identifier columns).
            try:
                clean = validate_field_mapping(columns, spec.get("field_mapping") or {}, variable_customer=cid is None)
            except ValueError as exc:
                outcomes.append({"outcome": "error", "filenames": [filename], "error": str(exc)})
                continue
            layout.field_mapping = clean
            db.add(layout)
            db.commit()
        if layout is None:
            if spec is None:
                outcomes.append(
                    {
                        "outcome": "error",
                        "filenames": [filename],
                        "error": "These columns are not mapped yet. Map them first; the layout is saved for this customer.",
                    }
                )
                continue
            try:
                clean = validate_field_mapping(columns, spec.get("field_mapping") or {}, variable_customer=cid is None)
            except ValueError as exc:
                outcomes.append({"outcome": "error", "filenames": [filename], "error": str(exc)})
                continue
            layout, _created = save_layout(
                db,
                source_id=source_id,
                name=str(spec.get("name") or "").strip() or f"{filename.rsplit('.', 1)[0]} layout",
                columns=columns,
                field_mapping=clean,
                report_structure_type=DEFAULT_STRUCTURE,
            )
            db.commit()
        if cid is None and report_week is None and "raw_period_ref" not in (layout.field_mapping or {}).values():
            # A file whose rows carry the customer needs its period from a column or the report week.
            outcomes.append({"outcome": "error", "filenames": [filename],
                             "error": "Map a period column or choose the report week."})
            continue
        placed.append((filename, raw, layout))

    for filename, raw, layout in placed:
        names = [filename]
        structure = layout.report_structure_type or DEFAULT_STRUCTURE
        try:
            if cid is None:
                validate_field_mapping(layout.headers + list(layout.field_mapping), layout.field_mapping, variable_customer=True)
            job = create_cst_batch_job_sync(
                db, customer_id=cid, source_id=source_id, tenant_id=tenant_id,
                filenames_and_bytes=[(filename, raw)], import_mode=import_mode,
                sales_only=sales_only, stock_only=stock_only, confirmed_year=confirmed_year,
                field_mapping=dict(layout.field_mapping), layout_ids=[int(layout.id)],
                report_structure_type=structure, process=process,
                file_period_stamps={filename: report_week.isoformat()} if report_week else None,
                sheet_name=sheet_name,
            )
        except Exception as exc:  # one failed group must not hide the others
            db.rollback()
            outcomes.append({"outcome": "error", "filenames": names, "error": str(exc)})
            continue
        meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
        outcomes.append(
            {
                "outcome": "created",
                "import_job_id": int(job.id),
                "status": job.status,
                "stage": job.stage,
                "filenames": names,
                "file_count": 1,
                "layouts": [{"id": int(layout.id), "name": layout.name}],
                "report_structure_type": structure,
                "cst_file_periods": meta.get("cst_file_periods"),
                "cst_year_required": meta.get("cst_year_required"),
            }
        )
    return outcomes
