"""SQL for the few model rules that a column name cannot express.

The model file only names these; they are built here, in code, mirroring the owning service so
the compiler never reads an expression from configuration.

CPOR (``services/cpor/portfolio_intelligence.py`` and ``services/cpor/pivot.py``):

- cases: ``superseded_by_case_id IS NULL`` and ``where_commercial_intelligence()``
  (``intelligence_exclude IS false``), the portfolio service's own case filter, reused as is;
- lines: ``is_voided_line`` leaves out a line with ``voided_at``, and one whose remark carries ``[voided]`` or
  ``[split into layers]`` (its second clause is implied by the first and by the next rule), and
  the portfolio service leaves out a line whose ``float(estimate_qty or 0) <= 0``;
- support USD per line: ``counted_ttl_support_usd`` = stored ``ttl_support_usd``, else
  ``support_usd * estimate_qty`` when the estimate is not zero, else nothing;
- support ZAR per line: stored ``ttl_support``;
- both count support below zero as zero, by the one rule in ``pivot.py``.

``tests/test_query_model_rules.py`` checks the SQL against those Python functions row by row.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, case, func, literal, literal_column, or_
from sqlalchemy.sql import ColumnElement

# The remark markers is_voided_line looks for (services/cpor/pivot.py).
VOIDED_REMARK_MARKERS = ("[voided]", "[split into layers]")


def cpor_case_is_portfolio(case_t: Any) -> ColumnElement[bool]:
    """Non-superseded commercial case: the portfolio service's own case filter."""
    from app.services.cpor.intelligence_scope import where_commercial_intelligence

    # where_commercial_intelligence() is written against the mapped CporCase; rebind it to the
    # aliased table the compiler uses by reading its column name and comparison.
    crit = where_commercial_intelligence()
    col_name = crit.left.key  # intelligence_exclude
    return and_(case_t.c.superseded_by_case_id.is_(None), case_t.c[col_name].is_(False))


def cpor_line_not_voided(line_t: Any) -> ColumnElement[bool]:
    remark = func.coalesce(line_t.c.remark, literal_column("''"))
    conds = [func.strpos(remark, literal_column(f"'{m}'")) == 0 for m in VOIDED_REMARK_MARKERS]
    return and_(line_t.c.voided_at.is_(None), *conds)


def cpor_line_positive_estimate(line_t: Any) -> ColumnElement[bool]:
    return func.coalesce(line_t.c.estimate_qty, literal_column("0")) > 0


def cpor_portfolio_lines(aliases: dict[str, Any]) -> list[ColumnElement[bool]]:
    line_t = aliases["__base__"]
    case_t = aliases["case"]
    return [
        cpor_case_is_portfolio(case_t),
        cpor_line_not_voided(line_t),
        cpor_line_positive_estimate(line_t),
    ]


def cpor_line_support_usd(aliases: dict[str, Any]) -> ColumnElement[Any]:
    from app.services.cpor.pivot import counted_ttl_support_usd_sql

    return counted_ttl_support_usd_sql(aliases["__base__"], tenant=aliases["case"].c.tenant_id)


def cpor_line_support_zar(aliases: dict[str, Any]) -> ColumnElement[Any]:
    from app.services.cpor.pivot import counted_support_sql

    return counted_support_sql(aliases["__base__"], "ttl_support", tenant=aliases["case"].c.tenant_id)


def cpor_line_units_with_known_support(aliases: dict[str, Any]) -> ColumnElement[Any]:
    """Units sold on lines whose support is known: what support per unit sold divides by."""
    return case((cpor_line_support_usd(aliases).is_not(None), aliases["__base__"].c.result_qty), else_=None)


OPEN_MEASURE_RULES = frozenset({"shipment_open_quantity", "shipment_open_line"})


def shipment_open_counts(f: Any, twin: Any) -> ColumnElement[bool]:
    """An open line that still counts: no shipped twin, or a remainder above zero (D-0057, D-0065)."""
    is_open = func.lower(f.c.line_state) == "open_order"
    unpaired = and_(is_open, twin.c.fact_id.is_(None))
    return or_(unpaired, twin.c.counted_qty > 0)


def shipment_open_quantity(aliases: dict[str, Any]) -> ColumnElement[Any]:
    """Uncovered open units. A covered open line is 0. A partial line is its remainder."""
    f = aliases["__base__"]
    twin = aliases["__shipment_twin__"]
    is_open = func.lower(f.c.line_state) == "open_order"
    unpaired = and_(is_open, twin.c.fact_id.is_(None))
    return case((unpaired, f.c.quantity), (twin.c.counted_qty > 0, twin.c.counted_qty), else_=0)


def shipment_open_line(aliases: dict[str, Any]) -> ColumnElement[Any]:
    """1 when the open line counts, else 0. Summed, so a covered open line is not a line."""
    f = aliases["__base__"]
    twin = aliases["__shipment_twin__"]
    return case((shipment_open_counts(f, twin), literal(1)), else_=literal(0))


def lineup_current_cases(aliases: dict[str, Any]) -> list[ColumnElement[bool]]:
    """Current lineup cases, matching lineup_period_canonical: not cancelled or superseded."""
    case_t = aliases["case"]
    return [
        case_t.c.superseded_by_case_id.is_(None),
        case_t.c.commercial_status.notin_(("cancelled", "superseded")),
    ]


def shipment_live_lines(aliases: dict[str, Any]) -> list[ColumnElement[bool]]:
    """Inbound shipment facts that are not closed (the shared live-line rule, GOV-008 B1).

    A ``closed_*`` fact is history: it must not add to shipped quantity or lines, and a
    PO-less twin closed as ``closed_superseded`` must not count beside the fact that replaced it.
    """
    from app.services.shipment_live_line import live_line

    return [live_line(aliases["__base__"].c.line_state)]


MODEL_RULES = {
    "cpor_portfolio_lines": cpor_portfolio_lines,
    "lineup_current_cases": lineup_current_cases,
    "shipment_live_lines": shipment_live_lines,
}
MEASURE_RULES = {
    "cpor_line_support_usd": cpor_line_support_usd,
    "cpor_line_support_zar": cpor_line_support_zar,
    "cpor_line_units_with_known_support": cpor_line_units_with_known_support,
    "shipment_open_quantity": shipment_open_quantity,
    "shipment_open_line": shipment_open_line,
}
