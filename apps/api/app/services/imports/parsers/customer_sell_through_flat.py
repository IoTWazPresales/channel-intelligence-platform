# Plan (Phase 1a flat parser):
# - Pattern: shipment_evidence reads bytes + sheet scan; product_master uses read_tabular +
#   column mapping. This module is parser-only (ParseResult, no DB).
# - Header: score first 10 rows against template aliases + job field_mapping keys.
# - Columns: job field_mapping overrides template expected_columns aliases.
# - Period: column date → filename range → single date → week number → None + warning.
# - No retailer/customer names in code — aliases come from mapping/template only.

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd

from app.services.imports.cst_d1 import apply_listing_seed_fields
from app.services.imports.parsers.customer_sell_through_grain import year_for_week
from app.services.imports.parsers.customer_sell_through_measures import (
    apply_unit_total_derivation,
    apply_unit_total_derivation_many,
)
from app.utils.json_safe import to_jsonable

# Internal key for template aliases passed from pipeline handler (not a file column).
EXPECTED_COLUMNS_META_KEY = "__expected_columns__"

CANONICAL_FIELDS = (
    # Older layouts: one column that may hold any product identifier (resolved as before).
    "raw_product_token",
    # N-0111 (Warren 2026-10-19): one slot per identifier, stored separately and resolved in the
    # platform order Part number -> Barcode -> Sales model. Only ever read from an explicit mapping.
    "raw_part_number_token",
    "raw_barcode_token",
    "raw_sales_model_token",
    "raw_customer_token",
    "raw_location_token",
    "raw_period_ref",
    "units_sold",
    "unit_sell_price",
    "unit_promo_price",
    "unit_cost",
    "unit_mac",
    "reported_soh",
    "raw_article_token",
    "listing_external_id",
    "listing_marketplace",
    # Optional line totals — derived to/from unit fields via units_sold / reported_soh.
    "total_sell_amount",
    "total_cost_amount",
    "total_soh_value",
    # N-0110: optional pipeline columns, stored apart from on-hand.
    "in_transit_units",
    "on_order_units",
)

# The identifier slots. They have no alias fallback when a file is read: a file only carries a part
# number, barcode or sales model when the layout maps that column, so an older layout (one product
# column) reads exactly as before. Suggested header names for the mapping step are in
# ``cst_layouts.SLOT_SUGGESTIONS``.
IDENTIFIER_SLOT_FIELDS = ("raw_part_number_token", "raw_barcode_token", "raw_sales_model_token")
# Every column that names a product: the slots, the older single column, the customer's own code.
PRODUCT_IDENTIFIER_FIELDS = ("raw_product_token", *IDENTIFIER_SLOT_FIELDS, "raw_article_token")

# Built-in aliases for fields added after customer templates were seeded.
_DEFAULT_ALIASES: dict[str, tuple[str, ...]] = {
    "in_transit_units": ("in transit", "in_transit", "intransit", "in transit qty", "goods in transit"),
    "on_order_units": ("on order", "on_order", "open order", "open orders", "on order qty"),
    # A sale date column makes each row a day (N-0110). A column headed just "Date" is a
    # sale date too (Warren 2026-10-16); template and mapped columns still win over it.
    "raw_period_ref": ("sale date", "sales date", "transaction date", "date sold", "date"),
}

# Import-template / steward keys historically used synonyms; parsers resolve CANONICAL_FIELDS.
_TEMPLATE_KEY_TO_CANONICAL = {
    "product_identifier": "raw_product_token",
    "location_token": "raw_location_token",
    "period_ref": "raw_period_ref",
}

_PERIOD_RANGE_RE = re.compile(r"(\d{8})[_\-\s]+(\d{8})")
_PERIOD_SINGLE_RE = re.compile(r"(\d{8})")
_WEEK_RE = re.compile(r"week[\s_]*(\d{1,2})|w(\d{1,2})", re.IGNORECASE)
_ISO_WEEK_RE = re.compile(r"(\d{4})-W(\d{1,2})", re.IGNORECASE)
_WEEK_BAND_RE = re.compile(r"^(?P<measure>.+?)\s+(?P<band>\d{1,3}[./-]\d{4})$")


@dataclass
class ParseResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    period_start_date: date | None = None
    period_type: str = "weekly"
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    # N-0111 repair: source rows the parser could not stage, by reason (the job reports them).
    skipped_rows: dict[str, int] = field(default_factory=dict)


def _normalize_text(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    if s.startswith('="') and s.endswith('"'):
        s = s[2:-1].strip()
    elif s.startswith("='") and s.endswith("'"):
        s = s[2:-1].strip()
    else:
        while s and s[0] in ("=", "'", '"'):
            s = s[1:].lstrip()
        if s.endswith('"') and s.count('"') == 1:
            s = s[:-1].rstrip()
    s = s.strip()
    return s if s and s.lower() != "nan" else None


def _identifier_text(value: Any, *, barcode: bool = False) -> str | None:
    """An identifier cell as text: trimmed, Excel's trailing ``.0`` on a number dropped.

    A barcode also loses inner spaces (``4 711 081 …``), as the shipment evidence import does.
    """
    s = _normalize_text(value)
    if s is None:
        return None
    if barcode:
        s = re.sub(r"\s+", "", s)
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s or None


def _row_identifiers(
    series: pd.Series,
    col_map: dict[str, str | None],
    extra: dict[str, list[str]] | None = None,
) -> dict[str, str | None]:
    """Every product identifier one row carries, by target column (separate slots, never merged).

    A report may carry the same kind of identifier in more than one column (an EAN column and a UPC
    column, both mapped to Barcode): the first of them, in file order, that has a value is used.
    """

    def cell(canon: str, *, barcode: bool = False, plain: bool = False) -> str | None:
        for col in [col_map.get(canon), *((extra or {}).get(canon) or [])]:
            if not col:
                continue
            value = _normalize_text(series.get(col)) if plain else _identifier_text(series.get(col), barcode=barcode)
            if value is not None:
                return value
        return None

    return {
        "raw_product_token": _normalize_text(series.get(col_map["raw_product_token"]))
        if col_map.get("raw_product_token")
        else None,
        "raw_part_number_token": cell("raw_part_number_token"),
        "raw_barcode_token": cell("raw_barcode_token", barcode=True),
        "raw_sales_model_token": cell("raw_sales_model_token"),
        # The customer's own code keeps its former cleaning (no trailing ``.0`` rule).
        "raw_article_token": cell("raw_article_token", plain=True),
    }


def _extra_identifier_columns(columns: list[str], field_mapping: dict[str, str]) -> dict[str, list[str]]:
    """Other file columns mapped to the same identifier target, beyond the one ``col_map`` names.

    ``_resolve_source_columns`` keeps one column per target; this returns the rest (file order) so a
    row can fall back to them when the first is empty.
    """
    targets = set(IDENTIFIER_SLOT_FIELDS) | {"raw_article_token"}
    col_lower = {str(c).strip().lower(): str(c) for c in columns}
    mapped: dict[str, set[str]] = {}
    for src, canon in (field_mapping or {}).items():
        if src == EXPECTED_COLUMNS_META_KEY or canon not in targets:
            continue
        real = col_lower.get(str(src).strip().lower())
        if real is not None:
            mapped.setdefault(canon, set()).add(real)
    order = {str(c): i for i, c in enumerate(columns)}
    return {canon: sorted(cols, key=lambda c: order[c]) for canon, cols in mapped.items() if len(cols) > 1}


def _identifier_columns_mapped(col_map: dict[str, str | None]) -> bool:
    return any(col_map.get(c) for c in PRODUCT_IDENTIFIER_FIELDS)


def _row_names_a_product(col_map: dict[str, str | None], ids: dict[str, str | None]) -> bool:
    """A row can be staged when it carries an identifier.

    A layout with the older single product column and no identifier slot keeps its former rule: that
    column must be filled (a customer code alone does not stage a row).
    """
    slots_mapped = any(col_map.get(c) for c in IDENTIFIER_SLOT_FIELDS)
    if not slots_mapped and col_map.get("raw_product_token"):
        return ids["raw_product_token"] is not None
    return any(ids[c] is not None for c in PRODUCT_IDENTIFIER_FIELDS)


def _parse_decimal(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    s = _normalize_text(value)
    if not s:
        return None
    # ZA currency cells: "R  1 486.00", "R1,999.00"
    s = s.replace(",", "")
    s = re.sub(r"^[^\d\-]+", "", s)
    s = re.sub(r"\s+", "", s)
    if not s or s in {".", "-", "-."}:
        return None
    try:
        return float(Decimal(s))
    except (InvalidOperation, ValueError):
        return None


def _alias_folds(alias: str) -> set[str]:
    """Match 'Transaction Week' to alias 'transaction_week' (and the reverse)."""
    a = alias.strip().lower()
    if not a:
        return set()
    return {a, a.replace("_", " "), a.replace(" ", "_")}


def normalize_cst_expected_columns(expected_columns: dict[str, Any] | None) -> dict[str, Any]:
    """Map template synonym keys onto parser CANONICAL_FIELDS and merge aliases."""
    out: dict[str, Any] = {}
    for key, meta in (expected_columns or {}).items():
        if not isinstance(meta, dict):
            continue
        canon = _TEMPLATE_KEY_TO_CANONICAL.get(str(key), str(key))
        aliases: list[str] = []
        seen: set[str] = set()
        for a in meta.get("aliases") or []:
            if not isinstance(a, str) or not a.strip():
                continue
            low = a.strip().lower()
            if low in seen:
                continue
            aliases.append(a.strip())
            seen.add(low)
        if canon in out and isinstance(out[canon], dict):
            existing = list(out[canon].get("aliases") or [])
            for a in aliases:
                low = a.lower()
                if low not in {str(x).lower() for x in existing}:
                    existing.append(a)
            merged = dict(out[canon])
            merged["aliases"] = existing
            if meta.get("required"):
                merged["required"] = True
            out[canon] = merged
        else:
            out[canon] = {
                "aliases": aliases,
                "required": bool(meta.get("required", False)),
            }
    return out


def _aliases_for_canonical(
    canonical: str,
    field_mapping: dict[str, str],
    expected_columns: dict[str, Any],
) -> list[str]:
    """Ordered alias folds — first match wins when resolving source columns."""
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        for fold in _alias_folds(raw):
            if fold not in seen:
                ordered.append(fold)
                seen.add(fold)

    for src_col, tgt in field_mapping.items():
        if src_col == EXPECTED_COLUMNS_META_KEY:
            continue
        if tgt == canonical:
            _add(str(src_col))
    meta = expected_columns.get(canonical)
    if isinstance(meta, dict):
        for a in meta.get("aliases") or []:
            if isinstance(a, str) and a.strip():
                _add(a)
    for a in _DEFAULT_ALIASES.get(canonical, ()):
        _add(a)
    _add(canonical)
    return ordered


def _build_alias_index(
    field_mapping: dict[str, str],
    expected_columns: dict[str, Any],
) -> dict[str, set[str]]:
    expected = normalize_cst_expected_columns(expected_columns)
    return {
        c: set(_aliases_for_canonical(c, field_mapping, expected))
        for c in CANONICAL_FIELDS
    }


# Identity canons outweigh repeated measure hits (Game 2026 week band = 6× "Sales U TY").
_HEADER_IDENTITY_CANONS = frozenset(
    {
        "raw_product_token",
        "raw_part_number_token",
        "raw_barcode_token",
        "raw_sales_model_token",
        "raw_location_token",
        "raw_article_token",
        "listing_external_id",
    }
)


def _score_header_row(row_values: list[Any], alias_index: dict[str, set[str]]) -> int:
    """Score by distinct canonical coverage — not per-cell hits.

    Repeated measure labels (``Sales U TY`` × N) must not beat a dimension row
    that only hits Article + Site once each.
    """
    hit_canons: set[str] = set()
    for cell in row_values:
        norm = _normalize_text(cell)
        if not norm:
            continue
        key = norm.lower()
        for canon, aliases in alias_index.items():
            if key in aliases:
                hit_canons.add(canon)
                break
    score = len(hit_canons)
    for canon in hit_canons:
        if canon in _HEADER_IDENTITY_CANONS:
            score += 2
    return score


def _detect_header_row(df_raw: pd.DataFrame, alias_index: dict[str, set[str]]) -> int | None:
    best_row: int | None = None
    best_score = 0
    limit = min(10, len(df_raw))
    for i in range(limit):
        row = df_raw.iloc[i].tolist()
        score = _score_header_row(row, alias_index)
        if score > best_score:
            best_score = score
            best_row = i
    if best_row is None or best_score < 2:
        return None
    return best_row


def _read_workbook_sheets(
    file_bytes: bytes, filename: str, *, max_rows: int | None = None, sheet_name: str | None = None
) -> list[tuple[str, pd.DataFrame]]:
    """Every sheet as a raw grid (no header), through the shared workbook reader (D-069).

    The parse reads whole sheets (``max_rows=None``). Header sniffing passes ``max_rows``: header
    detection looks at the first ten rows only.
    """
    from app.services.imports.workbook_reader import read_sheets

    return read_sheets(file_bytes, filename, max_rows=max_rows, sheet_name=sheet_name)


# Currency / UOM stubs that sit under measure labels in SAP dual-header exports.
_WEAK_HEADER_RE = re.compile(
    r"^(zar|usd|eur|gbp|r|\$|%|ea|each|uom|pc|pcs|unit)$",
    re.IGNORECASE,
)
# Period-band titles / week codes — not measure names; never promote into blank/weak cells.
_PERIOD_BAND_RE = re.compile(
    r"^(fiscal week|calendar day|calendar week|\d{3}\.\d{4}|\d{4}-w\d{1,2})$",
    re.IGNORECASE,
)


def _is_period_band_label(text: str | None) -> bool:
    if not text:
        return False
    return bool(_PERIOD_BAND_RE.match(text.strip()))


def _merge_dual_header_labels(raw_df: pd.DataFrame, header_row: int) -> list[str]:
    """Fill blank/weak header cells from prior rows (Game WEEK dual-/triple-header).

    Curr wins when it is a real label. Immediate prior wins for blanks.
    Any prior row may replace a weak currency/UOM stub (``ZAR``, ``EA``) with a
    measure label (``Sales R TY`` / ``Sales U TY``) — never a period-band title.

    Duplicate measure names are disambiguated from higher period-band rows
    (e.g. Fiscal Week codes ``027.2026``); the rightmost duplicate keeps the
    bare measure label so existing field_mapping aliases still resolve.
    """
    curr = [_normalize_text(c) for c in raw_df.iloc[header_row].tolist()]
    width = len(curr)
    prior_rows: list[list[str | None]] = []
    for r in range(header_row - 1, -1, -1):
        prior_rows.append([_normalize_text(c) for c in raw_df.iloc[r].tolist()])
    immediate = prior_rows[0] if prior_rows else []
    out: list[str] = []
    for i in range(width):
        c = curr[i] if i < len(curr) else None
        priors_at_i = [(row[i] if i < len(row) else None) for row in prior_rows]
        imm = immediate[i] if i < len(immediate) else None
        chosen: str | None = None
        if c and not _WEAK_HEADER_RE.match(c):
            chosen = c
        elif c and _WEAK_HEADER_RE.match(c):
            for p in priors_at_i:
                if not p or _WEAK_HEADER_RE.match(p) or _is_period_band_label(p):
                    continue
                chosen = p
                break
            if chosen is None:
                chosen = c
        else:
            # Blank: only the immediate prior (avoids pulling Fiscal Week into desc cols).
            if imm and not _is_period_band_label(imm):
                chosen = imm
        out.append(chosen or f"col_{i}")

    return _disambiguate_duplicate_headers(out, prior_rows)


def _disambiguate_duplicate_headers(
    headers: list[str],
    prior_rows: list[list[str | None]],
) -> list[str]:
    """Make duplicate labels unique using period-band values; bare name stays on last hit."""
    counts: dict[str, int] = {}
    for h in headers:
        counts[h] = counts.get(h, 0) + 1
    dup_names = {h for h, n in counts.items() if n > 1 and not h.startswith("col_")}
    if not dup_names:
        return headers

    last_index: dict[str, int] = {}
    for i, h in enumerate(headers):
        if h in dup_names:
            last_index[h] = i

    out = list(headers)
    for i, h in enumerate(headers):
        if h not in dup_names:
            continue
        if last_index.get(h) == i:
            continue  # keep bare measure label on rightmost week column
        band: str | None = None
        for row in prior_rows:
            if i >= len(row):
                continue
            cell = row[i]
            if not cell or cell.lower() == h.lower():
                continue
            if _WEAK_HEADER_RE.match(cell):
                continue
            band = cell
            break
        if band:
            out[i] = f"{h} {band}"
        else:
            out[i] = f"{h}__{i}"
    return out


def _apply_feed_row_filters(df: pd.DataFrame, feed_profile: dict[str, Any] | None) -> pd.DataFrame:
    """Optional equality filters from feed_profile.row_filters: [{column, equals}, ...]."""
    if df is None or df.empty or not isinstance(feed_profile, dict):
        return df
    filters = feed_profile.get("row_filters")
    if not isinstance(filters, list) or not filters:
        return df
    out = df
    col_lower = {str(c).strip().lower(): str(c) for c in out.columns}
    for spec in filters:
        if not isinstance(spec, dict):
            continue
        col_name = spec.get("column")
        equals = spec.get("equals")
        if not col_name or equals is None:
            continue
        src = col_lower.get(str(col_name).strip().lower())
        if src is None:
            continue
        want = str(equals).strip().lower()
        mask = out[src].map(lambda v: (_normalize_text(v) or "").lower() == want)
        out = out.loc[mask].reset_index(drop=True)
    return out


def _select_sheet_with_header(
    file_bytes: bytes,
    filename: str,
    alias_index: dict[str, set[str]],
    *,
    feed_profile: dict[str, Any] | None = None,
    preferred_sheet_names: list[str] | None = None,
    max_rows: int | None = None,
    sheets: list[tuple[str, pd.DataFrame]] | None = None,
) -> tuple[pd.DataFrame, int] | tuple[None, None]:
    if sheets is None:
        sheets = _read_workbook_sheets(file_bytes, filename, max_rows=max_rows,
                                      sheet_name=(feed_profile or {}).get("selected_sheet"))
    prefer = {str(n).strip().lower() for n in (preferred_sheet_names or []) if n}
    ordered = sheets
    if prefer:
        ordered = sorted(
            sheets,
            key=lambda pair: (0 if str(pair[0]).strip().lower() in prefer else 1, str(pair[0])),
        )
    dual = bool(isinstance(feed_profile, dict) and feed_profile.get("dual_header_merge"))
    for _name, raw_df in ordered:
        if raw_df is None or raw_df.empty:
            continue
        header_row = _detect_header_row(raw_df, alias_index)
        if header_row is not None:
            if dual:
                headers = _merge_dual_header_labels(raw_df, header_row)
            else:
                headers = [_normalize_text(c) or f"col_{i}" for i, c in enumerate(raw_df.iloc[header_row].tolist())]
            body = raw_df.iloc[header_row + 1 :].copy()
            body.columns = headers
            body = body.reset_index(drop=True)
            body = _apply_feed_row_filters(body, feed_profile)
            return body, header_row + 2
    return None, None


def _resolve_source_columns(
    columns: list[str],
    field_mapping: dict[str, str],
    expected_columns: dict[str, Any],
) -> dict[str, str | None]:
    """Map canonical field -> source column name in the dataframe."""
    expected = normalize_cst_expected_columns(expected_columns)
    col_lower = {str(c).strip().lower(): str(c) for c in columns}
    resolved: dict[str, str | None] = {c: None for c in CANONICAL_FIELDS}

    file_order = {str(c).strip().lower(): i for i, c in enumerate(columns)}
    for src, canon in field_mapping.items():
        if src == EXPECTED_COLUMNS_META_KEY:
            continue
        key = src.strip().lower()
        if canon in resolved and key in col_lower:
            current = resolved[canon]
            # Several headers may map to one identifier (EAN and UPC -> Barcode): keep the first in
            # file order (the others are read as fallbacks). Any other target keeps the former rule.
            if (
                canon in IDENTIFIER_SLOT_FIELDS
                and current is not None
                and file_order[key] > file_order[str(current).strip().lower()]
            ):
                continue
            resolved[canon] = col_lower[key]

    # N-0111: once a layout names a part number, barcode or sales model column, it names the
    # product columns itself; the older single-column alias guess must not pick a second copy.
    slots_mapped = any(resolved[c] is not None for c in IDENTIFIER_SLOT_FIELDS)
    for canon in CANONICAL_FIELDS:
        if resolved[canon] is not None:
            continue
        if canon in IDENTIFIER_SLOT_FIELDS or (canon == "raw_product_token" and slots_mapped):
            continue
        for alias in _aliases_for_canonical(canon, field_mapping, expected):
            if alias in col_lower:
                resolved[canon] = col_lower[alias]
                break
    return resolved


def _first_matching_column(col_lower: dict[str, str], alias_names: list[str]) -> str | None:
    for name in alias_names:
        for fold in _alias_folds(name):
            if fold in col_lower:
                return col_lower[fold]
    return None


# What a companion sheet can fill, by row field: the feed profile's list for it (its key), and any
# header the layout maps to the field. There are no built-in header names (Warren 2026-12-04).
_COMPANION_FIELDS: tuple[tuple[str, str], ...] = (
    ("unit_cost", "soh_cost_columns"),
    ("unit_sell_price", "soh_sell_price_columns"),
    ("unit_promo_price", ""),
    ("unit_mac", ""),
    ("reported_soh", "soh_qty_columns"),
    ("total_sell_amount", "soh_sell_total_columns"),
    ("total_soh_value", "soh_cost_total_columns"),
)
# Row identifiers a companion sheet joins on, in order.
_COMPANION_ROW_KEYS = (
    "raw_product_token",
    "raw_barcode_token",
    "raw_part_number_token",
    "raw_sales_model_token",
    "raw_article_token",
)


def _profile_names(feed_profile: dict[str, Any], key: str) -> list[str]:
    if not key:
        return []
    raw = feed_profile.get(key)
    return [str(n) for n in raw if n] if isinstance(raw, list) else []


def _mapped_headers(field_mapping: dict[str, Any] | None, targets: set[str]) -> list[str]:
    return [
        str(h)
        for h, t in (field_mapping or {}).items()
        if h != EXPECTED_COLUMNS_META_KEY and isinstance(t, str) and t in targets
    ]


def enrich_flat_rows_from_companion_soh(
    file_bytes: bytes,
    filename: str,
    rows: list[dict[str, Any]],
    feed_profile: dict[str, Any] | None,
    warnings: list[str],
    field_mapping: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fill missing price / cost / on-hand from a companion sheet named in the feed profile.

    WEEK workbooks carry qty on the sales sheet and prices / on-hand on another sheet
    (``feed_profile.soh_sheet_names``). Its columns come from the customer's configuration only:
    the feed profile's lists (``soh_join_columns``, ``soh_cost_columns``, ...) and the headers the
    layout maps to each field. The join column defaults to the layout's identifier headers.
    """
    if not rows or not isinstance(feed_profile, dict):
        return rows
    soh_names = {
        str(n).strip().lower()
        for n in (feed_profile.get("soh_sheet_names") or [])
        if isinstance(n, str) and n.strip()
    }
    if not soh_names:
        return rows

    join_names = _profile_names(feed_profile, "soh_join_columns") or _mapped_headers(
        field_mapping, set(_COMPANION_ROW_KEYS)
    )
    field_names: dict[str, list[str]] = {
        fld: list(dict.fromkeys(_profile_names(feed_profile, key) + _mapped_headers(field_mapping, {fld})))
        for fld, key in _COMPANION_FIELDS
    }
    if not join_names:
        warnings.append("Companion SOH enrichment skipped: no join column configured or mapped")
        return rows
    dual = bool(feed_profile.get("dual_header_merge"))

    soh_body: pd.DataFrame | None = None
    try:
        sheets = _read_workbook_sheets(file_bytes, filename)
    except ValueError:
        warnings.append("Companion SOH enrichment skipped: unsupported workbook type")
        return rows

    for name, raw_df in sheets:
        if raw_df is None or raw_df.empty:
            continue
        if str(name).strip().lower() not in soh_names:
            continue
        # Prefer a header that includes the join column; fall back to row 0.
        header_idx = 0
        for i in range(min(5, len(raw_df))):
            cells = [_normalize_text(c) or "" for c in raw_df.iloc[i].tolist()]
            lowers = {c.lower() for c in cells if c}
            if any(fold in lowers for jn in join_names for fold in _alias_folds(jn)):
                header_idx = i
                break
        if dual:
            headers = _merge_dual_header_labels(raw_df, header_idx)
        else:
            headers = [_normalize_text(c) or f"col_{i}" for i, c in enumerate(raw_df.iloc[header_idx].tolist())]
        body = raw_df.iloc[header_idx + 1 :].copy()
        body.columns = headers
        soh_body = body.reset_index(drop=True)
        break

    if soh_body is None or soh_body.empty:
        warnings.append("Companion SOH sheet not found for price enrichment")
        return rows

    col_lower = {str(c).strip().lower(): str(c) for c in soh_body.columns}
    join_col = _first_matching_column(col_lower, join_names)
    if join_col is None:
        warnings.append("Companion SOH enrichment skipped: join column not found")
        return rows
    cols = {fld: _first_matching_column(col_lower, names) if names else None for fld, names in field_names.items()}

    by_token: dict[str, dict[str, float | None]] = {}
    for pos in range(len(soh_body)):
        series = soh_body.iloc[pos]
        tok = _normalize_text(series.get(join_col))
        if not tok:
            continue
        key = tok.strip().lower()
        if key in by_token:
            continue
        by_token[key] = {fld: (_parse_decimal(series.get(col)) if col else None) for fld, col in cols.items()}

    if not by_token:
        warnings.append("Companion SOH enrichment found no join keys")
        return rows

    filled = 0
    for row in rows:
        hit = None
        for slot in _COMPANION_ROW_KEYS:
            tok = _normalize_text(row.get(slot))
            if tok:
                hit = by_token.get(tok.strip().lower())
                if hit:
                    break
        if not hit:
            continue
        changed = False
        for fld, value in hit.items():
            if value is not None and row.get(fld) is None:
                row[fld] = value
                changed = True
        if changed:
            filled += 1

    if filled:
        warnings.append(f"Companion SOH enriched {filled} sales row(s) with price/SOH")
    else:
        warnings.append("Companion SOH present but no sales rows matched on join key")
    return rows


def _monday_of_week(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _parse_date_value(value: Any) -> date | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return _monday_of_week(value.date())
    if isinstance(value, date):
        return _monday_of_week(value)
    s = _normalize_text(value)
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y%m%d"):
        try:
            return _monday_of_week(datetime.strptime(s[:10], fmt).date())
        except ValueError:
            continue
    try:
        parsed = pd.to_datetime(s, errors="coerce")
        if pd.isna(parsed):
            return None
        return _monday_of_week(parsed.date())
    except Exception:
        return None


def _parse_yyyymmdd(s: str) -> date | None:
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


def _extract_period(
    *,
    filename: str,
    period_col: str | None,
    df: pd.DataFrame,
    warnings: list[str],
) -> date | None:
    if period_col and period_col in df.columns:
        for val in df[period_col].tolist():
            d = _parse_date_value(val)
            if d is not None:
                return d

    base = filename or ""
    m_range = _PERIOD_RANGE_RE.search(base)
    if m_range:
        d0 = _parse_yyyymmdd(m_range.group(1))
        if d0 is not None:
            return d0

    singles = _PERIOD_SINGLE_RE.findall(base)
    if len(singles) == 1:
        d = _parse_yyyymmdd(singles[0])
        if d is not None:
            return _monday_of_week(d)

    m_week = _WEEK_RE.search(base)
    if m_week:
        week_no = int(m_week.group(1) or m_week.group(2))
        year = year_for_week(week_no)
        try:
            return date.fromisocalendar(year, week_no, 1)
        except ValueError:
            pass

    if period_col and period_col in df.columns:
        for val in df[period_col].tolist():
            text = _normalize_text(val)
            if not text:
                continue
            m_iso = _ISO_WEEK_RE.search(text)
            if m_iso:
                try:
                    return date.fromisocalendar(int(m_iso.group(1)), int(m_iso.group(2)), 1)
                except ValueError:
                    pass
            m = _WEEK_RE.search(text)
            if m:
                week_no = int(m.group(1) or m.group(2))
                try:
                    return date.fromisocalendar(year_for_week(week_no), week_no, 1)
                except ValueError:
                    pass

    warnings.append("Period could not be extracted from file or filename — manual entry required")
    return None


def _file_period_fields(
    filename: str,
    *,
    week_calendar: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Grain fields the file name states (N-0110), or None.

    A dated range: one day -> day; a whole calendar month -> month; otherwise a week
    that starts on the first date. A single date -> the week it falls in, with no
    week start unless the customer's calendar is known.
    """
    from app.services.imports.parsers.customer_sell_through_grain import (
        day_fields,
        fields_from_token,
        month_fields,
        period_end,
        stated_week_fields,
        week_fields,
    )

    base = filename or ""
    m_range = _PERIOD_RANGE_RE.search(base)
    if m_range:
        d0 = _parse_yyyymmdd(m_range.group(1))
        d1 = _parse_yyyymmdd(m_range.group(2))
        if d0 is not None and d1 is not None and d1 >= d0:
            if d0 == d1:
                return day_fields(d0)
            if d0.day == 1 and d1 == period_end(d0, "month"):
                return month_fields(d0.year, d0.month)
            return stated_week_fields(d0)
    singles = _PERIOD_SINGLE_RE.findall(base)
    if len(singles) == 1:
        d = _parse_yyyymmdd(singles[0])
        if d is not None:
            iso = d.isocalendar()
            return week_fields(iso[0], iso[1], week_calendar=week_calendar)
    m_iso = _ISO_WEEK_RE.search(base)
    if m_iso:
        return fields_from_token(f"{m_iso.group(1)}-W{m_iso.group(2)}")
    return None


def _row_dict(series: pd.Series) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in series.items():
        out[str(k)] = to_jsonable(v)
    return out


def parse_flat_report(
    file_bytes: bytes,
    filename: str,
    field_mapping: dict,
    job_id: int,
    *,
    feed_profile: dict[str, Any] | None = None,
) -> ParseResult:
    """Parse a single-sheet flat sell-through file into staging-ready row dicts."""
    fm = dict(field_mapping or {})
    expected_columns = fm.pop(EXPECTED_COLUMNS_META_KEY, None)
    if not isinstance(expected_columns, dict):
        expected_columns = {}
    expected_columns = normalize_cst_expected_columns(expected_columns)

    alias_index = _build_alias_index(fm, expected_columns)
    prefer_sheets = None
    if isinstance(feed_profile, dict):
        raw_pref = feed_profile.get("sales_sheet_names") or feed_profile.get("preferred_sheet_names")
        if isinstance(raw_pref, list):
            prefer_sheets = [str(x) for x in raw_pref if x]
    try:
        df, first_data_row = _select_sheet_with_header(
            file_bytes,
            filename,
            alias_index,
            feed_profile=feed_profile,
            preferred_sheet_names=prefer_sheets,
        )
    except ValueError as exc:
        return ParseResult(error=str(exc))

    if df is None:
        return ParseResult(error="Could not detect header row")

    col_map = _resolve_source_columns(list(df.columns), fm, expected_columns)
    identifier_extra = _extra_identifier_columns(list(df.columns), fm)
    available = [str(c) for c in df.columns]

    if not _identifier_columns_mapped(col_map):
        return ParseResult(
            error=f"Required field product identifier could not be mapped. Available columns: {available}"
        )

    warnings: list[str] = []
    period_start = _extract_period(
        filename=filename,
        period_col=col_map["raw_period_ref"],
        df=df,
        warnings=warnings,
    )
    from app.services.imports.parsers.customer_sell_through_grain import (
        fields_from_token,
        week_calendar_from_feed_profile,
    )

    week_calendar = week_calendar_from_feed_profile(feed_profile)
    file_fields = _file_period_fields(filename, week_calendar=week_calendar)
    year_hint = (file_fields or {}).get("period_year") or (period_start.year if period_start else None)

    units_aliases = list(_aliases_for_canonical("units_sold", fm, expected_columns))
    # Include mapped source header so dual-header bare measure always matches.
    if col_map.get("units_sold"):
        units_aliases.append(str(col_map["units_sold"]))
    # Lazy import: period ↔ flat share helpers; avoid circular import at module load.
    from app.services.imports.parsers.customer_sell_through_period import (
        detect_wide_week_unit_columns,
    )

    week_unit_cols = detect_wide_week_unit_columns(
        available,
        units_aliases=units_aliases,
        focus_period=period_start,
    )
    if len(week_unit_cols) >= 2:
        return _parse_flat_wide_week_unpivot(
            df,
            first_data_row=first_data_row,
            col_map=col_map,
            week_unit_cols=week_unit_cols,
            job_id=job_id,
            feed_profile=feed_profile,
            warnings=warnings,
            file_bytes=file_bytes,
            filename=filename,
            week_calendar=week_calendar,
            file_fields=file_fields,
            identifier_extra=identifier_extra,
            field_mapping=fm,
        )

    # N-0111: a stock-only file (on-hand, no units column) parses; its rows carry no units and
    # never wipe sales. The handler loads it only when the upload is marked Stock only.
    stock_only_file = col_map["units_sold"] is None and col_map["reported_soh"] is not None
    if col_map["units_sold"] is None and not stock_only_file:
        return ParseResult(
            error=f"Required field units_sold could not be mapped. Available columns: {available}",
            warnings=warnings,
        )

    rows: list[dict[str, Any]] = []
    skipped = 0
    skipped_no_product = 0
    skipped_no_units = 0
    period_warnings: list[str] = []
    for pos in range(len(df)):
        series = df.iloc[pos]
        source_row_number = first_data_row + pos
        units = _parse_decimal(series.get(col_map["units_sold"])) if col_map["units_sold"] else None
        ids = _row_identifiers(series, col_map, identifier_extra)
        product_tok = ids["raw_product_token"]
        names_product = _row_names_a_product(col_map, ids)
        if stock_only_file:
            if not names_product or _parse_decimal(series.get(col_map["reported_soh"])) is None:
                skipped += 1
                continue
        elif not names_product or (units is None and not carries_stock(series, col_map)):
            skipped += 1
            # Say which one was missing, so a mapped column that is empty in the file is visible.
            if not names_product:
                skipped_no_product += 1
            else:
                skipped_no_units += 1
            continue

        # N-0110: a sale date stays a day; a week number and year stay a week; a month a month.
        period_ref = None
        row_fields: dict[str, Any] | None = None
        if col_map["raw_period_ref"]:
            period_cell = series.get(col_map["raw_period_ref"])
            period_ref = _normalize_text(period_cell)
            row_fields = fields_from_token(
                period_ref if isinstance(period_cell, str) else period_cell,
                header=col_map["raw_period_ref"],
                week_calendar=week_calendar,
                year_hint=year_hint,
                warnings=period_warnings,
            )
        if row_fields is None and file_fields is not None:
            row_fields = dict(file_fields)
        eff_period = row_fields["period_start_date"] if row_fields else period_start

        loc_tok = None
        if col_map["raw_location_token"]:
            loc_tok = _normalize_text(series.get(col_map["raw_location_token"]))

        row = {
            "import_job_id": int(job_id),
            "source_row_number": int(source_row_number),
            "raw_row_payload": _row_dict(series),
            "raw_customer_token": _normalize_text(series.get(col_map["raw_customer_token"])) if col_map.get("raw_customer_token") else None,
            "raw_location_token": loc_tok,
            "site_label": loc_tok,
            "raw_product_token": product_tok,
            "raw_part_number_token": ids["raw_part_number_token"],
            "raw_barcode_token": ids["raw_barcode_token"],
            "raw_sales_model_token": ids["raw_sales_model_token"],
            "raw_period_ref": period_ref,
            "period_start_date": eff_period,
            "period_type": (row_fields or {}).get("period_type", "weekly"),
            "period_grain": (row_fields or {}).get("period_grain"),
            "period_week": (row_fields or {}).get("period_week"),
            "period_year": (row_fields or {}).get("period_year"),
            "week_start_date": (row_fields or {}).get("week_start_date"),
            "units_sold": units,
            "raw_mtd_units": None,
            "is_mtd_estimate": False,
            "unit_sell_price": _parse_decimal(series.get(col_map["unit_sell_price"]))
            if col_map["unit_sell_price"]
            else None,
            "unit_promo_price": _parse_decimal(series.get(col_map["unit_promo_price"]))
            if col_map.get("unit_promo_price")
            else None,
            "unit_cost": _parse_decimal(series.get(col_map["unit_cost"])) if col_map["unit_cost"] else None,
            "unit_mac": _parse_decimal(series.get(col_map["unit_mac"])) if col_map.get("unit_mac") else None,
            "reported_soh": _parse_decimal(series.get(col_map["reported_soh"]))
            if col_map["reported_soh"]
            else None,
            "total_sell_amount": _parse_decimal(series.get(col_map["total_sell_amount"]))
            if col_map.get("total_sell_amount")
            else None,
            "total_cost_amount": _parse_decimal(series.get(col_map["total_cost_amount"]))
            if col_map.get("total_cost_amount")
            else None,
            "total_soh_value": _parse_decimal(series.get(col_map["total_soh_value"]))
            if col_map.get("total_soh_value")
            else None,
            "in_transit_units": _parse_decimal(series.get(col_map["in_transit_units"]))
            if col_map.get("in_transit_units")
            else None,
            "on_order_units": _parse_decimal(series.get(col_map["on_order_units"]))
            if col_map.get("on_order_units")
            else None,
            "raw_article_token": _normalize_text(series.get(col_map["raw_article_token"]))
            if col_map.get("raw_article_token")
            else None,
            "listing_external_id": _normalize_text(series.get(col_map["listing_external_id"]))
            if col_map.get("listing_external_id")
            else None,
            "listing_marketplace": _normalize_text(series.get(col_map["listing_marketplace"]))
            if col_map.get("listing_marketplace")
            else None,
            "resolution_status": "pending",
        }
        apply_listing_seed_fields(row, feed_profile)
        rows.append(row)

    # N-0111: a file running from week 52 into week 1 rolls the year forward (no manual split).
    from app.services.imports.parsers.customer_sell_through_grain import roll_bare_week_years

    rows = roll_bare_week_years(rows, year_hint=year_hint, week_calendar=week_calendar)

    skipped_rows: dict[str, int] = {}
    if skipped and stock_only_file:
        warnings.append(f"Skipped {skipped} row(s) with missing product token or on-hand")
        skipped_rows["missing_product_or_on_hand"] = skipped
    elif skipped:
        if skipped_no_product:
            warnings.append(f"Skipped {skipped_no_product} row(s) with no product identifier")
            skipped_rows["missing_product"] = skipped_no_product
        if skipped_no_units:
            units_col = col_map["units_sold"]
            if rows or skipped_no_product:
                warnings.append(f"Skipped {skipped_no_units} row(s) with no number in {units_col} and no stock")
            skipped_rows["missing_units"] = skipped_no_units
    without_units = sum(1 for r in rows if r["units_sold"] is None)
    if not stock_only_file and without_units == len(rows) and not skipped_no_product and (rows or skipped_no_units):
        warnings.append(
            f"The column mapped to Units sold ({col_map['units_sold']}) has no number in any row; "
            "check the mapping (another column may hold the units)"
        )
    elif not stock_only_file and without_units:
        warnings.append(f"Kept {without_units} row(s) with stock and no units; their units are not reported")
    warnings.extend(dict.fromkeys(period_warnings))

    rows = enrich_flat_rows_from_companion_soh(
        file_bytes,
        filename,
        rows,
        feed_profile,
        warnings,
        fm,
    )
    # After companion SOH may attach totals/MAC — derive unit↔total once.
    rows = apply_unit_total_derivation_many(rows)

    return ParseResult(
        rows=rows,
        period_start_date=period_start,
        period_type="weekly",
        warnings=warnings,
        error=None,
        skipped_rows=skipped_rows,
    )


STOCK_FIGURES = ("reported_soh", "in_transit_units", "on_order_units")


def carries_stock(series: Any, col_map: dict[str, str | None]) -> bool:
    """The row gives a stock figure (a reported 0 is one). Such a row is kept without units too."""
    return any(col_map.get(f) and _parse_decimal(series.get(col_map[f])) is not None for f in STOCK_FIGURES)


def week_units(units: float | None, *, holds_stock: bool) -> tuple[bool, float | None]:
    """(keep this week's row, its units) for a report with one column per week.

    A week without units above 0 is left out, except the week the row's stock is from: there an
    empty cell is "not reported" and a 0 is a reported 0.
    """
    if units is not None and units > 0:
        return True, units
    return holds_stock, 0.0 if units == 0 else None


def _parse_flat_wide_week_unpivot(
    df: pd.DataFrame,
    *,
    first_data_row: int,
    col_map: dict[str, str | None],
    week_unit_cols: list[tuple[str, date, str]],
    job_id: int,
    feed_profile: dict[str, Any] | None,
    warnings: list[str],
    file_bytes: bytes,
    filename: str,
    week_calendar: dict[str, Any] | None = None,
    file_fields: dict[str, Any] | None = None,
    identifier_extra: dict[str, list[str]] | None = None,
    field_mapping: dict[str, Any] | None = None,
) -> ParseResult:
    """Emit one staging row per product×week when dual-header exposes multiple unit weeks."""
    from app.services.imports.parsers.customer_sell_through_grain import fields_from_token

    # N-0110: a band such as ``027.2026`` is week 27 of 2026; its start is known only
    # from the customer's calendar. The bare focus column takes the file-name period.
    fields_by_col: dict[str, dict[str, Any] | None] = {}
    for col_name, period_date, _ptype in week_unit_cols:
        m_band = _WEEK_BAND_RE.match(str(col_name))
        fields = fields_from_token(m_band.group("band"), week_calendar=week_calendar) if m_band else None
        if fields is None and file_fields is not None and file_fields.get("period_start_date") == period_date:
            fields = dict(file_fields)
        fields_by_col[col_name] = fields
    latest_period = max((p for _, p, _ in week_unit_cols), default=None)
    rows: list[dict[str, Any]] = []
    skipped_products = 0

    for pos in range(len(df)):
        series = df.iloc[pos]
        source_row_number = first_data_row + pos
        ids = _row_identifiers(series, col_map, identifier_extra)
        product_tok = ids["raw_product_token"]
        if not _row_names_a_product(col_map, ids):
            skipped_products += 1
            continue

        loc_tok = None
        if col_map["raw_location_token"]:
            loc_tok = _normalize_text(series.get(col_map["raw_location_token"]))

        unit_cost = _parse_decimal(series.get(col_map["unit_cost"])) if col_map["unit_cost"] else None
        unit_mac = _parse_decimal(series.get(col_map["unit_mac"])) if col_map.get("unit_mac") else None
        unit_sell = (
            _parse_decimal(series.get(col_map["unit_sell_price"])) if col_map["unit_sell_price"] else None
        )
        unit_promo = (
            _parse_decimal(series.get(col_map["unit_promo_price"])) if col_map.get("unit_promo_price") else None
        )
        soh_val = _parse_decimal(series.get(col_map["reported_soh"])) if col_map["reported_soh"] else None
        total_sell = (
            _parse_decimal(series.get(col_map["total_sell_amount"]))
            if col_map.get("total_sell_amount")
            else None
        )
        total_cost = (
            _parse_decimal(series.get(col_map["total_cost_amount"]))
            if col_map.get("total_cost_amount")
            else None
        )
        total_soh = (
            _parse_decimal(series.get(col_map["total_soh_value"])) if col_map.get("total_soh_value") else None
        )
        in_transit = (
            _parse_decimal(series.get(col_map["in_transit_units"])) if col_map.get("in_transit_units") else None
        )
        on_order = (
            _parse_decimal(series.get(col_map["on_order_units"])) if col_map.get("on_order_units") else None
        )
        article_tok = (
            _normalize_text(series.get(col_map["raw_article_token"]))
            if col_map.get("raw_article_token")
            else None
        )
        listing_ext_id = (
            _normalize_text(series.get(col_map["listing_external_id"]))
            if col_map.get("listing_external_id")
            else None
        )
        listing_mkt = (
            _normalize_text(series.get(col_map["listing_marketplace"]))
            if col_map.get("listing_marketplace")
            else None
        )

        emitted = 0
        has_stock = carries_stock(series, col_map)
        for col_name, period_date, period_type in week_unit_cols:
            is_latest = bool(latest_period and period_date == latest_period)
            keep, units = week_units(_parse_decimal(series.get(col_name)), holds_stock=is_latest and has_stock)
            if not keep:
                continue
            reported_soh = soh_val if is_latest else None
            col_fields = fields_by_col.get(col_name) or {}
            row = {
                "import_job_id": int(job_id),
                "source_row_number": int(source_row_number),
                "raw_row_payload": _row_dict(series),
                "raw_customer_token": _normalize_text(series.get(col_map["raw_customer_token"])) if col_map.get("raw_customer_token") else None,
                "raw_location_token": loc_tok,
                "site_label": loc_tok,
                "raw_product_token": product_tok,
                "raw_part_number_token": ids["raw_part_number_token"],
                "raw_barcode_token": ids["raw_barcode_token"],
                "raw_sales_model_token": ids["raw_sales_model_token"],
                "raw_period_ref": str(col_name),
                "period_start_date": col_fields.get("period_start_date", period_date),
                "period_type": col_fields.get("period_type", period_type),
                "period_grain": col_fields.get("period_grain"),
                "period_week": col_fields.get("period_week"),
                "period_year": col_fields.get("period_year"),
                "week_start_date": col_fields.get("week_start_date"),
                "units_sold": units,
                "raw_mtd_units": None,
                "is_mtd_estimate": False,
                "unit_sell_price": unit_sell,
                "unit_promo_price": unit_promo,
                "unit_cost": unit_cost,
                "unit_mac": unit_mac,
                "reported_soh": reported_soh,
                "total_sell_amount": total_sell,
                "total_cost_amount": total_cost,
                "total_soh_value": total_soh if reported_soh is not None else None,
                # Stock-side columns describe the latest week only, like on-hand.
                "in_transit_units": in_transit if is_latest else None,
                "on_order_units": on_order if is_latest else None,
                "raw_article_token": article_tok,
                "listing_external_id": listing_ext_id,
                "listing_marketplace": listing_mkt,
                "resolution_status": "pending",
            }
            apply_listing_seed_fields(row, feed_profile)
            rows.append(apply_unit_total_derivation(row))
            emitted += 1
        if emitted == 0:
            skipped_products += 1

    if skipped_products:
        warnings.append(
            f"Skipped {skipped_products} row(s) with missing product token, or no positive week units and no stock"
        )
    warnings.append(f"Wide-week unpivot: {len(week_unit_cols)} unit week column(s)")

    rows = enrich_flat_rows_from_companion_soh(
        file_bytes,
        filename,
        rows,
        feed_profile,
        warnings,
        field_mapping,
    )
    rows = apply_unit_total_derivation_many(rows)

    return ParseResult(
        rows=rows,
        period_start_date=latest_period,
        period_type="weekly",
        warnings=warnings,
        error=None,
        skipped_rows={"no_positive_week_units": skipped_products} if skipped_products else {},
    )
