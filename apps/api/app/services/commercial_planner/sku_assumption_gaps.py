"""A quarter's line-up products and which cost and reserve values they still miss.

The products are the ones on the quarter's line-up plan and on its current line-up cases, for
customers that report. A product is missing a value when, for at least one customer that has it on
the line-up, the shared function (``quarter_values``) finds none.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.dimensions import DimCustomer, DimProduct
from app.models.lineup import FactLineupPlanItem
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner.lineup_period_canonical import (
    active_lineup_line_filters,
    quarter_bounds_from_period_start,
)
from app.services.commercial_planner.quarter_values import (
    CURRENCY,
    NO_QUARTER,
    REQUIRED_FIELDS,
    VALUE_FIELDS,
    StoredValues,
    ValueBook,
    load_values,
    missing_fields,
    quarter_of,
)
from app.services.commercial_planner.quarter_values_file import ALL_CUSTOMERS, build_file
from app.services.cpor.fx_rate import BASE_CURRENCY, load_rate_on_or_before
from app.services.customer_reporting import reporting_customer_ids_select
from app.services.lineup.reporting_gate import reporting_plan_items_clause

FIELD_NAMES = {
    "controlled_cost_amount": "PM cost",
    "landed_cost_amount": "landed cost",
    "controlled_cost_currency_code": "currency",
    "fx_plan_currency_per_cost_currency": "exchange rate",
    "vat_rate_pct": "VAT",
    "reserve_total_pct": "reserve",
    "promo_reserve_split_pct": "promotion share",
}


@dataclass
class QuarterLineup:
    """product id -> customer id -> planned units."""

    products: dict[int, dict[int, float]] = field(default_factory=lambda: defaultdict(dict))

    def add(self, product_id: int, customer_id: int, units: float) -> None:
        have = self.products[product_id].get(customer_id, 0.0)
        self.products[product_id][customer_id] = max(have, units)

    def of_customer(self, customer_id: int) -> QuarterLineup:
        out = QuarterLineup()
        for product, customers in self.products.items():
            if customer_id in customers:
                out.products[product] = {customer_id: customers[customer_id]}
        return out


def lineups_by_quarter(session: Session) -> dict[str, QuarterLineup]:
    """Every quarter's line-up products and customers, from two grouped queries."""
    item, line, case = FactLineupPlanItem, CommercialLineupLine, CommercialLineupCase
    plan = select(
        item.period_label,
        item.period_start,
        item.product_id,
        item.customer_id,
        func.coalesce(func.sum(item.planned_volume_units), 0),
    ).where(reporting_plan_items_clause())
    cases = (
        select(
            case.period_label,
            case.inferred_period_start,
            line.product_id,
            line.customer_id,
            func.coalesce(func.sum(line.quantity_units), 0),
        )
        .join(case, case.id == line.case_id)
        .where(
            case.superseded_by_case_id.is_(None),
            line.product_id.is_not(None),
            line.customer_id.in_(reporting_customer_ids_select()),
            *active_lineup_line_filters(),
        )
    )
    out: dict[str, QuarterLineup] = defaultdict(QuarterLineup)
    for stmt in (plan.group_by(*list(plan.selected_columns)[:4]), cases.group_by(*list(cases.selected_columns)[:4])):
        for label, start, product_id, customer_id, units in session.execute(stmt).all():
            quarter = quarter_of(label, start)
            if quarter is not None:
                out[quarter].add(int(product_id), int(customer_id), float(units))
    return dict(out)


def _missing(book: ValueBook, quarter: str, lineup: QuarterLineup) -> dict[int, list[str]]:
    """product id -> values that at least one of its customers has none of."""
    out: dict[int, list[str]] = {}
    for product_id, customers in lineup.products.items():
        gaps = {f for c in customers for f in missing_fields(book.get(product_id, quarter, c))}
        if gaps:
            out[product_id] = [f for f in REQUIRED_FIELDS if f in gaps]
    return out


def lineup_quarters(session: Session) -> list[dict[str, Any]]:
    """Every quarter with a line-up, newest first: its products, its customers and what is missing."""
    lineups = lineups_by_quarter(session)
    products = {p for lineup in lineups.values() for p in lineup.products}
    customers = {c for lineup in lineups.values() for cs in lineup.products.values() for c in cs}
    book = load_values(session, products, customer_ids=customers)
    names = (
        dict(session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(customers))).all())
        if customers
        else {}
    )
    out = []
    for quarter in sorted(lineups, reverse=True):
        lineup = lineups[quarter]
        missing = _missing(book, quarter, lineup)
        rows = []
        for customer_id in {c for cs in lineup.products.values() for c in cs}:
            own = lineup.of_customer(customer_id)
            rows.append(
                {
                    "customer_id": customer_id,
                    "customer_name": names.get(customer_id) or f"Customer {customer_id}",
                    "products": len(own.products),
                    "missing": len(_missing(book, quarter, own)),
                }
            )
        out.append(
            {
                "period_label": quarter,
                "products": len(lineup.products),
                "missing": len(missing),
                "customers": sorted(rows, key=lambda r: r["customer_name"].lower()),
            }
        )
    return out


def stored_rate(session: Session, quarter: str, *, currency: str | None, today: date) -> Any | None:
    """The stored exchange rate for the quarter: its last one, never a later one.

    A quarter that has ended without a stored rate has none. For this quarter and coming ones the
    latest stored rate is offered; its date goes in the file.
    """
    start = date(int(quarter[:4]), 3 * int(quarter[5]) - 2, 1)
    end = quarter_bounds_from_period_start(start)[1]
    last_day = date.fromordinal(min(end.toordinal() - 1, today.toordinal()))
    rate = load_rate_on_or_before(session, last_day, currency=currency)
    if rate is None or (end <= today and rate.rate_date < start):
        return None
    return rate


def _number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _said(name: str, row: StoredValues) -> str:
    value = getattr(row, name)
    if name in ("vat_rate_pct", "reserve_total_pct", "promo_reserve_split_pct"):
        return f"{FIELD_NAMES[name]} {_number(value * 100)}%"
    currency = f" {row.controlled_cost_currency_code}" if name.endswith("_cost_amount") else ""
    return f"{FIELD_NAMES[name]} {_number(value)}{currency}"


def _names(fields: Iterable[str]) -> str:
    return ", ".join(FIELD_NAMES[f] for f in fields)


def quarter_file_rows(
    session: Session,
    *,
    quarter: str,
    tenant_id: str,
    customer_id: int | None = None,
    only_missing: bool = True,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """The products to fill in, most planned units first, with everything that is known filled in.

    What is known: the values that apply to this quarter (and customer), then the tenant's VAT and
    the stored exchange rate for the quarter. An unknown value stays empty.
    """
    lineup = lineups_by_quarter(session).get(quarter, QuarterLineup())
    if customer_id is not None:
        lineup = lineup.of_customer(customer_id)
    customers = {c for cs in lineup.products.values() for c in cs}
    book = load_values(session, lineup.products, customer_ids=customers)
    missing = _missing(book, quarter, lineup)
    wanted = missing if only_missing else lineup.products
    if not wanted:
        return []
    products = session.scalars(select(DimProduct).where(DimProduct.id.in_(sorted(wanted)))).all()
    names = dict(
        session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(customers))).all()
    )
    customer = session.get(DimCustomer, customer_id) if customer_id is not None else None
    rate = stored_rate(
        session, quarter, currency=tenant_profile.tenant_currency_code(tenant_id), today=as_of or date.today()
    )
    vat = tenant_profile.configured_vat_rate_pct(tenant_id)
    units = {p: sum(cs.values()) for p, cs in lineup.products.items()}

    out = []
    for product in sorted(products, key=lambda p: (-units[p.id], p.sku or "")):
        values = book.get(product.id, quarter, customer_id)
        row: dict[str, Any] = {f: getattr(values, f) if values else None for f in (*VALUE_FIELDS, CURRENCY)}
        undated = {f for f, s in (values.sources if values else {}).items() if s == NO_QUARTER}
        # For the whole quarter, this quarter's rate and the tenant's VAT come before a value with no
        # quarter. For one customer they only fill a gap, so the file never makes its own set by itself.
        fx = "fx_plan_currency_per_cost_currency"
        if (
            rate is not None
            and (row[fx] is None or (customer_id is None and fx in undated))
            and row[CURRENCY] in (None, BASE_CURRENCY)
        ):
            row[fx], row[CURRENCY] = float(rate.rate), BASE_CURRENCY
            row["exchange_rate_date"] = rate.rate_date.isoformat()
            undated.discard(fx)
        if vat is not None and (
            row["vat_rate_pct"] is None or (customer_id is None and "vat_rate_pct" in undated)
        ):
            row["vat_rate_pct"] = vat
            undated.discard("vat_rate_pct")

        note = []
        if product.id in missing:
            still = [f for f in missing[product.id] if row[f] is None]
            if still:
                note.append(f"Missing: {_names(still)}.")
        if undated:
            note.append(f"No quarter: {_names(f for f in VALUE_FIELDS if f in undated)}.")
        known = book.last_known(product.id, quarter)
        if known is not None:
            said = [_said(f, known[1]) for f in VALUE_FIELDS if getattr(known[1], f) is not None and row[f] is None]
            if said:
                note.append(f"Last known {known[0]}: {', '.join(said)}.")
        if customer_id is None:
            own = sorted(names.get(c) or "" for c in lineup.products[product.id] if book.stored(product.id, quarter, c))
            if own:
                note.append(f"Own values for {', '.join(own)}.")
        out.append(
            {
                **row,
                "quarter": quarter,
                "customer": customer.name if customer else ALL_CUSTOMERS,
                "customer_code": customer.code if customer else None,
                "sku": product.sku,
                "part_number": product.part_number,
                "sales_model": product.sales_model_name,
                "model_name": product.model_name,
                "note": " ".join(note),
            }
        )
    return out


def quarter_file(session: Session, **kwargs: Any) -> bytes:
    return build_file(quarter_file_rows(session, **kwargs))
