"""Plan vs Executed intelligence read model (derived-on-read).

Aggregates reconcile_case product rows across linked lineup cases in a period range.
Uses the same per-product_line projection helpers as PO Management backlog — never
whole-case attribution when a BU filter is applied.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupCasePo
from app.models.dimensions import DimProduct
from app.services.commercial_planner.lineup_period_canonical import (
    active_lineup_case_filters,
    parse_period_filter_to_year_quarter,
    quarter_from_period_start,
    quarter_key_from_period_start,
)
from app.services.commercial_planner.lineup_po_reconciliation import UNITS_FLAGS, reconcile_cases
from app.services.commercial_planner.po_management import (
    canonical_product_line_code,
    coverage,
    product_row_matches_group_line,
)
from app.services.customer_reporting import reporting_customer_ids_select
from app.services.grid_fields import customer_labels
from app.services.imports.shipment_evidence_read import (
    apply_active_evidence_filter,
    shipment_evidence_read_model,
)

logger = logging.getLogger(__name__)

EV = shipment_evidence_read_model()
LINE_SHIPPED = "shipped"

RankBy = Literal["units", "value"]
ProductGroupBy = Literal["description", "sku", "sales_model"]

# BACKLOG-066: duplicate-ingestion periods — detected at read time via check_lineup_duplicate_ingestion.

_BUCKET_EXECUTED = ("matched", "short", "over")
_BUCKET_OFF_PLAN = ("unplanned", "amended")
_BUCKET_PENDING = ("unshipped",)

# A1-07 — minimum in-plan lines before a product-line bias bucket is displayed
# when the rows carry no quarter (legacy grain). With quarters, display waits
# for closed quarters instead.
VOLUME_BIAS_MIN_LINES = 3
BIAS_SHOW_CLOSED_QUARTERS = 6
BIAS_APPLY_CLOSED_QUARTERS = 8


def scorecard_tie_out_fields(scorecard: dict[str, Any]) -> dict[str, Any]:
    """Normalized KPI slice for golden tie-out assertions."""
    return {
        "planned_units": scorecard["planned_units"],
        "shipped_units_in_plan": scorecard["shipped_units_in_plan"],
        "pipeline_units_in_plan": scorecard["pipeline_units_in_plan"],
        "fill_rate": scorecard["fill_rate"],
        "short_exposure_units": scorecard["short_exposure_units"],
        "deal_stock_units": scorecard["deal_stock_units"],
        "over_plan_intake_units": scorecard.get("over_plan_intake_units", scorecard["deal_stock_units"]),
        "unplanned_intake_units": scorecard["unplanned_intake_units"],
        "no_po_blind_spot": scorecard["no_po_blind_spot"],
    }


def resolve_product_display(row: dict[str, Any], group_by: ProductGroupBy = "description") -> dict[str, Any]:
    """Human-readable product primary/secondary — description → sales_model → SKU; never bare internal id."""
    description = (
        (row.get("product_marketing_name") or row.get("product_description") or row.get("product_name") or "")
        .strip()
    )
    sales_model = (row.get("product_sales_model") or "").strip()
    sku = (row.get("product_sku") or "").strip()
    label_fallback = not bool(description)

    if group_by == "sku":
        primary = sku or sales_model or description or "—"
        secondary_parts = [p for p in (description, sales_model) if p and p != primary]
        return {
            "entity_primary": primary,
            "entity_secondary": " · ".join(secondary_parts) if secondary_parts else None,
            "label_fallback": not description and not sales_model,
        }
    if group_by == "sales_model":
        primary = sales_model or description or sku or "Unspecified sales model"
        secondary_parts = [p for p in (description, sku) if p and p != primary]
        return {
            "entity_primary": primary,
            "entity_secondary": " · ".join(secondary_parts) if secondary_parts else None,
            "label_fallback": not description,
        }
    primary = description or sales_model or sku or "—"
    if not description:
        label_fallback = True
    secondary_parts = [p for p in (sales_model, sku) if p]
    return {
        "entity_primary": primary,
        "entity_secondary": " · ".join(secondary_parts) if secondary_parts else None,
        "label_fallback": label_fallback,
    }


def _product_lens_key_label(row: dict[str, Any], group_by: ProductGroupBy) -> tuple[Any, str]:
    """Product exception lens grouping key + human-readable label."""
    display = resolve_product_display(row, group_by)
    pid = row.get("product_id")
    if group_by == "sku":
        return pid, display["entity_primary"]
    if group_by == "sales_model":
        sm = (row.get("product_sales_model") or "").strip() or "Unspecified sales model"
        return sm, display["entity_primary"]
    return pid, display["entity_primary"]


async def _attach_product_catalog_fields(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    pids = sorted({int(r["product_id"]) for r in rows if r.get("product_id") is not None})
    if not pids:
        return
    catalog: dict[int, dict[str, Any]] = {}
    for pid, sku, smn, name, mname in (
        await db.execute(
            select(
                DimProduct.id,
                DimProduct.sku,
                DimProduct.sales_model_name,
                DimProduct.name,
                DimProduct.marketing_name,
            ).where(DimProduct.id.in_(pids))
        )
    ).all():
        catalog[int(pid)] = {
            "product_sku": str(sku) if sku else None,
            "product_sales_model": str(smn).strip() if smn else None,
            "product_description": str(name) if name else None,
            "product_marketing_name": str(mname).strip() if mname else None,
        }
    for row in rows:
        meta = catalog.get(int(row["product_id"])) if row.get("product_id") is not None else None
        if meta:
            row.update(meta)


def _period_ordinal(year: int, quarter: int) -> int:
    return year * 4 + quarter


def _period_in_range(
    year: int,
    quarter: int,
    *,
    from_year: int | None,
    from_quarter: int | None,
    to_year: int | None,
    to_quarter: int | None,
) -> bool:
    o = _period_ordinal(year, quarter)
    if from_year is not None and from_quarter is not None:
        if o < _period_ordinal(from_year, from_quarter):
            return False
    if to_year is not None and to_quarter is not None:
        if o > _period_ordinal(to_year, to_quarter):
            return False
    return True


def _parse_period_bounds(
    period_from: str | None,
    period_to: str | None,
) -> tuple[int | None, int | None, int | None, int | None]:
    fy, fq = parse_period_filter_to_year_quarter(period_from)
    ty, tq = parse_period_filter_to_year_quarter(period_to)
    return fy, fq, ty, tq


async def enumerate_available_periods(db: AsyncSession) -> list[dict[str, Any]]:
    """Full period history — same observed-PO quarter span as PO Management coverage groups."""
    cov = await coverage(db)
    return periods_from_coverage(cov)


def periods_from_coverage(cov: dict[str, Any]) -> list[dict[str, Any]]:
    if cov.get("data_unavailable"):
        return []
    seen: dict[tuple[int, int], str] = {}
    for g in cov.get("groups") or []:
        y, q = int(g.get("year") or 0), int(g.get("quarter") or 0)
        if y == 0:
            continue
        seen.setdefault((y, q), str(g["quarter_label"]))
    return [
        {"year": y, "quarter": q, "label": lbl}
        for (y, q), lbl in sorted(seen.items(), key=lambda kv: _period_ordinal(kv[0][0], kv[0][1]), reverse=True)
    ]


def resolve_default_period(
    all_periods: list[dict[str, Any]],
    *,
    coverage_groups: list[dict[str, Any]] | None = None,
    lineup_linked_quarters: set[tuple[int, int]] | None = None,
) -> str | None:
    """Latest period with lineup↔PO reconciliation, else latest observed coverage quarter.

    Prefer ``lineup_linked_quarters`` (cases with linked POs, keyed by
    ``inferred_period_start``). Coverage ``linked_po_count`` alone is insufficient: a PO
    observed in 26Q3 can be linked to a 26Q2 lineup and falsely mark 26Q3 as default.
    """
    if not all_periods:
        return None
    linked_quarters: set[tuple[int, int]] = set(lineup_linked_quarters or ())
    if not linked_quarters:
        for g in coverage_groups or []:
            linked_n = int(g.get("linked_po_count") or 0)
            if linked_n <= 0:
                continue
            status = g.get("status")
            if status is not None and status != "linked":
                continue
            linked_quarters.add((int(g["year"]), int(g["quarter"])))
    for p in all_periods:
        key = (int(p["year"]), int(p["quarter"]))
        if key in linked_quarters:
            return str(p["label"])
    return str(all_periods[0]["label"])


async def lineup_linked_year_quarters(db: AsyncSession) -> set[tuple[int, int]]:
    """Year/quarter keys for active lineup cases that have at least one linked PO."""
    rows = (
        await db.execute(
            select(CommercialLineupCase.inferred_period_start)
            .join(
                CommercialLineupCasePo,
                CommercialLineupCasePo.case_id == CommercialLineupCase.id,
            )
            .where(
                *active_lineup_case_filters(),
                CommercialLineupCase.inferred_period_start.is_not(None),
            )
            .distinct()
        )
    ).scalars().all()
    out: set[tuple[int, int]] = set()
    for ps in rows:
        if ps is None:
            continue
        out.add(quarter_from_period_start(ps))
    return out


def _period_slots_in_range(
    all_periods: list[dict[str, Any]],
    *,
    period_from: str | None,
    period_to: str | None,
) -> list[tuple[int, int, str]]:
    fy, fq, ty, tq = _parse_period_bounds(period_from, period_to)
    slots: list[tuple[int, int, str]] = []
    for p in all_periods:
        y, q, lbl = int(p["year"]), int(p["quarter"]), str(p["label"])
        if _period_in_range(y, q, from_year=fy, from_quarter=fq, to_year=ty, to_quarter=tq):
            slots.append((y, q, lbl))
    return sorted(slots, key=lambda x: _period_ordinal(x[0], x[1]))


def _row_value_for_rank(row: dict[str, Any], *, rank_by: RankBy, field: str) -> float:
    """Rank metric in units mode only; value ranking uses ``_row_plan_value_for_field`` via buckets."""
    if rank_by == "units":
        if field == "short":
            return max(float(row.get("planned_units") or 0) - float(row.get("shipped_units") or 0), 0)
        if field == "over":
            return max(float(row.get("shipped_units") or 0) - float(row.get("planned_units") or 0), 0)
        if field == "unplanned":
            return float(row.get("shipped_units") or 0)
        if field == "no_po":
            return float(row.get("planned_units") or 0)
    plan = _row_plan_value_for_field(row, field)
    return plan if plan is not None else 0.0


def _row_plan_value_for_field(row: dict[str, Any], field: str) -> float | None:
    """Plan-currency exposure for an exception row — ``None`` when bridge absent (never units)."""
    val = row.get("value") or {}
    if field == "short":
        p = float(row.get("planned_units") or 0)
        s = float(row.get("shipped_units") or 0)
        units = max(p - s, 0)
        if p <= 0 or units <= 0:
            return None
        pv = val.get("planned_value_plan")
        if pv is None:
            return None
        fpv = float(pv)
        if fpv <= 0:
            return None
        return fpv * (units / p)
    if field == "over":
        p = float(row.get("planned_units") or 0)
        s = float(row.get("shipped_units") or 0)
        units = max(s - p, 0)
        if units <= 0 or s <= 0:
            return None
        sv = val.get("shipped_value_plan")
        if sv is None:
            return None
        return float(sv) * (units / s)
    if field == "unplanned":
        s = float(row.get("shipped_units") or 0)
        if s <= 0:
            return None
        sv = val.get("shipped_value_plan")
        if sv is None:
            return None
        return float(sv)
    if field == "no_po":
        p = float(row.get("planned_units") or 0)
        if p <= 0:
            return None
        pv = val.get("planned_value_plan")
        if pv is None:
            return None
        fpv = float(pv)
        return fpv if fpv > 0 else None
    return None


def _row_cost_value_for_field(row: dict[str, Any], field: str) -> float | None:
    """Cost-currency exposure — ``None`` when bridge absent (never units, never plan fallback)."""
    val = row.get("value") or {}
    if field == "short":
        p = float(row.get("planned_units") or 0)
        s = float(row.get("shipped_units") or 0)
        units = max(p - s, 0)
        if p <= 0 or units <= 0:
            return None
        pv = val.get("planned_value_cost")
        if pv is None:
            return None
        fpv = float(pv)
        if fpv <= 0:
            return None
        return fpv * (units / p)
    if field == "over":
        p = float(row.get("planned_units") or 0)
        s = float(row.get("shipped_units") or 0)
        units = max(s - p, 0)
        if units <= 0 or s <= 0:
            return None
        sv = val.get("shipped_value_cost")
        if sv is None:
            return None
        return float(sv) * (units / s)
    if field == "unplanned":
        s = float(row.get("shipped_units") or 0)
        if s <= 0:
            return None
        sv = val.get("shipped_value_cost")
        if sv is None:
            return None
        return float(sv)
    if field == "no_po":
        p = float(row.get("planned_units") or 0)
        if p <= 0:
            return None
        pv = val.get("planned_value_cost")
        if pv is None:
            return None
        fpv = float(pv)
        return fpv if fpv > 0 else None
    return None


def compute_scorecard_from_execution_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure KPI aggregation per PLAN_VS_EXECUTED_SPEC §5."""
    in_plan = [r for r in rows if float(r.get("planned_units") or 0) > 0]
    off_plan = [
        r
        for r in rows
        if float(r.get("planned_units") or 0) == 0 and float(r.get("shipped_units") or 0) > 0
    ]

    sum_p = sum(float(r["planned_units"]) for r in in_plan)
    sum_s_in_plan = sum(float(r["shipped_units"]) for r in in_plan)
    sum_s_all = sum(float(r.get("shipped_units") or 0) for r in rows)
    sum_min = sum(min(float(r["shipped_units"]), float(r["planned_units"])) for r in in_plan)

    fill_rate = sum_min / sum_p if sum_p > 0 else None
    line_hit_rate = (
        sum(1 for r in in_plan if float(r["shipped_units"]) >= float(r["planned_units"])) / len(in_plan)
        if in_plan
        else None
    )

    short_units = sum(max(float(r["planned_units"]) - float(r["shipped_units"]), 0) for r in in_plan)
    deal_stock_units = sum(max(float(r["shipped_units"]) - float(r["planned_units"]), 0) for r in in_plan)
    unplanned_units = sum(float(r["shipped_units"]) for r in off_plan)

    no_po_rows = [r for r in in_plan if r.get("awaiting_po")]
    no_po_line_count = len(no_po_rows)
    no_po_units = sum(float(r["planned_units"]) for r in no_po_rows)

    # Pipeline (open_order) is forward/inbound, never in fill. Tile = open_order units on
    # in-plan rows. Pending split: an in-plan line with nothing shipped is "inbound/pipeline"
    # when it has open_order inbound, else "cold". See PLAN_VS_EXECUTED_SHIPPED_TAXONOMY.md.
    pipeline_units_in_plan = sum(float(r.get("pipeline_units") or 0) for r in in_plan)
    pending_rows = [r for r in in_plan if float(r.get("shipped_units") or 0) == 0]
    inbound_pipeline_rows = [r for r in pending_rows if float(r.get("pipeline_units") or 0) > 0]
    cold_rows = [r for r in pending_rows if float(r.get("pipeline_units") or 0) == 0]

    short_value_plan = 0.0
    deal_stock_value_plan = 0.0
    unplanned_value_plan = 0.0
    no_po_value_plan = 0.0
    planned_value_plan = 0.0
    shipped_value_plan = 0.0
    shipped_value_cost = 0.0
    fx_partial = False

    for r in in_plan:
        p = float(r["planned_units"])
        s = float(r["shipped_units"])
        val = r.get("value") or {}
        pv = float(val.get("planned_value_plan") or 0)
        planned_value_plan += pv
        shipped_value_cost += float(val.get("shipped_value_cost") or 0)
        if val.get("value_status") != "ok":
            fx_partial = True
        sv_plan = val.get("shipped_value_plan")
        if sv_plan is not None:
            shipped_value_plan += float(sv_plan)
            if p > 0:
                short_u = max(p - s, 0)
                if short_u > 0:
                    short_value_plan += float(sv_plan) * (short_u / s) if s > 0 else pv * (short_u / p)
                over_u = max(s - p, 0)
                if over_u > 0:
                    deal_stock_value_plan += float(sv_plan) * (over_u / s)
        else:
            fx_partial = True
        if r.get("awaiting_po"):
            no_po_value_plan += pv

    for r in off_plan:
        val = r.get("value") or {}
        shipped_value_cost += float(val.get("shipped_value_cost") or 0)
        sv_plan = val.get("shipped_value_plan")
        if sv_plan is not None:
            unplanned_value_plan += float(sv_plan)
            shipped_value_plan += float(sv_plan)
        else:
            fx_partial = True

    flag_summary = {f: 0 for f in UNITS_FLAGS if f != "po_no_match"}
    awaiting_po_line_count = 0
    for r in rows:
        flag = r.get("units_flag")
        if flag in flag_summary:
            flag_summary[flag] += 1
        if r.get("awaiting_po") and float(r.get("planned_units") or 0) > 0:
            awaiting_po_line_count += 1

    buckets = {
        "executed_vs_plan": sum(flag_summary.get(f, 0) for f in _BUCKET_EXECUTED),
        "off_plan": sum(flag_summary.get(f, 0) for f in _BUCKET_OFF_PLAN),
        "pending": flag_summary.get("unshipped", 0) + awaiting_po_line_count,
    }

    return {
        "fill_rate": fill_rate,
        "line_hit_rate": line_hit_rate,
        "planned_units": sum_p,
        "shipped_units_in_plan": sum_s_in_plan,
        "shipped_units_total": sum_s_all,
        "pipeline_units_in_plan": pipeline_units_in_plan,
        "short_exposure_units": short_units,
        "deal_stock_units": deal_stock_units,
        "over_plan_intake_units": deal_stock_units,  # A1-02 rename alias (API key + UI label)
        "unplanned_intake_units": unplanned_units,
        "no_po_blind_spot": {
            "line_count": no_po_line_count,
            "planned_units": no_po_units,
            "planned_value_plan": no_po_value_plan,
        },
        "pending_split": {
            "inbound_pipeline_lines": len(inbound_pipeline_rows),
            "inbound_pipeline_units": sum(float(r.get("pipeline_units") or 0) for r in inbound_pipeline_rows),
            "cold_lines": len(cold_rows),
            "cold_planned_units": sum(float(r["planned_units"]) for r in cold_rows),
        },
        "value": {
            "planned_value_plan": planned_value_plan,
            "shipped_value_plan": shipped_value_plan,
            "shipped_value_cost": shipped_value_cost,
            "short_exposure_value_plan": short_value_plan,
            "deal_stock_value_plan": deal_stock_value_plan,
            "over_plan_intake_value_plan": deal_stock_value_plan,
            "unplanned_intake_value_plan": unplanned_value_plan,
            "fx_partial": fx_partial,
        },
        "flag_summary": flag_summary,
        "buckets": buckets,
        "awaiting_po_line_count": awaiting_po_line_count,
    }


def _quarter_key_from_date(d: date | None) -> str | None:
    if d is None:
        return None
    return quarter_key_from_period_start(d)


def shift_quarter(year: int, quarter: int, delta: int) -> tuple[int, int]:
    idx = year * 4 + (quarter - 1) + delta
    return idx // 4, (idx % 4) + 1


def quarter_is_closed(year: int, quarter: int, *, today: date | None = None) -> bool:
    """A quarter is closed one quarter after it ends (the start of the quarter two ahead)."""
    today = today or date.today()
    close_year, close_quarter = shift_quarter(year, quarter, 2)
    close_on = date(close_year, 3 * (close_quarter - 1) + 1, 1)
    return today >= close_on


def _bias_product_line(row: dict[str, Any]) -> str:
    product_line = str(row.get("product_line") or "").strip()
    if product_line:
        return product_line
    label = str(row.get("business_unit_label") or "").strip()
    return label or "(unassigned)"


def _scored_shipped_units(row: dict[str, Any]) -> tuple[float, bool]:
    """Late shipments score in the ship quarter: they do not fill the plan quarter."""
    shipped = float(row.get("shipped_units") or 0)
    plan_ord = row.get("plan_quarter_ordinal")
    ship_ord = row.get("ship_quarter_ordinal")
    late = plan_ord is not None and ship_ord is not None and int(ship_ord) > int(plan_ord)
    if late:
        return 0.0, True
    return shipped, False


def compute_volume_bias(
    rows: list[dict[str, Any]],
    *,
    min_lines: int = VOLUME_BIAS_MIN_LINES,
    today: date | None = None,
) -> dict[str, Any]:
    """Mean signed (scored shipped − planned) / planned by product line.

    Excludes planned = 0. A late shipment (ship quarter after plan quarter) scores
    as unfilled on the plan quarter. When rows carry a year and quarter, a product
    line is shown only after 6 closed quarters and may change a buy plan only after 8.
    When they do not, the legacy minimum line count applies and the bias does not
    change a buy plan. PM buckets follow the product line when the tenant profile
    says business_line.
    """
    from app.services import commercial_tenant_profile as tenant_profile

    excluded_zero_plan = sum(1 for r in rows if float(r.get("planned_units") or 0) <= 0)
    in_plan = [r for r in rows if float(r.get("planned_units") or 0) > 0]

    by_line: dict[str, list[float]] = defaultdict(list)
    periods: dict[str, set[tuple[int, int]]] = defaultdict(set)
    late_lines: dict[str, int] = defaultdict(int)
    for r in in_plan:
        planned = float(r["planned_units"])
        scored, late = _scored_shipped_units(r)
        product_line = _bias_product_line(r)
        by_line[product_line].append((scored - planned) / planned)
        if late:
            late_lines[product_line] += 1
        year, quarter = r.get("year"), r.get("quarter")
        if year is not None and quarter is not None:
            periods[product_line].add((int(year), int(quarter)))

    bu_out: list[dict[str, Any]] = []
    suppressed = 0
    for product_line, biases in sorted(
        by_line.items(), key=lambda kv: -abs(sum(kv[1]) / len(kv[1])) if kv[1] else 0
    ):
        n = len(biases)
        period_set = periods[product_line]
        closed_quarters = (
            sum(1 for year, quarter in period_set if quarter_is_closed(year, quarter, today=today))
            if period_set
            else None
        )
        if closed_quarters is None:
            if n < min_lines:
                suppressed += 1
                continue
            applies_to_buy_plan = False
        elif closed_quarters < BIAS_SHOW_CLOSED_QUARTERS:
            suppressed += 1
            continue
        else:
            applies_to_buy_plan = closed_quarters >= BIAS_APPLY_CLOSED_QUARTERS
        mean_bias = sum(biases) / n
        bu_out.append(
            {
                "bu": product_line,
                "product_line": product_line,
                "line_count": n,
                "closed_quarters": closed_quarters,
                "late_lines_not_filling_plan_quarter": late_lines[product_line],
                "mean_signed_bias": mean_bias,
                "direction": "over" if mean_bias > 0 else ("under" if mean_bias < 0 else "flat"),
                "applies_to_buy_plan": applies_to_buy_plan,
            }
        )

    mode = tenant_profile.PM_ATTRIBUTION_MODE
    if mode == "business_line":
        by_pm = [
            {
                "pm": b["bu"],
                "line_count": b["line_count"],
                "mean_signed_bias": b["mean_signed_bias"],
                "direction": b["direction"],
            }
            for b in bu_out
        ]
        pm_attribution = "business_line"
        pm_reason = (
            "Bias follows the product line. Shown after 6 closed quarters; it may change a buy plan after 8."
        )
    elif mode == "person_field":
        by_pm = []
        pm_attribution = "unavailable"
        pm_reason = (
            "Tenant profile pm_attribution_mode=person_field but no person PM field "
            "is mapped on lineup case/line yet."
        )
    else:
        by_pm = []
        pm_attribution = "none"
        pm_reason = "Tenant profile pm_attribution_mode=none; PM volume bias not computed."

    return {
        "min_lines": min_lines,
        "excluded_zero_plan_lines": excluded_zero_plan,
        "suppressed_below_min_lines": suppressed,
        "by_bu": bu_out,
        "by_pm": by_pm,
        "pm_attribution": pm_attribution,
        "pm_attribution_reason": pm_reason,
        "formula": "mean((scored shipped - planned) / planned) by product line; late shipment scores in the ship quarter; show after 6 closed quarters; buy plan after 8",
    }


def buy_plan_bias_factors(volume_bias: dict[str, Any]) -> dict[str, float]:
    """Bias a buy plan may apply. Display-only lines (under 8 closed quarters) are omitted."""
    factors: dict[str, float] = {}
    for item in volume_bias.get("by_bu") or []:
        if not item.get("applies_to_buy_plan"):
            continue
        bu = item.get("bu")
        if bu is None:
            continue
        factors[str(bu)] = float(item.get("mean_signed_bias") or 0)
    return factors


def compute_slip_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A1-08 — mean signed quarter delta (ship quarter − plan quarter); ship date not POD."""
    deltas: list[int] = []
    missing_ship_date = 0
    for r in rows:
        if float(r.get("shipped_units") or 0) <= 0:
            continue
        if float(r.get("planned_units") or 0) <= 0:
            continue
        plan_ord = r.get("plan_quarter_ordinal")
        ship_ord = r.get("ship_quarter_ordinal")
        if plan_ord is None or ship_ord is None:
            missing_ship_date += 1
            continue
        deltas.append(int(ship_ord) - int(plan_ord))

    mean_delta = (sum(deltas) / len(deltas)) if deltas else None
    return {
        "line_count_with_ship_date": len(deltas),
        "lines_missing_ship_date": missing_ship_date,
        "mean_signed_quarter_delta": mean_delta,
        "direction": (
            None
            if mean_delta is None
            else ("later" if mean_delta > 0 else ("earlier" if mean_delta < 0 else "on_plan_quarter"))
        ),
        "uses": "ship_confirm_date then schedule_ship_date — never pod_date",
        "formula": "mean(ship_quarter_ordinal - plan_quarter_ordinal) on in-plan shipped lines",
    }


async def _ship_dates_for_cases(
    db: AsyncSession, case_ids: list[int]
) -> dict[tuple[int, int], date]:
    """Earliest ship date per case and product. Used when reconcile did not capture one."""
    links = (
        await db.execute(
            select(CommercialLineupCasePo.case_id, CommercialLineupCasePo.purchase_order_id).where(
                CommercialLineupCasePo.case_id.in_(case_ids)
            )
        )
    ).all()
    all_po_ids = {int(po_id) for _case_id, po_id in links}
    found: dict[tuple[int, int], date] = {}
    if not all_po_ids:
        return found
    ship_anchor = func.coalesce(EV.ship_confirm_date, EV.schedule_ship_date)
    ship_rows = (
        await db.execute(
            apply_active_evidence_filter(
                select(
                    CommercialLineupCasePo.case_id,
                    EV.product_id,
                    func.min(ship_anchor),
                )
                .join(
                    CommercialLineupCasePo,
                    CommercialLineupCasePo.purchase_order_id == EV.purchase_order_id,
                )
                .where(
                    CommercialLineupCasePo.case_id.in_(case_ids),
                    EV.purchase_order_id.in_(list(all_po_ids)),
                    EV.product_id.isnot(None),
                    EV.line_state == LINE_SHIPPED,
                    ship_anchor.isnot(None),
                )
                .group_by(CommercialLineupCasePo.case_id, EV.product_id),
                model=EV,
            )
        )
    ).all()
    for case_id, product_id, first_ship in ship_rows:
        if case_id is None or product_id is None or first_ship is None:
            continue
        found[(int(case_id), int(product_id))] = first_ship
    return found


async def attach_ship_quarters(db: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Mutate rows with first ship date / quarter (ship date, not POD) for slip."""
    prefetched = bool(rows) and all("_ship_date_prefetched" in r for r in rows)
    ship_date_by_case_product: dict[tuple[int, int], date] = {}
    if prefetched:
        for r in rows:
            raw = r.pop("_prefetched_ship_date", None)
            r.pop("_ship_date_prefetched", None)
            case_id = r.get("case_id")
            product_id = r.get("product_id")
            if raw is not None and case_id is not None and product_id is not None:
                ship_date_by_case_product[(int(case_id), int(product_id))] = raw
    else:
        case_ids = sorted({int(r["case_id"]) for r in rows if r.get("case_id") is not None})
        if not case_ids:
            return
        ship_date_by_case_product = await _ship_dates_for_cases(db, case_ids)

    for r in rows:
        case_id = r.get("case_id")
        product_id = r.get("product_id")
        year, quarter = r.get("year"), r.get("quarter")
        if year is not None and quarter is not None:
            r["plan_quarter_ordinal"] = _period_ordinal(int(year), int(quarter))
        else:
            r["plan_quarter_ordinal"] = None
        first = None
        if case_id is not None and product_id is not None:
            first = ship_date_by_case_product.get((int(case_id), int(product_id)))
        r["first_ship_date"] = first.isoformat() if first else None
        ship_q = _quarter_key_from_date(first)
        r["ship_quarter_label"] = ship_q
        if first is not None:
            sy, sq = quarter_from_period_start(first)
            r["ship_quarter_ordinal"] = _period_ordinal(sy, sq)
        else:
            r["ship_quarter_ordinal"] = None


def _enrich_execution_row(
    product_row: dict[str, Any],
    *,
    case_id: int,
    year: int,
    quarter: int,
    quarter_label: str,
    customer_labels: dict[int | None, str],
) -> dict[str, Any]:
    cust_id = product_row.get("customer_id")
    bu = canonical_product_line_code(product_row.get("product_line"), product_row.get("business_unit"))
    return {
        **product_row,
        "case_id": case_id,
        "year": year,
        "quarter": quarter,
        "quarter_label": quarter_label,
        "business_unit_label": bu,
        "customer_label": customer_labels.get(cust_id)
        or ("Unattributed" if cust_id is None else f"Customer #{cust_id}"),
    }


async def _linked_cases(db: AsyncSession) -> list[CommercialLineupCase]:
    rows = (
        await db.execute(
            select(CommercialLineupCase)
            .join(CommercialLineupCasePo, CommercialLineupCasePo.case_id == CommercialLineupCase.id)
            .where(*active_lineup_case_filters())
            .distinct()
        )
    ).scalars().all()
    return list(rows)


UNATTRIBUTED_LABEL = "Unattributed"


def apply_reporting_only(rows: list[dict[str, Any]], reporting_ids: set[int]) -> list[dict[str, Any]]:
    """Keep execution rows of reporting customers, plus the rows that have no customer.

    Rows of a customer that is not reporting are dropped (the shared definition in
    ``customer_reporting``). Rows with NO customer are not dropped and not mixed into a
    customer: they are kept as they are, labelled ``Unattributed``, so the screen shows them as
    ONE separate line.
    """
    kept: list[dict[str, Any]] = []
    for row in rows:
        cid = row.get("customer_id")
        if cid is None:
            kept.append({**row, "customer_label": UNATTRIBUTED_LABEL})
        elif int(cid) in reporting_ids:
            kept.append(row)
    return kept


async def collect_execution_rows(
    db: AsyncSession,
    *,
    period_from: str | None = None,
    period_to: str | None = None,
    product_line: str | None = None,
    reporting_only: bool = False,
    include_ship_dates: bool = False,
) -> list[dict[str, Any]]:
    """Union reconcile_case product rows for linked cases in the period range.

    Every in-range case is reconciled in ONE batched call (``reconcile_cases``), not one
    multi-query reconciliation per case.

    ``reporting_only`` (opt-in, default off) keeps only the rows of reporting customers
    (``customer_reporting``: reports expected and not merged away) plus the customer-less rows as
    one ``Unattributed`` line (see ``apply_reporting_only``).
    """
    fy, fq, ty, tq = _parse_period_bounds(period_from, period_to)
    out: list[dict[str, Any]] = []

    in_range: list[tuple[Any, int, int]] = []
    for case in await _linked_cases(db):
        if case.inferred_period_start is None:
            continue
        year, quarter = quarter_from_period_start(case.inferred_period_start)
        if not _period_in_range(year, quarter, from_year=fy, from_quarter=fq, to_year=ty, to_quarter=tq):
            continue
        in_range.append((case, year, quarter))
    if not in_range:
        return out
    try:
        known_ship_dates: dict[tuple[int, int], Any] | None = {} if include_ship_dates else None
        recon_by_case = await reconcile_cases(
            db,
            [int(case.id) for case, _y, _q in in_range],
            ship_dates_out=known_ship_dates,
        )
    except Exception:
        logger.exception("plan_vs_executed reconcile_cases failed")
        recon_by_case = {}
        known_ship_dates = None

    for case, year, quarter in in_range:
        quarter_label = quarter_key_from_period_start(case.inferred_period_start)
        recon = recon_by_case.get(int(case.id))
        if recon is None or recon.get("data_unavailable"):
            continue

        label_by_customer = {cs.get("customer_id"): cs.get("label") for cs in (recon.get("customers") or [])}
        products = list(recon.get("products") or [])
        if product_line:
            products = [p for p in products if product_row_matches_group_line(p, product_line)]

        for row in products:
            if float(row.get("planned_units") or 0) == 0 and float(row.get("shipped_units") or 0) == 0:
                continue
            enriched = _enrich_execution_row(
                row,
                case_id=int(case.id),
                year=year,
                quarter=quarter,
                quarter_label=quarter_label,
                customer_labels=label_by_customer,
            )
            if known_ship_dates is not None:
                product_id = row.get("product_id")
                enriched["_ship_date_prefetched"] = True
                enriched["_prefetched_ship_date"] = (
                    known_ship_dates.get((int(case.id), int(product_id)))
                    if product_id is not None
                    else None
                )
            out.append(enriched)
    if reporting_only:
        reporting_ids = {int(c) for c in (await db.execute(reporting_customer_ids_select())).scalars().all()}
        out = apply_reporting_only(out, reporting_ids)
    await _attach_product_catalog_fields(db, out)
    return out


def _aggregate_exceptions(
    rows: list[dict[str, Any]],
    *,
    rank_by: RankBy,
    product_group_by: ProductGroupBy = "description",
) -> dict[str, list[dict[str, Any]]]:
    """Ranked exception lists for customer, product, and BU lenses (full list; UI paginates)."""

    def _bucket() -> dict[str, Any]:
        return {
            "units": 0.0,
            "value": 0.0,
            "value_n": 0,
            "value_cost": 0.0,
            "value_cost_n": 0,
            "label": "",
            "entity_primary": "",
            "entity_secondary": None,
            "label_fallback": False,
            "line_count": 0,
            "customer_id": None,
            "product_id": None,
            "sales_model": None,
            "business_unit_label": None,
        }

    def _add_values(
        bucket: dict[Any, dict[str, Any]],
        key: Any,
        row: dict[str, Any],
        cat_field: str,
    ) -> None:
        pv = _row_plan_value_for_field(row, cat_field)
        if pv is not None:
            bucket[key]["value"] += pv
            bucket[key]["value_n"] += 1
        vc = _row_cost_value_for_field(row, cat_field)
        if vc is not None:
            bucket[key]["value_cost"] += vc
            bucket[key]["value_cost_n"] += 1

    def _lens_agg(
        key_fn,
        label_fn,
        meta_fn,
    ) -> dict[str, list[dict[str, Any]]]:
        short: dict[Any, dict[str, Any]] = defaultdict(_bucket)
        over: dict[Any, dict[str, Any]] = defaultdict(_bucket)
        unplanned: dict[Any, dict[str, Any]] = defaultdict(_bucket)
        no_po: dict[Any, dict[str, Any]] = defaultdict(_bucket)

        for r in rows:
            p = float(r.get("planned_units") or 0)
            s = float(r.get("shipped_units") or 0)
            key = key_fn(r)
            lbl = label_fn(r)
            meta = meta_fn(r, key)
            display = meta.pop("_display", None)
            if display:
                entity_primary = display["entity_primary"]
                entity_secondary = display.get("entity_secondary")
                label_fallback = bool(display.get("label_fallback"))
            else:
                entity_primary = lbl
                entity_secondary = meta.get("business_unit_label")
                label_fallback = False

            if p > 0:
                short_u = max(p - s, 0)
                if short_u > 0:
                    short[key]["units"] += short_u
                    _add_values(short, key, r, "short")
                    short[key]["label"] = entity_primary
                    short[key]["entity_primary"] = entity_primary
                    short[key]["entity_secondary"] = entity_secondary
                    short[key]["label_fallback"] = label_fallback
                    short[key].update({k: v for k, v in meta.items() if v is not None})
                over_u = max(s - p, 0)
                if over_u > 0:
                    over[key]["units"] += over_u
                    _add_values(over, key, r, "over")
                    over[key]["label"] = entity_primary
                    over[key]["entity_primary"] = entity_primary
                    over[key]["entity_secondary"] = entity_secondary
                    over[key]["label_fallback"] = label_fallback
                    over[key].update({k: v for k, v in meta.items() if v is not None})
                if r.get("awaiting_po"):
                    no_po[key]["units"] += p
                    _add_values(no_po, key, r, "no_po")
                    no_po[key]["line_count"] += 1
                    no_po[key]["label"] = entity_primary
                    no_po[key]["entity_primary"] = entity_primary
                    no_po[key]["entity_secondary"] = entity_secondary
                    no_po[key]["label_fallback"] = label_fallback
                    no_po[key].update({k: v for k, v in meta.items() if v is not None})
            elif s > 0:
                unplanned[key]["units"] += s
                _add_values(unplanned, key, r, "unplanned")
                unplanned[key]["label"] = entity_primary
                unplanned[key]["entity_primary"] = entity_primary
                unplanned[key]["entity_secondary"] = entity_secondary
                unplanned[key]["label_fallback"] = label_fallback
                unplanned[key].update({k: v for k, v in meta.items() if v is not None})

        def _ranked(d: dict[Any, dict[str, Any]], metric: str) -> list[dict[str, Any]]:
            if metric == "value":
                ranked = sorted(
                    d.items(),
                    key=lambda kv: (kv[1]["value_n"] > 0, kv[1]["value"]),
                    reverse=True,
                )
            else:
                ranked = sorted(d.items(), key=lambda kv: kv[1]["units"], reverse=True)
            out_items: list[dict[str, Any]] = []
            for k, v in ranked:
                if metric == "units" and v["units"] <= 0:
                    continue
                if metric == "value" and v["units"] <= 0:
                    continue
                out_items.append(
                    {
                        "key": k,
                        "label": v["label"],
                        "entity_primary": v.get("entity_primary") or v["label"],
                        "entity_secondary": v.get("entity_secondary"),
                        "label_fallback": bool(v.get("label_fallback")),
                        "units": v["units"],
                        "value_plan": v["value"] if v["value_n"] > 0 else None,
                        "value_cost": v["value_cost"] if v["value_cost_n"] > 0 else None,
                        "line_count": v.get("line_count") or 0,
                        "customer_id": v.get("customer_id"),
                        "product_id": v.get("product_id"),
                        "sales_model": v.get("sales_model"),
                        "business_unit_label": v.get("business_unit_label"),
                    }
                )
            return out_items

        metric = "value" if rank_by == "value" else "units"
        return {
            "short_ships": _ranked(short, metric),
            "over_ships": _ranked(over, metric),
            "unplanned_intake": _ranked(unplanned, metric),
            "no_po_blind_spots": _ranked(no_po, metric),
        }

    def _customer_meta(r: dict[str, Any], key: Any) -> dict[str, Any]:
        return {
            "customer_id": key if isinstance(key, int) else r.get("customer_id"),
            "business_unit_label": r.get("business_unit_label"),
            "_display": {
                "entity_primary": r.get("customer_label") or "Unattributed",
                "entity_secondary": None,
                "label_fallback": False,
            },
        }

    def _product_meta(r: dict[str, Any], key: Any) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "business_unit_label": r.get("business_unit_label"),
            "_display": resolve_product_display(r, product_group_by),
        }
        if product_group_by == "sales_model":
            meta["sales_model"] = key if isinstance(key, str) else r.get("product_sales_model")
        else:
            meta["product_id"] = key if isinstance(key, int) else r.get("product_id")
        return meta

    def _bu_meta(r: dict[str, Any], key: Any) -> dict[str, Any]:
        bu = key if isinstance(key, str) else r.get("business_unit_label")
        return {
            "business_unit_label": bu,
            "_display": {
                "entity_primary": bu or "Unspecified BU",
                "entity_secondary": None,
                "label_fallback": False,
            },
        }

    return {
        "customer": _lens_agg(
            lambda r: r.get("customer_id"),
            lambda r: r.get("customer_label") or "Unattributed",
            _customer_meta,
        ),
        "product": _lens_agg(
            lambda r: _product_lens_key_label(r, product_group_by)[0],
            lambda r: _product_lens_key_label(r, product_group_by)[1],
            _product_meta,
        ),
        "bu": _lens_agg(
            lambda r: r.get("business_unit_label"),
            lambda r: r.get("business_unit_label") or "Unclassified",
            _bu_meta,
        ),
    }


def _affected_duplicate_ingestion_labels(rows: list[dict[str, Any]], cluster_samples: list[dict[str, Any]]) -> list[str]:
    """Period labels in scope that still have active duplicate-ingestion clusters."""
    if not cluster_samples:
        return []
    from datetime import date

    affected_keys: set[tuple[int, int]] = set()
    for cluster in cluster_samples:
        ps = cluster.get("inferred_period_start")
        if not ps:
            continue
        try:
            d = date.fromisoformat(str(ps)[:10])
        except ValueError:
            continue
        affected_keys.add(quarter_from_period_start(d))
    return sorted(
        str(r["quarter_label"])
        for r in rows
        if (int(r["year"]), int(r["quarter"])) in affected_keys
    )


async def _load_duplicate_ingestion_samples(db: AsyncSession) -> list[dict[str, Any]]:
    from app.db.session_sync import SessionLocal
    from app.services.data_integrity_audit import check_lineup_duplicate_ingestion

    def _run() -> list[dict[str, Any]]:
        with SessionLocal() as sync_db:
            result = check_lineup_duplicate_ingestion(sync_db, sample_limit=500)
            return list(result.samples or [])

    return await asyncio.to_thread(_run)


async def _compute_trend(
    rows: list[dict[str, Any]],
    *,
    period_slots: list[tuple[int, int, str]],
) -> list[dict[str, Any]]:
    """Per-quarter scorecard series across the selected period range.

    ``rows`` are the execution rows already collected for the whole range (same period bounds and
    product-line filter), so each quarter is a partition of them; nothing is re-reconciled.
    """
    trend: list[dict[str, Any]] = []
    for year, quarter, label in period_slots:
        q_rows = [r for r in rows if r.get("year") == year and r.get("quarter") == quarter]
        sc = compute_scorecard_from_execution_rows(q_rows)
        trend.append(
            {
                "period_label": label,
                "year": year,
                "quarter": quarter,
                "fill_rate": sc["fill_rate"],
                "line_hit_rate": sc["line_hit_rate"],
                "planned_units": sc["planned_units"],
                "shipped_units_in_plan": sc["shipped_units_in_plan"],
                "pipeline_units_in_plan": sc["pipeline_units_in_plan"],
                "short_exposure_units": sc["short_exposure_units"],
                "deal_stock_units": sc["deal_stock_units"],
                "unplanned_intake_units": sc["unplanned_intake_units"],
                "no_po_planned_units": sc["no_po_blind_spot"]["planned_units"],
            }
        )
    return trend


def pve_drill_row_dict(
    r: dict[str, Any],
    display: dict[str, Any],
    customers: dict[int, tuple[str, str]],
) -> dict[str, Any]:
    """One drill row (grid ``pve.drill``). ``customer_label`` is the customer name; the code is its own key."""
    val = r.get("value") or {}
    cust_id = r.get("customer_id")
    code = customers.get(int(cust_id), (None, None))[0] if cust_id is not None else None
    return {
        "case_id": r.get("case_id"),
        "period_label": r.get("quarter_label"),
        "business_unit_label": r.get("business_unit_label"),
        "customer_id": cust_id,
        "customer_label": r.get("customer_label"),
        "customer_code": code,
        "product_id": r.get("product_id"),
        "product_name": r.get("product_name"),
        "product_sku": r.get("product_sku"),
        "product_description": r.get("product_description"),
        "product_marketing_name": r.get("product_marketing_name"),
        "product_sales_model": r.get("product_sales_model"),
        "entity_primary": display["entity_primary"],
        "entity_secondary": display.get("entity_secondary"),
        "label_fallback": display.get("label_fallback"),
        "planned_units": r.get("planned_units"),
        "shipped_units": r.get("shipped_units"),
        "pipeline_units": r.get("pipeline_units") or 0,
        "units_flag": r.get("units_flag"),
        "awaiting_po": r.get("awaiting_po"),
        "planned_value_plan": val.get("planned_value_plan"),
        "shipped_value_plan": val.get("shipped_value_plan"),
        "shipped_value_cost": val.get("shipped_value_cost"),
        "value": val,
    }


async def plan_vs_executed_read_model(
    db: AsyncSession,
    *,
    period_from: str | None = None,
    period_to: str | None = None,
    product_line: str | None = None,
    rank_by: RankBy = "units",
    product_group_by: ProductGroupBy = "description",
    drill_customer_id: int | None = None,
    drill_product_id: int | None = None,
    drill_sales_model: str | None = None,
    drill_bu: str | None = None,
    reporting_only: bool = False,
) -> dict[str, Any]:
    # The duplicate-ingestion audit is independent of the period / rows (it reads its own sync
    # session in a worker thread), so it overlaps with the reconciliation instead of following it.
    dup_task = asyncio.ensure_future(_load_duplicate_ingestion_samples(db))
    try:
        return await _plan_vs_executed_read_model(
            db,
            dup_task=dup_task,
            period_from=period_from,
            period_to=period_to,
            product_line=product_line,
            rank_by=rank_by,
            product_group_by=product_group_by,
            drill_customer_id=drill_customer_id,
            drill_product_id=drill_product_id,
            drill_sales_model=drill_sales_model,
            drill_bu=drill_bu,
            reporting_only=reporting_only,
        )
    finally:
        if not dup_task.done():
            dup_task.cancel()


async def _plan_vs_executed_read_model(
    db: AsyncSession,
    *,
    dup_task: asyncio.Future[list[dict[str, Any]]],
    period_from: str | None = None,
    period_to: str | None = None,
    product_line: str | None = None,
    rank_by: RankBy = "units",
    product_group_by: ProductGroupBy = "description",
    drill_customer_id: int | None = None,
    drill_product_id: int | None = None,
    drill_sales_model: str | None = None,
    drill_bu: str | None = None,
    reporting_only: bool = False,
) -> dict[str, Any]:
    try:
        cov = await coverage(db)
        all_periods = periods_from_coverage(cov)
        lineup_quarters = await lineup_linked_year_quarters(db)
        default_period = resolve_default_period(
            all_periods,
            coverage_groups=cov.get("groups"),
            lineup_linked_quarters=lineup_quarters,
        )
        effective_from = period_from or default_period
        effective_to = period_to or default_period
        bu_filter = product_line or drill_bu

        rows = await collect_execution_rows(
            db,
            period_from=effective_from,
            period_to=effective_to,
            product_line=bu_filter,
            reporting_only=reporting_only,
            include_ship_dates=True,
        )
    except Exception:
        logger.exception("plan_vs_executed collect failed")
        return {"data_unavailable": True}

    scorecard = compute_scorecard_from_execution_rows(rows)
    # Per product line, for the governed query's [period, bu] grain (Warren 2026-10-20).
    by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_line[_bias_product_line(r)].append(r)
    scorecard_by_bu = {pl: compute_scorecard_from_execution_rows(group) for pl, group in sorted(by_line.items())}
    # Trend is a partition of the rows already collected (no second collection/reconciliation pass).
    period_slots = _period_slots_in_range(
        all_periods,
        period_from=effective_from,
        period_to=effective_to,
    )
    trend = await _compute_trend(rows, period_slots=period_slots)
    await attach_ship_quarters(db, rows)
    volume_bias = compute_volume_bias(rows)
    slip = compute_slip_summary(rows)
    exceptions = _aggregate_exceptions(rows, rank_by=rank_by, product_group_by=product_group_by)

    drill_rows_source = list(rows)
    if drill_customer_id is not None:
        drill_rows_source = [r for r in drill_rows_source if r.get("customer_id") == drill_customer_id]
    if drill_product_id is not None:
        drill_rows_source = [r for r in drill_rows_source if r.get("product_id") == drill_product_id]
    if drill_sales_model:
        norm = drill_sales_model.strip().lower()
        drill_rows_source = [
            r
            for r in drill_rows_source
            if ((r.get("product_sales_model") or "").strip().lower() or "unspecified sales model") == norm
        ]

    # Customer codes for the drill grid's Reference column: one batched query (N-0034).
    try:
        drill_customers = await customer_labels(db, (r.get("customer_id") for r in drill_rows_source))
    except Exception:
        logger.exception("plan_vs_executed drill customer codes failed")
        drill_customers = {}
    drill_rows = [
        pve_drill_row_dict(r, resolve_product_display(r, product_group_by), drill_customers)
        for r in drill_rows_source
    ]

    drill_context: dict[str, Any] = {
        "customer_id": drill_customer_id,
        "product_id": drill_product_id,
        "sales_model": drill_sales_model,
        "customer_label": None,
        "product_display": None,
    }
    if drill_customer_id is not None and drill_rows:
        drill_context["customer_label"] = drill_rows[0].get("customer_label")
    elif drill_product_id is not None and drill_rows:
        drill_context["product_display"] = {
            "entity_primary": drill_rows[0].get("entity_primary"),
            "entity_secondary": drill_rows[0].get("entity_secondary"),
            "label_fallback": drill_rows[0].get("label_fallback"),
        }
    elif drill_sales_model and drill_rows:
        drill_context["product_display"] = {
            "entity_primary": drill_rows[0].get("entity_primary"),
            "entity_secondary": drill_rows[0].get("entity_secondary"),
            "label_fallback": drill_rows[0].get("label_fallback"),
        }

    dup_clusters = await dup_task
    backlog_066 = _affected_duplicate_ingestion_labels(rows, dup_clusters)

    return {
        "period_range": {
            "from": effective_from,
            "to": effective_to,
        },
        "default_period": default_period,
        "product_line_filter": bu_filter,
        "product_group_by": product_group_by,
        "rank_by": rank_by,
        "drill": drill_context,
        "available_periods": all_periods,
        "scorecard": scorecard,
        "scorecard_by_bu": scorecard_by_bu,
        "volume_bias": volume_bias,
        "slip": slip,
        "exceptions": exceptions,
        "trend": trend,
        "drill_rows": drill_rows,
        "data_quality": {
            "backlog_066_affected_periods": backlog_066,
            "backlog_066_message": (
                "Planned units may be double-counted within a BU for periods affected by "
                "duplicate lineup ingestion (BACKLOG-066 / cases #39–#40). Treat fill-rate and "
                "planned totals with caution until steward supersession repair lands."
                if backlog_066
                else None
            ),
        },
        "scope_notes": {
            "out_of_scope": [
                "Sell-through / aging stock — see DSI sell-out and SOH velocity.",
                "Cancelled vs never-shipped — unshipped means planned with no linked-PO shipment yet.",
                "Branch/location-tagged intake — deferred.",
                "FX completeness — value metrics annotate partial coverage only.",
            ],
        },
        "data_unavailable": False,
    }
