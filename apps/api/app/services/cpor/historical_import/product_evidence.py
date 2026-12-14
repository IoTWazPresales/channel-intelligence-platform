"""CPOR-specific policy for D-068 twins spanning one or more promotion windows.

D-014 maps an entire token at once. A single dominant month or customer therefore cannot
choose the variant. Load the two evidence sources once per job and require agreement across
every distinct scope. No per-row queries or writes, and no promotion of a fuzzy suggestion.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.facts import FactSalesSellout
from app.models.ingestion import ImportJob
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _product_eligible_for_dsi_auto,
    _product_token_key,
)
from app.services.imports.shipment_evidence_read import shipment_evidence_read_model
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

Scope = tuple[int | None, int | None, date | None, date | None]
Evidence = dict[tuple[int, int], set[tuple[int, date]]]


def _support(
    candidate: dict[str, Any],
    scopes: set[Scope],
    index: ProductResolutionIndex,
    shipments: Evidence,
    sellout: Evidence,
) -> None:
    suggestions = candidate["suggestions"]
    ids = {s["dim_id"] for s in suggestions}
    dates: dict[int, int] = defaultdict(int)
    shipped: dict[int, int] = defaultdict(int)
    sold: dict[int, int] = defaultdict(int)
    agreed: dict[int, int] = defaultdict(int)
    for distributor, customer, start, end in scopes:
        if not start or not end or end < start:
            continue
        receipt_ids = set()
        sale_ids = set()
        for pid in ids:
            product = index.products_by_id.get(pid)
            if product and all(_product_eligible_for_dsi_auto(product, d) for d in (start, end)):
                dates[pid] += 1
            if distributor is None:
                continue
            if any(start <= day <= end for _, day in shipments.get((distributor, pid), ())):
                shipped[pid] += 1
                receipt_ids.add(pid)
            if customer is not None and any(
                cid == customer and start <= day <= end
                for cid, day in sellout.get((distributor, pid), ())
            ):
                sold[pid] += 1
                sale_ids.add(pid)
        if len(receipt_ids) == 1 and receipt_ids == sale_ids:
            agreed[next(iter(receipt_ids))] += 1

    n = len(scopes)
    if not n:
        return

    # ProductAlias has no source/date. Use it only to order tied suggestions, never
    # in the readiness decision. An alias pointing outside this shortlist is ignored.
    alias_id = index.steward_alias_by_key.get(_product_token_key(candidate["token"]))

    def rank(s: dict[str, Any]) -> tuple[int, int, int, bool]:
        pid = s["dim_id"]
        return agreed[pid], sold[pid] + shipped[pid], dates[pid], pid == alias_id

    suggestions.sort(key=rank, reverse=True)
    for suggestion in suggestions:
        pid = suggestion["dim_id"]
        suggestion["reason"] = (
            f"Eligible {dates[pid]}/{n} · Shipment {shipped[pid]}/{n} · "
            f"DSI sales {sold[pid]}/{n} scopes"
        )

        if pid == alias_id:
            suggestion["reason"] += " / existing global alias (unscoped)"

    top = suggestions[0]
    pid = top["dim_id"]
    # A peeled collision is never a safe binding. All other twins need the same unique
    # evidence in every scope, including the same customer for the DSI transactions.
    if (
        candidate["match_reason"]
        not in {"exact_key_collision:trailer_stripped", "exact_key_collision:inferred_base"}
        and agreed[pid] == n
        and dates[pid] == n
    ):
        candidate["plan_class"] = "ready_to_map"
        candidate["match_reason"] = (
            "Exact match confirmed by shipment, DSI and dates in every scope"
        )
    else:
        candidate["match_reason"] = f"Multiple catalogue matches · {top['reason']}"


def corroborate_product_twins(
    db: Session,
    tenant_id: str,
    index: ProductResolutionIndex,
    candidates: list[dict[str, Any]],
    rows: list[ImportCporHistoricalStagingLine],
) -> None:
    twins = {c["token"]: c for c in candidates if c["plan_class"] == "ambiguous_eligible"}
    if not twins:
        return
    scopes: dict[str, set[Scope]] = defaultdict(set)
    for row in rows:
        token = (row.sales_model_token or "").strip()
        if token in twins and row.resolved_product_id is None:
            scopes[token].add(
                (
                    row.resolved_distributor_id,
                    row.resolved_customer_id,
                    row.window_start,
                    row.window_end,
                )
            )

    shipments: Evidence = defaultdict(set)
    sellout: Evidence = defaultdict(set)
    windows = [
        (d, a, b) for group in scopes.values() for d, _, a, b in group if d and a and b and a <= b
    ]
    if windows:
        distributors = {d for d, _, _ in windows}
        start = min(a for _, a, _ in windows)
        end = max(b for _, _, b in windows)
        product_ids = {s["dim_id"] for c in twins.values() for s in c["suggestions"]}
        # Read only active shipments, with actual ship dates. Promise dates cannot prove receipt.
        shipment = shipment_evidence_read_model()
        schema = inspect(db.connection())
        if schema.has_table(shipment.__tablename__):
            stmt = (
                select(shipment.distributor_id, shipment.product_id, shipment.ship_confirm_date)
                .join(ImportJob, ImportJob.id == shipment.import_job_id)
                .where(
                    tenant_scope_predicate(ImportJob, tenant_id),
                    shipment.distributor_id.in_(distributors),
                    shipment.product_id.in_(product_ids),
                    shipment.ship_confirm_date.between(start, end),
                    shipment.line_state == "shipped",
                    shipment.quantity > 0,
                    shipment.product_resolution_status.in_(("resolved", "resolved_unique")),
                )
                .distinct()
            )
            for dist, pid, day in db.execute(stmt):
                shipments[dist, pid].add((0, day))

        sale = FactSalesSellout
        customers = {c for g in scopes.values() for _, c, _, _ in g if c}
        if customers and schema.has_table(sale.__tablename__):
            stmt = (
                select(
                    sale.distributor_id, sale.product_id, sale.customer_id, sale.transaction_date
                )
                .where(
                    tenant_scope_predicate(sale, tenant_id),
                    sale.distributor_id.in_(distributors),
                    sale.product_id.in_(product_ids),
                    sale.customer_id.in_(customers),
                    sale.transaction_date.between(start, end),
                    sale.units > 0,
                    sale.staging_line_id.is_not(None),
                )
                .distinct()
            )
            for dist, pid, customer, day in db.execute(stmt):
                sellout[dist, pid].add((customer, day))

    for token, candidate in twins.items():
        _support(candidate, scopes[token], index, shipments, sellout)
