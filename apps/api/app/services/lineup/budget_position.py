"""B2 budget position — dual track (money + support-%), profile-driven binding axis.

Domain §1.8 / Q-001: money is binding for current tenant; support-% informational.
Hard enforce stays off until over-budget reapproval workflow ships.

Planned reservation is **derived** from lineup draft lines × SKU economics (Q-002),
not loaded from historical budget facts. CPOR drawdown filters by ``pod_quarter``
matching ``period_label`` (string join — no FK).

Margins are each customer's and distributor's own terms, and the SRP is the line-up's
``msrp_local`` (see ``reservation_terms``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.cpor import CporCase, CporCaseLine
from app.models.lineup import FactLineupPlanItem
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner.lineup_period_canonical import (
    normalize_period_label,
    period_label_sql_variants,
    period_labels_equivalent,
)
from app.services.commercial_planner.quarter_values import (
    RESERVATION_FIELDS,
    missing_fields,
    products_with_values,
    quarter_of,
)
from app.services.cpor.pivot import counted_support_sql
from app.services.customer_reporting import reporting_customer_ids_select
from app.services.lineup import reservation_terms as terms
from app.services.lineup.reporting_gate import reporting_plan_items_clause

# What the planned reservation covers. A partial one is too low by definition, so it is never
# compared with money drawn and never blocks anything.
RESERVATION_OK = "ok"
RESERVATION_PARTIAL = "partial"
RESERVATION_NOT_CONFIGURED = "not_configured"
RESERVATION_NO_LINEUP = "no_lineup"

SRP_BASIS = "commercial_lineup_msrp"


@dataclass(frozen=True)
class _Item:
    product_id: int
    customer_id: int
    units: float
    period_label: str | None
    source_id: int
    quarter: str | None = None


def _period_labels(session: Session, column: Any, period_label: str | None) -> list[str] | None:
    """The stored spellings of one quarter, or None for every period."""
    if not period_label:
        return None
    stored = session.scalars(select(column).distinct()).all()
    return [s for s in stored if period_labels_equivalent(s, period_label)]


def lineup_items(
    session: Session, *, period_label: str | None, limit: int
) -> tuple[list[_Item], bool]:
    """Line-up plan items of the period, else its current imported line-up lines.

    The period is applied in the query, before ``limit``, so an older quarter cannot push the
    wanted one out. The second value says the limit was reached.
    """
    # Line-ups exist only for reporting customers: drafts of other customers are not reserved.
    stmt = select(FactLineupPlanItem).where(reporting_plan_items_clause())
    labels = _period_labels(session, FactLineupPlanItem.period_label, period_label)
    rows: list[Any] = []
    if labels != []:
        if labels is not None:
            stmt = stmt.where(FactLineupPlanItem.period_label.in_(labels))
        rows = list(session.scalars(stmt.order_by(FactLineupPlanItem.id).limit(limit + 1)).all())
    if rows:
        return [
            _Item(
                int(i.product_id),
                int(i.customer_id),
                float(i.planned_volume_units or 0),
                i.period_label,
                int(i.id),
                quarter_of(i.period_label, i.period_start),
            )
            for i in rows[:limit]
        ], len(rows) > limit

    line, case = CommercialLineupLine, CommercialLineupCase
    labels = _period_labels(session, case.period_label, period_label)
    if labels == []:
        return [], False
    line_stmt = (
        select(
            line.product_id,
            line.customer_id,
            line.quantity_units,
            case.period_label,
            line.id,
            case.inferred_period_start,
        )
        .join(case, case.id == line.case_id)
        .where(
            case.superseded_by_case_id.is_(None),
            line.product_id.is_not(None),
            line.customer_id.in_(reporting_customer_ids_select()),
        )
    )
    if labels is not None:
        line_stmt = line_stmt.where(case.period_label.in_(labels))
    found = session.execute(line_stmt.order_by(line.id).limit(limit + 1)).all()
    return [
        _Item(int(pid), int(cid), float(qty or 0), label, int(lid), quarter_of(label, start))
        for pid, cid, qty, label, lid, start in found[:limit]
    ], len(found) > limit


def derive_planned_reservations_sync(
    session: Session,
    *,
    period_label: str | None = None,
    limit: int = 5000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The planned reservation of a period: one row per calculated item, plus what it covers.

    The one calculation behind the budget position and the planner's budget check. Margins come
    from the customer's and distributor's own terms (``reservation_terms``). An item with a missing
    input is skipped and counted under one reason; every customer and distributor without terms is
    named, whatever reason their items were skipped for.
    """
    items, limit_reached = lineup_items(session, period_label=period_label, limit=limit)
    inputs = terms.load_reservation_inputs(session, [(i.customer_id, i.product_id) for i in items])
    planned: list[dict[str, Any]] = []
    skipped: dict[str, dict[str, Any]] = {}
    no_customer_terms: Counter[int] = Counter()
    no_distributor_terms: Counter[int] = Counter()
    margins_differ: Counter[tuple[int, ...]] = Counter()
    sources: Counter[str] = Counter()
    no_values: Counter[str] = Counter()
    no_values_products: dict[str, set[int]] = {}
    for item in items:
        source = inputs.distributor_source.get((item.customer_id, item.product_id))
        if source is not None:
            sources[source] += 1
        if item.customer_id not in inputs.customer_terms:
            no_customer_terms[item.customer_id] += 1
        distributor = inputs.distributor_margin(item.customer_id, item.product_id)
        for did in distributor.missing_ids:
            no_distributor_terms[did] += 1
        if distributor.differing_ids:
            margins_differ[distributor.differing_ids] += 1
        economics, reason = terms.reserve_item(
            inputs,
            customer_id=item.customer_id,
            product_id=item.product_id,
            units=item.units,
            quarter=item.quarter,
        )
        if economics is None:
            entry = skipped.setdefault(str(reason), {"reason": reason, "items": 0, "units": 0.0})
            entry["items"] += 1
            entry["units"] = round(entry["units"] + item.units, 4)
            if reason == terms.MISSING_SKU:
                values = inputs.values.get(item.product_id, item.quarter, item.customer_id)
                no_values.update(missing_fields(values, RESERVATION_FIELDS))
                no_values_products.setdefault(item.quarter or "", set()).add(item.product_id)
            continue
        planned.append(
            {
                "product_id": item.product_id,
                "customer_id": item.customer_id,
                "reserved_amount": float(economics["reservation"]["total"]),
                "revenue": float(economics["oem_sell_in_per_unit"]) * item.units,
                "units": item.units,
                "source_line_id": item.source_id,
                "period_label": item.period_label,
                "target_srp_local": economics["planned_srp_local"],
                "srp_source": SRP_BASIS,
                "distributor_source": source,
            }
        )

    if not items:
        status = RESERVATION_NO_LINEUP
    elif not planned:
        status = RESERVATION_NOT_CONFIGURED
    elif skipped or limit_reached:
        status = RESERVATION_PARTIAL
    else:
        status = RESERVATION_OK

    def _named(counts: Counter[int], names: dict[int, str]) -> list[dict[str, Any]]:
        rows = [{"id": i, "name": names.get(i), "items": n} for i, n in counts.items()]
        return sorted(rows, key=lambda r: (-r["items"], str(r["name"])))

    return planned, {
        "status": status,
        "items_total": len(items),
        "items_used": len(planned),
        "units_total": round(sum(i.units for i in items), 4),
        "units_used": round(sum(p["units"] for p in planned), 4),
        "limit_reached": limit_reached,
        "skipped": sorted(skipped.values(), key=lambda r: -r["items"]),
        # Which values are missing (items per value) and in which quarter (products per quarter).
        "missing_values": dict(no_values),
        "missing_values_quarters": [
            {"period_label": quarter or None, "products": len(ids)}
            for quarter, ids in sorted(no_values_products.items(), reverse=True)
        ],
        "missing_customer_terms": _named(no_customer_terms, inputs.customer_names),
        "missing_distributor_terms": _named(no_distributor_terms, inputs.distributor_names),
        # Every item with a distributor, used or not: where that distributor came from.
        "distributor_sources": dict(sources),
        "differing_distributors": [
            {
                "items": n,
                "distributors": [
                    {
                        "id": i,
                        "name": inputs.distributor_names.get(i),
                        "margin_pct": inputs.distributor_terms[i],
                    }
                    for i in ids
                ],
            }
            for ids, n in margins_differ.most_common()
        ],
        "srp_basis": SRP_BASIS,
    }


async def derive_planned_reservations_with_diagnostics(
    db: AsyncSession,
    *,
    period_label: str | None = None,
    limit: int = 5000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Async entry to :func:`derive_planned_reservations_sync`."""
    return await db.run_sync(
        lambda sync: derive_planned_reservations_sync(sync, period_label=period_label, limit=limit)
    )


async def build_budget_position(
    db: AsyncSession,
    *,
    planned_reservations: list[dict[str, Any]] | None = None,
    period_label: str | None = None,
    auto_derive_from_lineup: bool = True,
) -> dict[str, Any]:
    """Aggregate planned reservations vs CPOR line spend (dual track).

    ``planned_reservations`` items: ``{product_id?, customer_id?, reserved_amount, revenue?}``.
    When omitted/empty and ``auto_derive_from_lineup``, derive from draft lineup × SKU economics.
    """
    planned = list(planned_reservations or [])
    derived = False
    coverage: dict[str, Any] | None = None
    if auto_derive_from_lineup and not planned:
        planned, coverage = await derive_planned_reservations_with_diagnostics(
            db, period_label=period_label
        )
        derived = bool(planned)

    reservation_status = coverage["status"] if coverage is not None else RESERVATION_OK
    reserved_money = sum(float(p.get("reserved_amount") or 0) for p in planned)
    planned_revenue = sum(float(p.get("revenue") or 0) for p in planned)
    reserved_pct = (reserved_money / planned_revenue) if planned_revenue > 0 else None

    drawn_usd_f = 0.0
    drawn_zar_f = 0.0
    line_count = 0
    cpor_ok = True
    drawn_source = "case_lines"
    try:
        # A line has no tenant of its own: the case brings the filter of the request's tenant.
        owner = CporCase.tenant_id
        stmt = select(
            func.coalesce(func.sum(counted_support_sql(CporCaseLine, "ttl_support_usd", tenant=owner)), 0),
            func.coalesce(func.sum(counted_support_sql(CporCaseLine, "ttl_support", tenant=owner)), 0),
            func.count(CporCaseLine.id),
        ).join(CporCase, CporCase.id == CporCaseLine.case_id)
        if period_label:
            variants = period_label_sql_variants(period_label)
            if variants:
                stmt = stmt.where(CporCaseLine.pod_quarter.in_(tuple(variants)))
            else:
                stmt = stmt.where(CporCaseLine.pod_quarter == period_label)
        drawn_usd, drawn_zar, n = (await db.execute(stmt)).one()
        drawn_usd_f = float(drawn_usd or 0)
        drawn_source = "case_lines"
        from app.services.budget_ledger import used_usd

        ledger_drawn = await db.run_sync(lambda sync: used_usd(sync, landed_quarter=period_label))
        if isinstance(ledger_drawn, (int, float)) and not isinstance(ledger_drawn, bool):
            drawn_usd_f = float(ledger_drawn)
            drawn_source = "budget_ledger"
        drawn_zar_f = float(drawn_zar or 0)
        line_count = int(n or 0)
        cpor_ok = True
    except Exception:
        cpor_ok = False
        drawn_usd_f = 0.0
        drawn_zar_f = 0.0
        line_count = 0

    # A partial reservation is too low, so comparing it with money drawn would be false.
    comparable = reservation_status == RESERVATION_OK and bool(planned)
    remaining_money = reserved_money - drawn_usd_f if comparable else None
    money_util = (drawn_usd_f / reserved_money) if comparable and reserved_money > 0 else None

    try:
        sku_n = await products_with_values(db)
    except Exception:
        sku_n = 0

    skip_reasons = {row["reason"] for row in (coverage or {}).get("skipped", [])}
    if reservation_status == RESERVATION_PARTIAL:
        money_status = RESERVATION_PARTIAL
    elif reserved_money > 0 and drawn_usd_f > reserved_money:
        money_status = "over"
    elif reserved_money > 0:
        money_status = "ok"
    elif sku_n == 0:
        money_status = "missing_sku_economics"
    elif skip_reasons == {terms.MISSING_SRP}:
        money_status = "missing_srp"
    elif reservation_status == RESERVATION_NOT_CONFIGURED:
        money_status = RESERVATION_NOT_CONFIGURED
    else:
        money_status = "no_planned_reservation"

    profile = tenant_profile.profile_snapshot()
    return {
        "as_of": date.today().isoformat(),
        "period_label": period_label,
        "period_label_normalized": normalize_period_label(period_label),
        "hard_enforce": bool(tenant_profile.HARD_ENFORCE_BUDGET),
        "constraint_type": tenant_profile.CONSTRAINT_AXIS,
        "binding_axis": tenant_profile.CONSTRAINT_AXIS,
        "over_budget_action": tenant_profile.OVER_BUDGET_ACTION,
        "tenant_profile": profile,
        "tracks": {
            "money": {
                "planned_reservation_usd": round(reserved_money, 4) if planned else None,
                "drawn_cpor_usd": round(drawn_usd_f, 4),
                "drawn_cpor_zar_display": round(drawn_zar_f, 4),
                "remaining_usd": None if remaining_money is None else round(remaining_money, 4),
                "utilisation": money_util,
                "status": money_status,
                "binding": tenant_profile.CONSTRAINT_AXIS in ("money", "dual"),
            },
            "support_pct": {
                "planned_support_pct_of_sell_in": reserved_pct,
                "note": "Informational for money-binding tenants; planned % from reservation÷sell-in",
                "binding": tenant_profile.CONSTRAINT_AXIS in ("support_pct", "dual"),
            },
        },
        "cpor_line_count": line_count,
        "cpor_data_available": cpor_ok,
        "sku_assumption_count": sku_n,
        "planned_line_count": len(planned),
        "planned_from_lineup_derived": derived,
        "reservation_status": reservation_status,
        "reservation_coverage": coverage,
        "drawn_source": drawn_source if cpor_ok else "case_lines",
        "basis": (
            "planned=fact_lineup_plan_item×SKU economics×lineup SRP evidence (Q-002); "
            "drawn=campaign budget ledger headroom (consumed plus open commitment). "
            "Caps and the non-campaign reserve are not in the draw. "
            "Draft and cancelled cases are not left as open commitment."
        )
        if cpor_ok and drawn_source == "budget_ledger"
        else (
            "planned=fact_lineup_plan_item×SKU economics×lineup SRP evidence (Q-002); "
            "drawn=cpor_case_line.ttl_support_usd (support below zero as zero) filtered by pod_quarter≈period_label"
        ),
        "reservation_source": tenant_profile.RESERVATION_SOURCE,
        "q002_reservation_source": tenant_profile.RESERVATION_SOURCE,
    }
