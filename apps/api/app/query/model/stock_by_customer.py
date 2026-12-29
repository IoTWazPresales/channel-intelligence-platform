"""The stock and cover tiles from one shared calculation.

Reported stock, weeks of cover and the sales beside them all need the same facts per customer: the
latest stock report, what was on it, and recent sales. Each tile used to find them again, with
several full reads of the sell-through table. ``read_stock_by_customer`` works them out once
(``compiler.compile_stock_by_customer``) and every tile with the same window, customers and request
scope takes its figures from that.

Only requests ``covers`` accepts come here; everything else keeps the general route.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.query.model.compiler import STATEMENT_TIMEOUT_SQL, compile_stock_by_customer
from app.query.model.graph import Plan
from app.query.model.loader import Calculated, DataModel, Measure
from app.query.shared_reads import shared_read


def _is_stock(m: Measure) -> bool:
    return m.agg == "latest_sum" and m.latest_per == "customer_id" and not m.rule and not m.when_not_null


def _is_units(m: Measure) -> bool:
    return m.agg == "sum" and not m.rule and not m.when_not_null and bool(m.column)


def _parts(plan: Plan) -> tuple[Measure, Measure | None] | None:
    """The stock measure and the units measure of a plan made of nothing else."""
    stock = [m for m in plan.base_measures if _is_stock(m)]
    units = [m for m in plan.base_measures if _is_units(m)]
    if len(stock) != 1 or len(units) > 1 or len(stock) + len(units) != len(plan.base_measures):
        return None
    return stock[0], units[0] if units else None


def _cover_measure(dm: DataModel, stock: Measure) -> Calculated | None:
    for m in dm.calculated.values():
        if m.kind == "stock_cover" and m.inputs and m.inputs[0] == stock.id:
            return m
    return None


def covers(dm: DataModel, plan: Plan) -> bool:
    model = plan.model
    if model is None or model.time is None or model.time.on is not None or model.tenant_via is not None:
        return False
    if model.rules or model.base_joins or model.joins.get("customer") is None or model.joins["customer"].fk != "customer_id":
        return False
    if plan.breakdowns not in ([], ["customer"]) or plan.period_grain or plan.needs_prev or plan.needs_prior_year:
        return False
    if any(f.breakdown != "customer" or any(v is None for v in f.values) for f in plan.filters):
        return False
    parts = _parts(plan)
    if parts is None or _cover_measure(dm, parts[0]) is None:
        return False
    units = parts[1]
    for m in plan.measures:
        if isinstance(m, Measure) or m.kind == "stock_cover":
            continue
        if m.kind == "per_week_rate" and units is not None and list(m.inputs) == [units.id]:
            continue
        return False
    return True


async def read_stock_by_customer(
    db: AsyncSession, dm: DataModel, plan: Plan, *, tenant_id: str, version: str, reuse: bool
) -> list[dict[str, Any]]:
    """The shared rows: one per customer and one total. Read-only for every caller."""
    parts = _parts(plan)
    assert parts is not None and plan.model is not None
    stock = parts[0]
    cover = _cover_measure(dm, stock)
    assert cover is not None
    units = dm.measure(cover.inputs[1])
    assert isinstance(units, Measure)
    customers = sorted({v for f in plan.filters for v in f.values}) if plan.filters else None

    async def compute() -> list[dict[str, Any]]:
        stmt = compile_stock_by_customer(
            dm,
            plan.model,
            stock=stock,
            units=units,
            tenant_id=tenant_id,
            period_from=plan.period_from,
            period_to=plan.period_to,
            customer_ids=customers,
        )
        await db.execute(text(STATEMENT_TIMEOUT_SQL))
        return [dict(r._mapping) for r in (await db.execute(stmt)).all()]

    args = {
        "model": plan.model.id,
        "stock": stock.id,
        "version": version,
        "from": plan.period_from,
        "to": plan.period_to,
        "customers": customers,
    }
    return await shared_read("stock_by_customer", args, tenant_id, compute, reuse=reuse)


class _Row:
    """A result row as ``execute._rows_from`` reads it."""

    def __init__(self, mapping: dict[str, Any]) -> None:
        self._mapping = mapping


def _value(m: Measure | Calculated, r: dict[str, Any]) -> Any:
    if isinstance(m, Measure):
        return r["stock"] if m.agg == "latest_sum" else r["units"]
    return r["cover"] if m.kind == "stock_cover" else r["units_per_week"]


def tile_rows(plan: Plan, labels: dict[str, str], shared: list[dict[str, Any]]) -> list[_Row]:
    """The rows a tile asked for, sorted as the general route sorts: nulls last, then the customer."""
    by_customer = bool(plan.breakdowns)
    picked = [r for r in shared if bool(r["is_total"]) != by_customer]
    rows = []
    for r in picked:
        mapping = {labels[m.id]: _value(m, r) for m in plan.measures}
        if by_customer:
            mapping["customer_id"] = r["customer_id"]
        rows.append(mapping)
    if by_customer:
        rows.sort(key=lambda x: x["customer_id"])
        col = "customer_id" if plan.sort_by in plan.breakdowns else labels[plan.sort_by or plan.measures[0].id]
        known = sorted((x for x in rows if x[col] is not None), key=lambda x: x[col], reverse=plan.sort_dir != "asc")
        rows = known + [x for x in rows if x[col] is None]
    return [_Row(x) for x in rows]


def tile_totals(plan: Plan, total_labels: dict[str, str], shared: list[dict[str, Any]]) -> tuple[dict[str, Any], Any]:
    """(the base totals row as the totals statement returns it, the overall weeks of cover)."""
    total = next(r for r in shared if r["is_total"])
    row = {total_labels[m.id]: _value(m, total) for m in plan.base_measures}
    row["vintage_min"], row["vintage_max"] = total["vintage_min"], total["vintage_max"]
    return row, total["cover"]
