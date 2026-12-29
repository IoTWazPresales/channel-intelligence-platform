"""Upload of the cost and reserve file: preview first, then save exactly what was previewed.

The file belongs to one quarter, for everyone or for one customer, and is refused for another. An
empty cell keeps what is stored. A save writes new versions; the older ones stay. Uploading the same
file again finds nothing to save.

For one customer only the values that differ from what already applies are stored, so the customer
keeps following the quarter for everything else.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import String, any_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.core.product_line_scope import request_editable_product_lines
from app.models.dimensions import DimCustomer, DimProduct
from app.services.commercial_planner.quarter_values import (
    COST_FIELDS,
    CURRENCY,
    RATE_FIELDS,
    VALUE_FIELDS,
    ValueBook,
    load_values,
    quarter_of,
    save_versions,
)
from app.services.commercial_planner.quarter_values_file import (
    ALL_CUSTOMERS,
    parse_number,
    parse_share,
    read_file,
)
from app.services.commercial_planner.sku_assumption_gaps import FIELD_NAMES

NEW, CHANGED, UNCHANGED, EMPTY, REJECTED = "new", "changed", "unchanged", "empty", "rejected"
STATUSES = (NEW, CHANGED, UNCHANGED, EMPTY, REJECTED)
# With all of these empty nothing was filled in: VAT and the exchange rate come with the download.
_ENTERED = ("controlled_cost_amount", "landed_cost_amount", "reserve_total_pct", "promo_reserve_split_pct")
# As stored, so the same file compares equal.
_DECIMALS = {**dict.fromkeys(VALUE_FIELDS, 4), "fx_plan_currency_per_cost_currency": 6}


class PreviewOutdated(ValueError):
    """What would be saved now is not what was previewed."""


@dataclass
class ProductIndex:
    by_sku_lower: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))
    by_part_lower: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))
    by_model_pair: dict[tuple[str, str], set[int]] = field(default_factory=lambda: defaultdict(set))


def _key(value: Any) -> str:
    return str(value or "").strip().lower()


def build_product_index(products: Iterable[Any]) -> ProductIndex:
    idx = ProductIndex()
    for p in products:
        if _key(p.sku):
            idx.by_sku_lower[_key(p.sku)].add(p.id)
        if _key(p.part_number):
            idx.by_part_lower[_key(p.part_number)].add(p.id)
        if _key(p.sales_model_name) and _key(p.model_name):
            idx.by_model_pair[(_key(p.sales_model_name), _key(p.model_name))].add(p.id)
    return idx


def resolve_product_id(row: dict[str, str], idx: ProductIndex) -> tuple[int | None, str | None]:
    """(product id, None) or (None, why not). By SKU, else part number, else both model names."""
    sku, part = _key(row.get("sku")), _key(row.get("part_number"))
    pair = (_key(row.get("sales_model")), _key(row.get("model_name")))
    if sku:
        found, by = idx.by_sku_lower.get(sku, set()), f"SKU {row['sku'].strip()}"
    elif part:
        found, by = idx.by_part_lower.get(part, set()), f"part number {row['part_number'].strip()}"
    elif all(pair):
        found, by = idx.by_model_pair.get(pair, set()), "this sales model and model"
    else:
        return None, "The row has no SKU, part number, or sales model with model."
    if not found:
        return None, f"No product with {by}."
    if len(found) > 1:
        return None, f"More than one product with {by}. Use the {'part number' if sku else 'SKU'}."
    return next(iter(found)), None


def _products_in_file(session: Session, rows: list[tuple[int, dict[str, str]]]) -> list[DimProduct]:
    """Only the products the file names, not the whole catalogue."""

    def listed(name: str) -> Any:
        return any_(literal(sorted({_key(r.get(name)) for _n, r in rows} - {""}), ARRAY(String)))

    return list(
        session.scalars(
            select(DimProduct).where(
                or_(
                    func.lower(func.trim(DimProduct.sku)) == listed("sku"),
                    func.lower(func.trim(DimProduct.part_number)) == listed("part_number"),
                    func.lower(func.trim(DimProduct.sales_model_name)) == listed("sales_model"),
                )
            )
        ).all()
    )


def _wrong_file(
    rows: list[tuple[int, dict[str, str]]], quarter: str, customer: DimCustomer | None
) -> str | None:
    """Why this file is not for the chosen quarter and customer, or None."""
    chosen = customer.name if customer else ALL_CUSTOMERS
    quarters, customers = set(), set()
    for _n, row in rows:
        if row.get("quarter"):
            quarters.add(quarter_of(row["quarter"]) or row["quarter"])
        code, name = row.get("customer_code", ""), row.get("customer", "")
        if code or name:
            if customer is None:
                same = not code and _key(name) == _key(ALL_CUSTOMERS)
            else:
                same = _key(code) == _key(customer.code) if code else _key(name) == _key(customer.name)
            customers.add(chosen if same else name or code)
    if not quarters:
        return "The file does not say which quarter it is for. Download the file for the quarter and fill that in."
    if quarters != {quarter}:
        found = ", ".join(sorted(quarters - {quarter}))
        return f"This file is for {found}. You chose {quarter}."
    if not customers:
        return "The file does not say which customer it is for. Download the file again and fill that in."
    if customers != {chosen}:
        return f"This file is for {', '.join(sorted(customers - {chosen}))}. You chose {chosen}."
    return None


def _read_values(row: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    """(values filled in, problems). An empty cell is left out."""
    values: dict[str, Any] = {}
    problems: list[str] = []
    for name in VALUE_FIELDS:
        text = row.get(name, "")
        if not text:
            continue
        label = FIELD_NAMES[name]
        label = label[0].upper() + label[1:]
        number: Decimal | None
        if name in RATE_FIELDS:
            number, problem = parse_share(text)
            if problem:
                problems.append(f"{label} {problem}.")
                continue
        else:
            number = parse_number(text)
            if number is None or number <= 0:
                problems.append(f"{label} must be a number above 0.")
                continue
        assert number is not None
        rounded = float(round(number, _DECIMALS[name]))
        if name in COST_FIELDS and rounded <= 0:
            problems.append(f"{label} is too small.")
            continue
        values[name] = rounded
    currency = row.get(CURRENCY, "").upper()
    if currency:
        if re.fullmatch(r"[A-Z]{3}", currency):
            values[CURRENCY] = currency
        else:
            problems.append("Currency must be a three-letter code such as USD.")
    return values, problems


def _new_version(
    given: dict[str, Any], book: ValueBook, product_id: int, quarter: str, customer_id: int | None
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    """(row to save or None, what changes, problems)."""
    stored = book.stored(product_id, quarter, customer_id)
    applies = book.get(product_id, quarter, customer_id)
    if customer_id is None:
        # The quarter's own row. A value with no quarter is not this quarter's yet, so it is saved.
        before = {n: getattr(stored, n) if stored else None for n in (*VALUE_FIELDS, CURRENCY)}
    else:
        before = {n: getattr(applies, n) if applies else None for n in (*VALUE_FIELDS, CURRENCY)}

    changed = {n for n in VALUE_FIELDS if n in given and given[n] != before[n]}
    has_cost = any(n in given for n in COST_FIELDS)
    currency = given.get(CURRENCY) or before[CURRENCY] or (applies and getattr(applies, CURRENCY))
    if has_cost and not currency:
        return None, [], ["Give the currency of the cost and exchange rate."]
    if has_cost and before[CURRENCY] and currency != before[CURRENCY]:
        kept = [n for n in COST_FIELDS if n not in given and stored and getattr(stored, n) is not None]
        if kept:
            names = " and ".join(FIELD_NAMES[n] for n in kept)
            return None, [], [f"The currency changes to {currency}. Give the {names} in {currency} too."]
        changed |= {n for n in COST_FIELDS if n in given}
    if not changed:
        return None, [], []

    values = {n: getattr(stored, n) if stored else None for n in (*VALUE_FIELDS, CURRENCY)}
    values.update({n: given[n] for n in changed})
    if any(values[n] is not None for n in COST_FIELDS):
        values[CURRENCY] = currency
    changes = [
        {
            "field": n,
            "name": FIELD_NAMES[n],
            "old": getattr(applies, n) if applies else None,
            "old_from": applies.sources.get(n) if applies else None,
            "new": given[n],
            "currency": currency if n.endswith("_cost_amount") else None,
            "old_currency": getattr(applies, CURRENCY) if applies and n.endswith("_cost_amount") else None,
        }
        for n in VALUE_FIELDS
        if n in changed
    ]
    row = {
        "product_id": product_id,
        "period_label": quarter,
        "customer_id": customer_id,
        "replaces": stored.id if stored else None,
        **values,
    }
    return row, changes, []


def _may_edit(product: Any) -> bool:
    editable = request_editable_product_lines.get()
    return editable is None or "*" in editable or (product.product_line or "").strip() in editable


def preview_upload(
    session: Session, content: bytes, *, quarter: str, customer_id: int | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(what the screen shows, the rows a save would write). Writes nothing."""
    customer = session.get(DimCustomer, customer_id) if customer_id is not None else None
    head = {
        "period_label": quarter,
        "customer_id": customer_id,
        "customer_name": customer.name if customer else None,
    }

    def refused(why: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        empty = {**dict.fromkeys(STATUSES, 0), "to_save": 0}
        return {**head, "error": why, "rows": [], "summary": empty, "fingerprint": None}, []

    if customer_id is not None and customer is None:
        return refused("This customer does not exist.")
    rows, problem = read_file(content)
    problem = problem or (None if rows else "The file has no product rows.")
    problem = problem or _wrong_file(rows, quarter, customer)
    if problem:
        return refused(problem)

    products = _products_in_file(session, rows)
    by_id = {p.id: p for p in products}
    index = build_product_index(products)
    found = {n: resolve_product_id(row, index) for n, row in rows}
    book = load_values(session, {pid for pid, _why in found.values() if pid}, customer_ids=[customer_id])

    shown: list[dict[str, Any]] = []
    to_save: list[dict[str, Any]] = []
    first_row: dict[int, int] = {}
    for n, row in rows:
        pid, why = found[n]
        status, changes, messages = REJECTED, [], []
        if why or pid is None:
            messages = [why or "No product found."]
        elif pid in first_row:
            messages = [f"The same product is also on row {first_row[pid]}."]
        else:
            first_row[pid] = n
            given, messages = _read_values(row)
            if messages:
                pass
            elif not any(name in given for name in _ENTERED):
                status = EMPTY
            elif not _may_edit(by_id[pid]):
                messages = [f"You cannot edit product line {by_id[pid].product_line or 'none'}."]
            else:
                version, changes, messages = _new_version(given, book, pid, quarter, customer_id)
                if version is not None:
                    status = CHANGED if version["replaces"] is not None else NEW
                    to_save.append(version)
                elif not messages:
                    status = UNCHANGED
        product = by_id.get(pid) if pid else None
        shown.append(
            {
                "row": n,
                "status": status,
                "product_id": pid,
                "sku": product.sku if product else row.get("sku") or row.get("part_number"),
                "product_name": (product.name or product.sales_model_name) if product else row.get("sales_model"),
                "changes": changes,
                "messages": messages,
            }
        )
    summary = {s: sum(1 for r in shown if r["status"] == s) for s in STATUSES}
    summary["to_save"] = len(to_save)
    digest = hashlib.sha256(json.dumps([quarter, customer_id, to_save], sort_keys=True).encode()).hexdigest()
    return {**head, "error": None, "rows": shown, "summary": summary, "fingerprint": digest}, to_save


def save_upload(
    session: Session,
    content: bytes,
    *,
    quarter: str,
    customer_id: int | None = None,
    fingerprint: str,
    saved_by: str,
    file_name: str | None,
) -> dict[str, Any]:
    """Save what the preview with this fingerprint showed. The caller commits."""
    preview, to_save = preview_upload(session, content, quarter=quarter, customer_id=customer_id)
    if preview["error"]:
        raise ValueError(preview["error"])
    if preview["fingerprint"] != fingerprint:
        raise PreviewOutdated("The values changed after this preview. Check the new preview and save again.")
    save_versions(session, to_save, saved_by=saved_by, source_file=(file_name or "")[:512] or None)
    return {**{k: preview[k] for k in ("period_label", "customer_id", "customer_name", "summary")}, "saved": len(to_save)}
