"""PO Management surface (Session C Unit 3). Derived on read; nothing stored.

Groups observed purchase orders (materialized from shipment evidence) by quarter/year then inferred
product line (shipment ``product_id`` -> ``dim_product.product_line``/``business_unit``). Coverage
reports POs observed vs linked to a confirmed lineup case. Backlog splits groups into linked
(with a reconciliation summary) and unlinked (with an upload prompt to pre-fill the import wizard).
Shipped value is FX-bridged to the plan currency where a SKU assumption exists; otherwise the group
is marked ``fx_partial`` and value is reported best-effort.
"""
from __future__ import annotations

import logging
from typing import Any

from datetime import date

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupCasePo, CommercialLineupLine
from app.models.dimensions import DimProduct
from app.models.facts import FactInboundShipment
from app.services.shipment_live_line import live_line
from app.services.commercial_planner.lineup_period_canonical import (
    active_lineup_case_filters,
    case_coverage_key,
    quarter_key_from_period_start,
)
from app.services.commercial_planner.quarter_values import ValueBook, load_values_async, quarter_of
from app.services.commercial_planner.lineup_po_reconciliation import UNITS_FLAGS, reconcile_cases

logger = logging.getLogger(__name__)

_PRODUCT_FLAG_FIELDS = tuple(f for f in UNITS_FLAGS if f != "po_no_match")


def canonical_product_line_code(product_line: str | None, business_unit: str | None = None) -> str:
    """Align with _observed_groups: product_line wins, else business_unit, else Unclassified."""
    for raw in (product_line, business_unit):
        if raw is not None and str(raw).strip():
            return str(raw).strip()
    return "Unclassified"


def product_row_matches_group_line(product_row: dict[str, Any], group_product_line: str) -> bool:
    return canonical_product_line_code(
        product_row.get("product_line"),
        product_row.get("business_unit"),
    ) == canonical_product_line_code(group_product_line, None)


def project_reconciliation_for_product_line(
    recon: dict[str, Any],
    *,
    group_product_line: str,
) -> dict[str, Any]:
    """Project one reconcile_case payload to a single product_line BU group.

    Re-summarizes customer slices from filtered product rows only; units_flag values are
    taken as computed by reconcile_case (not recomputed).
    """
    products = [
        p
        for p in (recon.get("products") or [])
        if product_row_matches_group_line(p, group_product_line)
    ]
    label_by_customer = {
        cs.get("customer_id"): cs.get("label")
        for cs in (recon.get("customers") or [])
    }

    customers_out: list[dict[str, Any]] = []
    by_customer: dict[int | None, list[dict[str, Any]]] = {}
    for row in products:
        by_customer.setdefault(row.get("customer_id"), []).append(row)

    for cust_id in sorted(by_customer.keys(), key=lambda c: (c is None, c or 0)):
        slice_products = by_customer[cust_id]
        slice_summary = {f: 0 for f in _PRODUCT_FLAG_FIELDS}
        for row in slice_products:
            flag = row.get("units_flag")
            if flag in slice_summary:
                slice_summary[flag] += 1
        awaiting_po = any(row.get("awaiting_po") for row in slice_products)
        customers_out.append(
            {
                "customer_id": cust_id,
                "label": label_by_customer.get(cust_id) or ("Unattributed" if cust_id is None else f"Customer #{cust_id}"),
                "awaiting_po": awaiting_po,
                "summary": slice_summary,
            }
        )

    summary = {f: 0 for f in _PRODUCT_FLAG_FIELDS}
    for cs in customers_out:
        for f in _PRODUCT_FLAG_FIELDS:
            summary[f] += int(cs.get("summary", {}).get(f, 0))

    return {
        "summary": summary,
        "customers": customers_out,
    }


def merge_projected_into_backlog_rollup(
    summary: dict[str, int],
    cust_agg: dict[int | None, dict[str, Any]],
    projected: dict[str, Any],
) -> None:
    for f in _PRODUCT_FLAG_FIELDS:
        summary[f] += int(projected.get("summary", {}).get(f, 0))
    for cs in projected.get("customers") or []:
        ck = cs.get("customer_id")
        if ck not in cust_agg:
            cust_agg[ck] = {
                "customer_id": ck,
                "label": cs.get("label"),
                "awaiting_po": False,
                "summary": {f: 0 for f in UNITS_FLAGS},
            }
        if cs.get("awaiting_po"):
            cust_agg[ck]["awaiting_po"] = True
        for f in _PRODUCT_FLAG_FIELDS:
            cust_agg[ck]["summary"][f] += int(cs.get("summary", {}).get(f, 0))

# Read-model contract: shipped quantities on PO Management come from the truth layer only.
SHIPMENT_QUANTITY_SOURCE = "fact_inbound_shipment"


def _quarter_label(year: int, q: int) -> str:
    if year == 0:
        return "Undated"
    start_month = 3 * (q - 1) + 1
    return quarter_key_from_period_start(date(year, start_month, 1))


async def _observed_groups(db: AsyncSession) -> dict[tuple[int, int, str], dict[str, Any]]:
    """Group observed POs by (year, quarter, product_line). One PO can span several groups."""
    rep_date = func.coalesce(
        FactInboundShipment.ship_confirm_date,
        FactInboundShipment.schedule_ship_date,
        FactInboundShipment.crad_date,
    )
    shipped_qty = case(
        (FactInboundShipment.line_state == "shipped", FactInboundShipment.quantity),
        else_=0,
    )
    shipped_value = case(
        (
            FactInboundShipment.line_state == "shipped",
            func.coalesce(
                FactInboundShipment.amount,
                func.coalesce(FactInboundShipment.quantity, 0) * func.coalesce(FactInboundShipment.unit_price, 0),
            ),
        ),
        else_=0,
    )
    customer = func.coalesce(FactInboundShipment.resolved_customer_id, FactInboundShipment.customer_id)
    rows = (
        await db.execute(
            select(
                FactInboundShipment.purchase_order_id,
                FactInboundShipment.product_id,
                func.coalesce(func.sum(shipped_qty), 0),
                func.coalesce(func.sum(shipped_value), 0),
                func.max(rep_date),
                func.min(customer),
                func.max(customer),
            )
            .where(
                FactInboundShipment.purchase_order_id.isnot(None),
                FactInboundShipment.product_id.isnot(None),
                live_line(FactInboundShipment.line_state),
            )
            .group_by(FactInboundShipment.purchase_order_id, FactInboundShipment.product_id)
        )
    ).all()

    product_ids = sorted({int(r[1]) for r in rows if r[1] is not None})
    pline_by_product: dict[int, str] = {}
    book = ValueBook()
    if product_ids:
        for pid, pline, bu in (
            await db.execute(
                select(DimProduct.id, DimProduct.product_line, DimProduct.business_unit)
                .where(DimProduct.id.in_(product_ids))
            )
        ).all():
            pline_by_product[int(pid)] = (pline or bu or "Unclassified")
        book = await load_values_async(db, product_ids, customer_ids={r[5] for r in rows if r[5] == r[6]})

    groups: dict[tuple[int, int, str], dict[str, Any]] = {}
    for po, pid, units, value_cost, rep, first_customer, last_customer in rows:
        if po is None:
            continue
        pid_int = int(pid) if pid is not None else None
        pline = pline_by_product.get(pid_int, "Unclassified") if pid_int is not None else "Unclassified"
        if rep is not None:
            q = (rep.month - 1) // 3 + 1
            year = rep.year
        else:
            q, year = 0, 0
        key = (year, q, pline)
        g = groups.setdefault(
            key,
            {
                "year": year,
                "quarter": q,
                "quarter_label": _quarter_label(year, q),
                "product_line": pline,
                "po_ids": set(),
                "shipped_units": 0.0,
                "shipped_value_cost": 0.0,
                "shipped_value_plan": 0.0,
                "fx_complete": True,
            },
        )
        g["po_ids"].add(int(po))
        g["shipped_units"] += float(units)
        g["shipped_value_cost"] += float(value_cost)
        # The quarter shown for the group. A product bought for several customers has no single one.
        values = book.get(
            pid_int, quarter_of(start=rep), first_customer if first_customer == last_customer else None
        )
        fx = values.fx_plan_currency_per_cost_currency if values is not None else None
        if fx is None:
            g["fx_complete"] = False
        else:
            g["shipped_value_plan"] += float(value_cost) * fx
    return groups


async def _lineup_coverage_state(
    db: AsyncSession,
) -> tuple[set[tuple[int, int, str]], set[tuple[int, int, str]]]:
    """Return (keys with parsed lines, keys with case shell but zero lines)."""
    line_count = (
        select(func.count(CommercialLineupLine.id))
        .where(CommercialLineupLine.case_id == CommercialLineupCase.id)
        .correlate(CommercialLineupCase)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            select(CommercialLineupCase, line_count).where(
                CommercialLineupCase.inferred_period_start.isnot(None),
                *active_lineup_case_filters(),
            )
        )
    ).all()

    with_lines: set[tuple[int, int, str]] = set()
    parse_incomplete: set[tuple[int, int, str]] = set()
    for case, lc in rows:
        keys = case_coverage_key(case)
        if not keys:
            continue
        if int(lc or 0) > 0:
            with_lines |= keys
        else:
            parse_incomplete |= keys
    return with_lines, parse_incomplete


async def _active_lineup_coverage_keys(db: AsyncSession) -> set[tuple[int, int, str]]:
    """(year, quarter, product_line) slices with at least one active parsed lineup case."""
    covered, _ = await _lineup_coverage_state(db)
    return covered


async def _linked_po_ids(db: AsyncSession) -> set[int]:
    rows = (
        await db.execute(
            select(CommercialLineupCasePo.purchase_order_id)
            .join(CommercialLineupCase, CommercialLineupCase.id == CommercialLineupCasePo.case_id)
            .where(*active_lineup_case_filters())
            .distinct()
        )
    ).scalars().all()
    return {int(x) for x in rows if x is not None}


async def coverage(db: AsyncSession) -> dict[str, Any]:
    try:
        groups = await _observed_groups(db)
        linked = await _linked_po_ids(db)
    except Exception:
        logger.exception("po-management coverage failed")
        return {"total_pos_observed": 0, "total_pos_linked": 0, "first_run": True, "groups": [], "data_unavailable": True}

    all_po_ids: set[int] = set()
    out_groups: list[dict[str, Any]] = []
    for g in groups.values():
        po_ids = g.pop("po_ids")
        all_po_ids |= po_ids
        out_groups.append(
            {
                **g,
                "po_count": len(po_ids),
                "linked_po_count": len(po_ids & linked),
            }
        )
    out_groups.sort(key=lambda x: (x["year"], x["quarter"], x["product_line"]), reverse=True)
    return {
        "total_pos_observed": len(all_po_ids),
        "total_pos_linked": len(all_po_ids & linked),
        "first_run": len(all_po_ids & linked) == 0,
        "groups": out_groups,
        "data_unavailable": False,
    }


async def backlog(db: AsyncSession) -> dict[str, Any]:
    try:
        groups = await _observed_groups(db)
        lineup_coverage, parse_incomplete = await _lineup_coverage_state(db)
        # PO -> linked active case ids (for reconciliation rollup on linked groups). The set of
        # linked PO ids is exactly the keys of this map (same active-case filter), so there is no
        # separate linked-PO query.
        case_links = (
            await db.execute(
                select(CommercialLineupCasePo.purchase_order_id, CommercialLineupCasePo.case_id)
                .join(CommercialLineupCase, CommercialLineupCase.id == CommercialLineupCasePo.case_id)
                .where(*active_lineup_case_filters())
            )
        ).all()
    except Exception:
        logger.exception("po-management backlog failed")
        return {"groups": [], "data_unavailable": True}

    po_to_cases: dict[int, set[int]] = {}
    for po, case_id in case_links:
        if po is None:
            continue
        po_to_cases.setdefault(int(po), set()).add(int(case_id))
    linked: set[int] = set(po_to_cases)

    # Which cases each linked group needs, then ONE batched reconciliation for the union of
    # all of them (a case linked to several groups is reconciled once, not once per group).
    group_cases: dict[int, set[int]] = {}
    all_case_ids: set[int] = set()
    for gi, g in enumerate(groups.values()):
        linked_pos = g["po_ids"] & linked
        if not linked_pos:
            continue
        cids: set[int] = set()
        for po in linked_pos:
            cids |= po_to_cases.get(po, set())
        group_cases[gi] = cids
        all_case_ids |= cids
    recon_by_case: dict[int, dict[str, Any]] = {}
    if all_case_ids:
        try:
            recon_by_case = await reconcile_cases(db, sorted(all_case_ids))
        except Exception:
            logger.exception("backlog reconcile_cases failed case_ids=%s", sorted(all_case_ids))

    out_groups: list[dict[str, Any]] = []
    for gi, g in enumerate(groups.values()):
        po_ids: set[int] = g.pop("po_ids")
        linked_pos = po_ids & linked
        is_linked = bool(linked_pos)
        entry: dict[str, Any] = {
            **g,
            "po_count": len(po_ids),
            "linked_po_count": len(linked_pos),
            "status": "linked" if is_linked else "unlinked",
        }
        if is_linked:
            case_ids: set[int] = group_cases.get(gi, set())
            group_product_line = str(g["product_line"])
            summary = {f: 0 for f in UNITS_FLAGS}
            cust_agg: dict[int | None, dict[str, Any]] = {}
            seen_po_no_match: set[int] = set()
            for cid in sorted(case_ids):
                recon = recon_by_case.get(cid)
                if recon is None:  # unknown case / batch failure: skipped, as the per-case path did
                    continue
                projected = project_reconciliation_for_product_line(
                    recon,
                    group_product_line=group_product_line,
                )
                merge_projected_into_backlog_rollup(summary, cust_agg, projected)
                for pf in recon.get("po_flags") or []:
                    po_id = pf.get("purchase_order_id")
                    if po_id is None:
                        continue
                    po_int = int(po_id)
                    if po_int in linked_pos and po_int not in seen_po_no_match:
                        seen_po_no_match.add(po_int)
                        summary["po_no_match"] += 1
            entry["reconciliation_summary"] = summary
            entry["reconciliation_customers"] = sorted(
                cust_agg.values(),
                key=lambda c: (c["customer_id"] is None, c["customer_id"] or 0),
            )
            entry["linked_case_ids"] = sorted(case_ids)
        else:
            coverage_key = (int(g["year"]), int(g["quarter"]), str(g["product_line"]))
            if coverage_key in lineup_coverage:
                entry["lineup_case_exists"] = True
            elif coverage_key in parse_incomplete:
                entry["parse_incomplete"] = True
            else:
                entry["upload_prompt"] = {
                    "period_label": g["quarter_label"] if g["year"] else None,
                    "product_line": g["product_line"],
                }
        out_groups.append(entry)

    out_groups.sort(key=lambda x: (x["year"], x["quarter"], x["product_line"]), reverse=True)
    return {"groups": out_groups, "data_unavailable": False}
