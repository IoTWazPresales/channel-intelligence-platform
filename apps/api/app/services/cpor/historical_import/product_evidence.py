"""CPOR combines D-068 alternatives over all windows covered by one token mapping."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from typing import Any

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.facts import FactInventoryCustomer, FactInventoryDistributor, FactSalesSellout
from app.models.ingestion import ImportJob
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _product_eligible_for_dsi_auto,
    _product_token_key,
)
from app.services.imports.dsi_product_shipment_tiebreak import intersect_eligible_with_shipment_ids
from app.services.imports.parsers.customer_sell_through_grain import period_end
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
    history: dict[tuple[str, int, int], date] | None = None,
) -> None:
    suggestions = candidate["suggestions"]
    ids = [s["dim_id"] for s in suggestions]
    n = len(scopes)
    if not n or not ids:
        return
    history = history or {}
    counts = defaultdict(Counter)
    for distributor, customer, start, end in scopes:
        if not start or not end or end < start:
            continue
        shipped, sold, supported = [], [], set()
        for pid in ids:
            c = counts[pid]
            product = index.products_by_id.get(pid)
            if product and all(_product_eligible_for_dsi_auto(product, d) for d in (start, end)):
                c["Eligible"] += 1
            for label, owner in (
                ("Landed", distributor),
                ("Distributor stock", distributor),
                ("Customer stock", customer),
                ("Sell-through", customer),
            ):
                if owner and (day := history.get((label, owner, pid))) and day <= end:
                    c[label] += 1
                    supported.add(pid)
            if distributor is None:
                continue
            dispatch = shipments.get((distributor, pid), ())
            purchases = [day for cid, day in sellout.get((distributor, pid), ()) if cid == customer]
            if any(day <= end for _, day in dispatch):
                c["Shipped"] += 1
                supported.add(pid)
            if any(day <= end for day in purchases):
                c["DSI purchases"] += 1
                supported.add(pid)
            if any(start <= day <= end for _, day in dispatch):
                shipped.append(pid)
            if any(start <= day <= end for day in purchases):
                sold.append(pid)
        # Keep all competitors, including older stock and retired variants. Never use
        # a current lifecycle flag to make contradictory historical evidence disappear.
        winner = intersect_eligible_with_shipment_ids(ids, shipped)
        if winner and sold == [winner] and supported == {winner}:
            counts[winner]["Agreed in window"] += 1
        for pid in supported:
            counts[pid]["Supported"] += 1
            if len(supported) > 1:
                counts[pid]["Competing variants"] += 1

    alias = index.steward_alias_by_key.get(_product_token_key(candidate["token"]))

    def rank(s):
        c = counts[s["dim_id"]]
        return (
            c["Agreed in window"],
            c["DSI purchases"],
            c["Sell-through"],
            c["Customer stock"],
            c["Landed"],
            c["Shipped"],
            c["Distributor stock"],
            c["Eligible"],
            s["score"],
            s["dim_id"] == alias,
        )

    suggestions.sort(key=rank, reverse=True)
    for suggestion in suggestions:
        pid = suggestion["dim_id"]
        c = counts[pid]
        p = index.products_by_id.get(pid)
        details = [
            f"{key} {c[key]}/{n}"
            for key in (
                "Eligible",
                "Shipped",
                "Landed",
                "DSI purchases",
                "Distributor stock",
                "Customer stock",
                "Sell-through",
                "Agreed in window",
                "Competing variants",
            )
            if c[key] or key == "Eligible"
        ]
        if p and p.launch_date and p.retired_date and p.retired_date < p.launch_date:
            details.append("Retirement precedes launch")
        elif p and not _product_eligible_for_dsi_auto(p, None):
            details.append("Inactive or retired")
        if not c["Supported"]:
            details.append("No positive history found")
        if pid == alias:
            details.append("Existing global alias (unscoped)")
        suggestion["support"] = " · ".join(details)

    top = suggestions[0]
    c = counts[top["dim_id"]]
    if candidate["plan_class"] != "ambiguous_eligible":
        candidate["match_reason"] = top["reason"]
        return
    if (
        candidate["match_reason"]
        not in {"exact_key_collision:trailer_stripped", "exact_key_collision:inferred_base"}
        and c["Agreed in window"] == n
        and c["Eligible"] == n
    ):
        candidate["plan_class"] = "ready_to_map"
        candidate["match_reason"] = (
            "Exact match confirmed by shipment, DSI and dates in every scope"
        )
    else:
        candidate["match_reason"] = (
            f"Multiple catalogue matches · {c['Supported']}/{n} scopes with history"
        )
        if c["Competing variants"]:
            candidate["match_reason"] += " · competing variants"
        elif sum(bool(counts[pid]["Supported"]) for pid in ids) > 1:
            candidate["match_reason"] += " · different variants across windows"
        elif c["Eligible"] and (c["DSI purchases"] or c["Sell-through"] or c["Customer stock"]):
            candidate["confidence_band"] = "medium"


def corroborate_product_twins(
    db: Session,
    tenant_id: str,
    index: ProductResolutionIndex | None,
    candidates: list[dict[str, Any]],
    rows: list[ImportCporHistoricalStagingLine],
    parties: list[dict[str, Any]] | None = None,
) -> None:
    """Read each source once. Positive history is advisory through each window end."""
    products = {
        c["token"]: c for c in candidates if c["suggestions"] and c["plan_class"] != "ready_to_map"
    }
    party_ids = {
        (c["entity"], c["token"]): [s["dim_id"] for s in c["suggestions"]] for c in parties or []
    }
    scopes = defaultdict(set)
    party_scopes = defaultdict(set)
    distributors, customers, product_ids, ends = set(), set(), set(), set()
    for row in rows:
        d, c, p = row.resolved_distributor_id, row.resolved_customer_id, row.resolved_product_id
        start, end = row.window_start, row.window_end
        token = (row.sales_model_token or "").strip()
        if not p and token in products:
            scopes[token].add((d, c, start, end))
            if start and end and start <= end:
                ends.add(end)
                if d:
                    distributors.add(d)
                if c:
                    customers.add(c)
        if not p or not start or not end or start > end:
            continue
        for entity, raw, missing, other, owners, others in (
            ("customer", row.customer_token, c, d, customers, distributors),
            ("distributor", row.distributor_token, d, c, distributors, customers),
        ):
            key = (entity, (raw or "").strip())
            if not missing and other and party_ids.get(key):
                party_scopes[key].add((other, p, end))
                owners.update(party_ids[key])
                others.add(other)
                product_ids.add(p)
                ends.add(end)

    shipments: Evidence = defaultdict(set)
    sellout: Evidence = defaultdict(set)
    history: dict[tuple[str, int, int], date] = {}
    if ends:
        end = max(ends)
        product_ids.update(s["dim_id"] for item in products.values() for s in item["suggestions"])
        schema = inspect(db.connection())
        shipment = shipment_evidence_read_model()
        if distributors and products and schema.has_table(shipment.__tablename__):
            stmt = (
                select(
                    shipment.distributor_id,
                    shipment.product_id,
                    shipment.ship_confirm_date,
                    shipment.pod_date,
                )
                .join(ImportJob, ImportJob.id == shipment.import_job_id)
                .where(
                    tenant_scope_predicate(ImportJob, tenant_id),
                    shipment.distributor_id.in_(distributors),
                    shipment.product_id.in_(product_ids),
                    shipment.ship_confirm_date <= end,
                    shipment.line_state == "shipped",
                    shipment.quantity > 0,
                    shipment.product_resolution_status.in_(("resolved", "resolved_unique")),
                )
                .distinct()
            )
            for dist, pid, day, landed in db.execute(stmt):
                shipments[dist, pid].add((0, day))
                if landed and landed >= day:
                    key = ("Landed", dist, pid)
                    history[key] = min(landed, history.get(key, landed))

        sale = FactSalesSellout
        if customers and distributors and schema.has_table(sale.__tablename__):
            stmt = (
                select(
                    sale.distributor_id, sale.product_id, sale.customer_id, sale.transaction_date
                )
                .where(
                    tenant_scope_predicate(sale, tenant_id),
                    sale.distributor_id.in_(distributors),
                    sale.product_id.in_(product_ids),
                    sale.customer_id.in_(customers),
                    sale.transaction_date <= end,
                    sale.units > 0,
                    sale.staging_line_id.is_not(None),
                )
                .distinct()
            )
            for dist, pid, customer, day in db.execute(stmt):
                sellout[dist, pid].add((customer, day))

        # Earliest positive snapshot tells us whether there was stock by a date,
        # never how much was still available at that date.
        for model, owner, owners, label in (
            (
                FactInventoryDistributor,
                FactInventoryDistributor.distributor_id,
                distributors,
                "Distributor stock",
            ),
            (FactInventoryCustomer, FactInventoryCustomer.customer_id, customers, "Customer stock"),
        ):
            if products and owners and schema.has_table(model.__tablename__):
                stmt = (
                    select(owner, model.product_id, func.min(model.as_of_date))
                    .where(
                        tenant_scope_predicate(model, tenant_id),
                        owner.in_(owners),
                        model.product_id.in_(product_ids),
                        model.as_of_date <= end,
                        model.on_hand_units > 0,
                    )
                    .group_by(owner, model.product_id)
                )
                for party, pid, day in db.execute(stmt):
                    history[label, party, pid] = day

        st = FactCustomerSellthrough
        if products and customers and schema.has_table(st.__tablename__):
            stmt = (
                select(
                    st.customer_id,
                    st.product_id,
                    st.period_type,
                    func.min(st.period_start_date).filter(
                        st.units_sold > 0, st.is_mtd_estimate.is_(False)
                    ),
                    func.min(st.period_start_date).filter(st.reported_soh > 0),
                )
                .where(
                    tenant_scope_predicate(st, tenant_id),
                    st.customer_id.in_(customers),
                    st.product_id.in_(product_ids),
                    st.period_start_date <= end,
                )
                .group_by(st.customer_id, st.product_id, st.period_type)
            )
            for cid, pid, grain, sold, stock in db.execute(stmt):
                for label, first in (("Sell-through", sold), ("Customer stock", stock)):
                    if first:
                        key = (label, cid, pid)
                        day = period_end(first, grain)
                        history[key] = min(day, history.get(key, day))

    if index is not None:
        for token, candidate in products.items():
            _support(candidate, scopes[token], index, shipments, sellout, history)

    for item in parties or []:
        group = party_scopes[item["entity"], item["token"]]
        for suggestion in item["suggestions"]:
            pid = suggestion["dim_id"]
            matches = 0
            for other, product, cutoff in group:
                d, c = (other, pid) if item["entity"] == "customer" else (pid, other)
                matches += any(
                    cid == c and day <= cutoff for cid, day in sellout.get((d, product), ())
                )
            if group:
                suggestion["support"] = (
                    f"DSI purchases by window end in {matches}/{len(group)} comparable scopes"
                )
            if matches and suggestion is item["suggestions"][0] and suggestion.get("evidence"):
                item["confidence_band"] = "medium"
