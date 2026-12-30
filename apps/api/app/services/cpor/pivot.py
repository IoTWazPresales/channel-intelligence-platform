"""What a case line counts for, and the USD pivot of a case (POD quarter x product line).

**Support below zero.** On a sell-out line the support is the distributor's cost minus the price the
customer needs. When the cost is already lower the result is below zero: no support is due, and
nobody owes the company money. Such a line counts as zero support, planned and result, in local
currency and in USD. The stored figures never change: the rule applies when a figure is used.

- It works per line, so a line below zero never lowers another line, a case or a total.
- A negative quantity with support per unit above zero is a return: it counts and lowers the total.
- A line without a cost is "Cost missing". Its support below zero is not known, so it is not zero.
- A line whose totals do not agree in sign with its support per unit and quantity, or that has no
  support per unit, is not judged: it counts as stored.
- A tenant that claims the money back (``claim_back_negative_support``) counts it as stored.

``counted_support`` and ``counted_support_sql`` are the only two places with this rule, and
``tests/test_cpor_negative_support_rule.py`` compares them row by row. Whoever adds, averages or
shows an amount that is owed uses one of them, never the stored column.

The pivot is used by GET /cpor/cases/{id}/pivot and the XLSX pivot sheet (U4). It prefers stored
``ttl_support_usd`` and falls back to ``support_usd * estimate_qty`` for pre-0068 rows. Voided and
zero-estimate lines are excluded.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable

from sqlalchemy import and_, case as sql_case, func, null, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimProduct
from app.services.commercial_tenant_profile import (
    claims_back_negative_support,
    stored_profile_name,
    tenants_claiming_back_negative_support,
)
from app.services.cpor.settle_readiness import case_missing_roe

# Each total and the quantity it was made from.
_TOTALS = {
    "ttl_support": "estimate_qty",
    "ttl_support_usd": "estimate_qty",
    "ttl_result": "result_qty",
    "ttl_result_usd": "result_qty",
}
SUPPORT_FIGURES = ("support_unit", "support_usd", *_TOTALS)
# What a read with ``load_only`` needs for the rule.
SUPPORT_RULE_FIELDS = ("cost_basis", "estimate_qty", "result_qty", *SUPPORT_FIGURES)


def _num(line: Any, name: str) -> float | None:
    value = getattr(line, name, None)
    return None if value is None else float(value)


def _below_zero(line: Any) -> bool:
    """Support per unit is below zero and every total agrees with it."""
    unit, usd = _num(line, "support_unit"), _num(line, "support_usd")
    if unit is None:
        unit = usd
    if unit is None or unit >= 0 or (usd or 0) > 0:
        return False
    return all(
        not (total := _num(line, name)) or total * (_num(line, quantity) or 0) < 0
        for name, quantity in _TOTALS.items()
    )


def cost_missing(line: Any) -> bool:
    return getattr(line, "cost_basis", None) is None


def no_support_due(line: Any, *, claims_back: bool) -> bool:
    return not claims_back and not cost_missing(line) and _below_zero(line)


def support_unknown(line: Any, *, claims_back: bool) -> bool:
    """Below zero without a cost: nobody can say what is owed. An average leaves the line and its units out."""
    return not claims_back and cost_missing(line) and _below_zero(line)


def counted_support(line: Any, figure: str, *, claims_back: bool) -> Any:
    """What ``figure`` (one of ``SUPPORT_FIGURES``) of this line counts for: the stored value itself, or 0.
    None is not known."""
    value = getattr(line, figure, None)
    if value is None or claims_back or not _below_zero(line):
        return value
    return None if cost_missing(line) else 0


def claims_back_by_tenant() -> Callable[[str | None], bool]:
    """The tenant setting, read once per tenant. Make one per read, never keep it."""
    return lru_cache(maxsize=None)(claims_back_negative_support)


def support_fields(line: Any, *, claims_back: bool) -> dict[str, Any]:
    """For a screen: what the line counts for, beside its stored figures, and why."""
    counted = {name: counted_support(line, name, claims_back=claims_back) for name in SUPPORT_FIGURES}
    return {
        "counted": {name: None if value is None else float(value) for name, value in counted.items()},
        "no_support_due": no_support_due(line, claims_back=claims_back),
        "cost_missing": cost_missing(line),
    }


def _column(line: Any, name: str) -> Any:
    return line.c[name] if hasattr(line, "c") else getattr(line, name)


def no_support_due_sql(line: Any, *, tenant: Any = None, cost_known: bool = True) -> ColumnElement[bool]:
    """``no_support_due`` as SQL. ``cost_known=False``: the same line without a cost."""
    unit = func.coalesce(_column(line, "support_unit"), _column(line, "support_usd"))
    cost = _column(line, "cost_basis")
    conditions = [
        func.coalesce(unit, 0) < 0,
        func.coalesce(_column(line, "support_usd"), 0) <= 0,
        *(
            (func.coalesce(_column(line, total), 0) == 0)
            | (func.coalesce(_column(line, total) * _column(line, quantity), 0) < 0)
            for total, quantity in _TOTALS.items()
        ),
        cost.is_not(None) if cost_known else cost.is_(None),
    ]
    claiming = tenants_claiming_back_negative_support()
    if claiming:
        if tenant is None:  # the line's own case; the table, so no other filter is added
            owner = CporCase.__table__.alias()
            tenant = select(owner.c.tenant_id).where(owner.c.id == _column(line, "case_id")).scalar_subquery()
        conditions.append(stored_profile_name(tenant).not_in(claiming))
    return and_(*conditions)


def counted_support_sql(line: Any, figure: str, *, tenant: Any = None) -> ColumnElement[Any]:
    """``counted_support`` as SQL. ``line``: the mapped class, or a table, alias or subquery.

    ``tenant``: the tenant column, when the statement has one already."""
    return sql_case(
        (_column(line, figure).is_(None), null()),
        (no_support_due_sql(line, tenant=tenant), 0),
        (no_support_due_sql(line, tenant=tenant, cost_known=False), null()),
        else_=_column(line, figure),
    )


def whole_case_no_support_due_sql() -> ColumnElement[bool]:
    """A ``CporCase`` that has lines, each with no support due. Nothing is owed on it, so no decision,
    rate or payment waits for money. Its status stays what it is."""
    line = select(CporCaseLine.id).where(CporCaseLine.case_id == CporCase.id).correlate(CporCase)
    return and_(
        line.exists(), ~line.where(~no_support_due_sql(CporCaseLine, tenant=CporCase.tenant_id)).exists()
    )


def is_voided_line(line: CporCaseLine) -> bool:
    """``voided_at``, or the remark markers of lines voided before that column existed."""
    if getattr(line, "voided_at", None) is not None:
        return True
    remark = line.remark or ""
    if "[voided]" in remark or "[split into layers]" in remark:
        return True
    try:
        return float(line.estimate_qty or 0) == 0.0 and ("[voided]" in remark or "[split" in remark)
    except (TypeError, ValueError):
        return False


def counted_ttl_support_usd(line: Any, *, claims_back: bool) -> float | None:
    """Planned support in USD: the stored total, else USD per unit times the estimate."""
    if getattr(line, "ttl_support_usd", None) is not None:
        total = counted_support(line, "ttl_support_usd", claims_back=claims_back)
        return None if total is None else float(total)
    unit = counted_support(line, "support_usd", claims_back=claims_back)
    estimate = _num(line, "estimate_qty")
    return float(unit) * estimate if unit is not None and estimate else None


def counted_ttl_support_usd_sql(line: Any, *, tenant: Any = None) -> ColumnElement[Any]:
    estimate = _column(line, "estimate_qty")
    per_unit = counted_support_sql(line, "support_usd", tenant=tenant)
    return sql_case(
        (_column(line, "ttl_support_usd").is_not(None), counted_support_sql(line, "ttl_support_usd", tenant=tenant)),
        (estimate != 0, per_unit * estimate),
        else_=None,
    )


def build_case_pivot(
    session: Session,
    case: CporCase,
    lines: list[CporCaseLine],
    products: dict[int, DimProduct],
) -> dict[str, Any]:
    cells: dict[str, dict[str, float]] = {}
    row_totals: dict[str, float] = {}
    col_totals: dict[str, float] = {}
    grand = 0.0
    claims_back = claims_back_negative_support(getattr(case, "tenant_id", None))
    for line in lines:
        if is_voided_line(line):
            continue
        if float(line.estimate_qty or 0) == 0.0:
            continue
        usd = counted_ttl_support_usd(line, claims_back=claims_back)
        if usd is None:
            continue
        pq = line.pod_quarter or "(none)"
        prod = products.get(int(line.product_id))
        pl = (prod.product_line if prod and prod.product_line else None) or "(unknown)"
        cells.setdefault(pq, {})
        cells[pq][pl] = cells[pq].get(pl, 0.0) + usd
        row_totals[pq] = row_totals.get(pq, 0.0) + usd
        col_totals[pl] = col_totals.get(pl, 0.0) + usd
        grand += usd
    return {
        "case_id": case.id,
        "case_code": case.case_code,
        "roe_snapshot": float(case.roe_snapshot) if case.roe_snapshot is not None else None,
        "missing_roe": case_missing_roe(case),
        "cells": cells,
        "row_totals": row_totals,
        "col_totals": col_totals,
        "grand_total_usd": grand,
    }
