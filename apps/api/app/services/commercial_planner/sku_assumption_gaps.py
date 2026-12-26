"""Line-up products of a quarter that still have no SKU assumption, as a file to fill in.

The columns are the SKU assumption import's own, so the same file goes back through that import.
The products are the ones the planned reservation reads (``budget_position.lineup_items``), so
the file and the planner's "no SKU assumption" message always agree.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase
from app.models.commercial_planner import CommercialSkuAssumption
from app.models.dimensions import DimProduct
from app.models.lineup import FactLineupPlanItem
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner.lineup_period_canonical import normalize_period_label
from app.services.commercial_planner.sku_economics_import import TEMPLATE_HEADERS
from app.services.cpor.fx_rate import BASE_CURRENCY, load_rate_on_or_before
from app.services.lineup.budget_position import lineup_items

MAX_ITEMS = 50_000
_QUARTER = re.compile(r"\d{4}Q[1-4]")


def missing_products(session: Session, period_label: str) -> tuple[list[DimProduct], int]:
    """(products without an assumption, most planned units first; all line-up products)."""
    items, _limit = lineup_items(session, period_label=period_label, limit=MAX_ITEMS)
    units: dict[int, float] = defaultdict(float)
    for item in items:
        units[item.product_id] += item.units
    if not units:
        return [], 0
    have = set(
        session.scalars(
            select(CommercialSkuAssumption.product_id).where(
                CommercialSkuAssumption.product_id.in_(sorted(units))
            )
        ).all()
    )
    products = session.scalars(
        select(DimProduct).where(DimProduct.id.in_(sorted(set(units) - have)))
    ).all()
    return sorted(products, key=lambda p: (-units[p.id], p.sku or "")), len(units)


def lineup_quarters(session: Session) -> list[dict[str, Any]]:
    """Every quarter with a line-up, newest first, and how many products still need values."""
    labels = set(session.scalars(select(FactLineupPlanItem.period_label).distinct()).all()) | set(
        session.scalars(
            select(CommercialLineupCase.period_label)
            .where(CommercialLineupCase.superseded_by_case_id.is_(None))
            .distinct()
        ).all()
    )
    quarters = {q for q in map(normalize_period_label, labels) if q and _QUARTER.fullmatch(q)}
    out = []
    for quarter in sorted(quarters, reverse=True):
        missing, total = missing_products(session, quarter)
        if total:
            out.append({"period_label": quarter, "products": total, "missing": len(missing)})
    return out


def _number(value: float | None) -> str:
    return "" if value is None else f"{float(value):.6f}".rstrip("0").rstrip(".")


def missing_products_csv(
    session: Session, *, period_label: str, tenant_id: str, as_of: date | None = None
) -> str:
    """Product codes, VAT and the exchange rate filled in. Cost, reserve and split stay empty.

    The currency goes with the rate: the stored rate is per unit of ``BASE_CURRENCY`` only.
    A VAT rate or exchange rate that is not stored stays empty too.
    """
    products, _total = missing_products(session, period_label)
    rate = load_rate_on_or_before(
        session,
        as_of or date.today(),
        currency=tenant_profile.tenant_currency_code(tenant_id),
    )
    known = {
        "controlled_cost_currency_code": BASE_CURRENCY if rate else "",
        "fx_plan_currency_per_cost_currency": _number(float(rate.rate) if rate else None),
        "vat_rate_pct": _number(tenant_profile.configured_vat_rate_pct(tenant_id)),
    }
    buf = io.StringIO()
    writer = csv.DictWriter(buf, TEMPLATE_HEADERS, restval="", lineterminator="\n")
    writer.writeheader()
    for product in products:
        writer.writerow(
            {
                "sku": product.sku,
                "part_number": product.part_number,
                "sales_model": product.sales_model_name,
                "model_name": product.model_name,
                **known,
            }
        )
    return buf.getvalue()
