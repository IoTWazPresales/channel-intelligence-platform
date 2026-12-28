"""History shown next to CPOR suggestions that a person must confirm.

Advisory text and order only. Which version of an exactly matched name a row means is decided per row
in :mod:`app.services.cpor.historical_import.product_versions`.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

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
from app.services.imports.parsers.customer_sell_through_grain import period_end
from app.services.imports.product_version_evidence import Shipment
from app.services.imports.shipment_evidence_read import shipment_evidence_read_model
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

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
        supported = set()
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
        for pid in supported:
            counts[pid]["Supported"] += 1
            if len(supported) > 1:
                counts[pid]["Competing variants"] += 1

    alias = index.steward_alias_by_key.get(_product_token_key(candidate["token"]))

    def rank(s):
        c = counts[s["dim_id"]]
        return (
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

    candidate["match_reason"] = suggestions[0]["reason"]


@dataclass(frozen=True)
class SupportHistory:
    """Earliest positive day of each kind of history, for every owner of the products read."""

    shipments: Evidence
    sellout: Evidence
    #: (label, owner, product) -> first day
    first: dict[tuple[str, int, int], date]


_NO_HISTORY = SupportHistory({}, {}, {})


def load_support_history(
    db: Session, tenant_id: str, *, product_ids: Iterable[int], sellout_ids: Iterable[int], until: date,
    shipped_lines: Iterable[Shipment] | None = None,
) -> SupportHistory:
    """Read each source once. Only the earliest day matters: every question is "by this date?".

    ``shipped_lines`` (``product_version_evidence.load_shipments``) saves reading them again."""
    products, sold_products = sorted(set(product_ids)), sorted(set(product_ids) | set(sellout_ids))
    shipments: Evidence = defaultdict(set)
    sellout: Evidence = defaultdict(set)
    history: dict[tuple[str, int, int], date] = {}
    schema = inspect(db.connection())
    shipment = shipment_evidence_read_model()
    if shipped_lines is not None:
        wanted = set(products)
        for dist, pid, day, landed, _units in shipped_lines:
            if dist is None or pid not in wanted or day is None or day > until:
                continue
            shipments[dist, pid].add((0, day))
            if landed and landed >= day:
                key = ("Landed", dist, pid)
                history[key] = min(landed, history.get(key, landed))
        for key, days in shipments.items():
            shipments[key] = {min(days)}
    elif products and schema.has_table(shipment.__tablename__):
        landed_after_shipping = shipment.pod_date >= shipment.ship_confirm_date
        stmt = (
            select(
                shipment.distributor_id,
                shipment.product_id,
                func.min(shipment.ship_confirm_date),
                func.min(shipment.pod_date).filter(landed_after_shipping),
            )
            .join(ImportJob, ImportJob.id == shipment.import_job_id)
            .where(
                tenant_scope_predicate(ImportJob, tenant_id),
                shipment.distributor_id.is_not(None),
                shipment.product_id.in_(products),
                shipment.ship_confirm_date <= until,
                shipment.line_state == "shipped",
                shipment.quantity > 0,
                shipment.product_resolution_status.in_(("resolved", "resolved_unique")),
            )
            .group_by(shipment.distributor_id, shipment.product_id)
        )
        for dist, pid, day, landed in db.execute(stmt):
            shipments[dist, pid].add((0, day))
            if landed:
                history["Landed", dist, pid] = landed

    sale = FactSalesSellout
    if sold_products and schema.has_table(sale.__tablename__):
        stmt = (
            select(sale.distributor_id, sale.product_id, sale.customer_id, func.min(sale.transaction_date))
            .where(
                tenant_scope_predicate(sale, tenant_id),
                sale.distributor_id.is_not(None),
                sale.customer_id.is_not(None),
                sale.product_id.in_(sold_products),
                sale.transaction_date <= until,
                sale.units > 0,
                sale.staging_line_id.is_not(None),
            )
            .group_by(sale.distributor_id, sale.product_id, sale.customer_id)
        )
        for dist, pid, customer, day in db.execute(stmt):
            sellout[dist, pid].add((customer, day))

    # Earliest positive snapshot tells us whether there was stock by a date,
    # never how much was still available at that date.
    for model, owner, label in (
        (FactInventoryDistributor, FactInventoryDistributor.distributor_id, "Distributor stock"),
        (FactInventoryCustomer, FactInventoryCustomer.customer_id, "Customer stock"),
    ):
        if products and schema.has_table(model.__tablename__):
            stmt = (
                select(owner, model.product_id, func.min(model.as_of_date))
                .where(
                    tenant_scope_predicate(model, tenant_id),
                    model.product_id.in_(products),
                    model.as_of_date <= until,
                    model.on_hand_units > 0,
                )
                .group_by(owner, model.product_id)
            )
            for party, pid, day in db.execute(stmt):
                history[label, party, pid] = day

    st = FactCustomerSellthrough
    if products and schema.has_table(st.__tablename__):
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
                st.product_id.in_(products),
                st.period_start_date <= until,
            )
            .group_by(st.customer_id, st.product_id, st.period_type)
        )
        for cid, pid, grain, sold, stock in db.execute(stmt):
            for label, first in (("Sell-through", sold), ("Customer stock", stock)):
                if first:
                    key = (label, cid, pid)
                    day = period_end(first, grain)
                    history[key] = min(day, history.get(key, day))
    return SupportHistory(shipments, sellout, history)


def add_history_support(
    db: Session,
    tenant_id: str,
    index: ProductResolutionIndex | None,
    candidates: list[dict[str, Any]],
    rows: list[ImportCporHistoricalStagingLine],
    parties: list[dict[str, Any]] | None = None,
    store: HistoryStore | None = None,
) -> None:
    """Positive history is advisory through each window end. ``store`` reuses what it already read."""
    products = {
        c["token"]: c for c in candidates if c["suggestions"] and c["plan_class"] == "needs_review"
    }
    party_ids = {
        (c["entity"], c["token"]): [s["dim_id"] for s in c["suggestions"]] for c in parties or []
    }
    scopes = defaultdict(set)
    party_scopes = defaultdict(set)
    product_ids, ends = set(), set()
    for row in rows:
        d, c, p = row.resolved_distributor_id, row.resolved_customer_id, row.resolved_product_id
        start, end = row.window_start, row.window_end
        token = (row.sales_model_token or "").strip()
        if not p and token in products:
            scopes[token].add((d, c, start, end))
            if start and end and start <= end:
                ends.add(end)
        if not p or not start or not end or start > end:
            continue
        for entity, raw, missing, other in (
            ("customer", row.customer_token, c, d),
            ("distributor", row.distributor_token, d, c),
        ):
            key = (entity, (raw or "").strip())
            if not missing and other and party_ids.get(key):
                party_scopes[key].add((other, p, end))
                product_ids.add(p)
                ends.add(end)

    read = _NO_HISTORY
    if ends:
        wanted = {
            "product_ids": {s["dim_id"] for item in products.values() for s in item["suggestions"]},
            "sellout_ids": product_ids,
            "until": max(ends),
        }
        read = (
            store.support_history(db, tenant_id=tenant_id, **wanted)
            if store is not None
            else load_support_history(db, tenant_id, **wanted)
        )

    if index is not None:
        for token, candidate in products.items():
            _support(candidate, scopes[token], index, read.shipments, read.sellout, read.first)

    for item in parties or []:
        group = party_scopes[item["entity"], item["token"]]
        for suggestion in item["suggestions"]:
            pid = suggestion["dim_id"]
            matches = 0
            for other, product, cutoff in group:
                d, c = (other, pid) if item["entity"] == "customer" else (pid, other)
                matches += any(
                    cid == c and day <= cutoff for cid, day in read.sellout.get((d, product), ())
                )
            if group:
                suggestion["support"] = (
                    f"DSI purchases by window end in {matches}/{len(group)} comparable scopes"
                )
            if matches and suggestion is item["suggestions"][0] and suggestion.get("evidence"):
                item["confidence_band"] = "medium"
