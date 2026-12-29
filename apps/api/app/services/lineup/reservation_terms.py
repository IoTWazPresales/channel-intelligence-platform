"""What one line-up item needs before its reservation can be calculated.

One place for the budget position, the budget ledger, the planner's budget check and the line-up
profit endpoint, so they always show the same reservation (Warren 2026-12-26):

* **Customer margin and rebate**: the customer's own ``commercial_customer_term``.
* **Distributor**: the first of these that names one (Warren 2026-12-27):
  1. the customer's current line-up lines for the same product (a line-up case that has not been
     superseded);
  2. the distributors that shipped this product to this customer;
  3. the distributors that shipped anything to this customer in the last 12 months.
  Only current shipped rows of ``fact_inbound_shipment`` count: an open order has not shipped, and
  a closed row is an older copy.
  **Distributor margin**: that distributor's own ``commercial_distributor_term``. Several
  distributors with the same margin use that margin.
* **SRP**: ``msrp_local`` of the customer's newest current line for the product, else the newest
  current line for the product. ``dap_evidence_local`` is the *result* of the price chain in the
  cost currency, so it is never read as a shelf price.
* **Reserve, VAT and exchange rate**: the product's values for the line-up's quarter
  (``quarter_values``). The cost is not needed.
* **Import tax**: the SRP line's own rate when the file gave one, else 0 (the chain's default).

There is no company-wide margin. A missing input is a reason to skip the item, with the customer
or distributor named. Nothing is filled in.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.commercial_planner import (
    CommercialCustomerTerm,
    CommercialDistributorTerm,
)
from app.models.dimensions import DimCustomer, DimDistributor
from app.models.facts import FactInboundShipment
from app.services.commercial_planner.quarter_values import (
    RESERVATION_FIELDS,
    ProductValues,
    ValueBook,
    load_values,
    missing_fields,
)
from app.services.lineup.profit_reservation import compute_profit_with_reservation

ZERO_QTY = "zero_quantity"
MISSING_SKU = "missing_sku_assumption"
MISSING_SRP = "missing_srp"
NO_CUSTOMER = "no_customer"
MISSING_CUSTOMER_TERMS = "missing_customer_terms"
NO_DISTRIBUTOR = "no_distributor_found"
DISTRIBUTOR_MARGINS_DIFFER = "distributor_margins_differ"
MISSING_DISTRIBUTOR_TERMS = "missing_distributor_terms"
NOT_CALCULABLE = "inputs_not_calculable"

# Where the distributor came from.
FROM_LINEUP = "lineup"
FROM_PRODUCT_SHIPMENTS = "shipped_product"
FROM_CUSTOMER_SHIPMENTS = "shipped_customer"
RECENT_DAYS = 365


@dataclass(frozen=True)
class DistributorMargin:
    margin_pct: float | None = None
    reason: str | None = None
    missing_ids: tuple[int, ...] = ()
    differing_ids: tuple[int, ...] = ()


@dataclass
class ReservationInputs:
    values: ValueBook = field(default_factory=ValueBook)
    customer_terms: dict[int, tuple[float, float]] = field(default_factory=dict)
    distributor_terms: dict[int, float] = field(default_factory=dict)
    distributors_by_pair: dict[tuple[int, int], set[int]] = field(default_factory=dict)
    distributor_source: dict[tuple[int, int], str] = field(default_factory=dict)
    srp_by_pair: dict[tuple[int, int], tuple[float, float]] = field(default_factory=dict)
    srp_by_product: dict[int, tuple[float, float]] = field(default_factory=dict)
    customer_names: dict[int, str] = field(default_factory=dict)
    distributor_names: dict[int, str] = field(default_factory=dict)

    def srp(self, customer_id: int | None, product_id: int) -> tuple[float, float] | None:
        """(SRP including VAT, import tax) or None."""
        if customer_id is not None:
            own = self.srp_by_pair.get((customer_id, product_id))
            if own is not None:
                return own
        return self.srp_by_product.get(product_id)

    def distributor_margin(self, customer_id: int, product_id: int) -> DistributorMargin:
        return self.margin_of(self.distributors_by_pair.get((customer_id, product_id), ()))

    def margin_of(self, distributor_ids: Iterable[int]) -> DistributorMargin:
        ids = tuple(sorted(distributor_ids))
        if not ids:
            return DistributorMargin(reason=NO_DISTRIBUTOR)
        missing = tuple(i for i in ids if i not in self.distributor_terms)
        if missing:
            return DistributorMargin(reason=MISSING_DISTRIBUTOR_TERMS, missing_ids=missing)
        margins = {self.distributor_terms[i] for i in ids}
        if len(margins) > 1:
            return DistributorMargin(reason=DISTRIBUTOR_MARGINS_DIFFER, differing_ids=ids)
        return DistributorMargin(margin_pct=margins.pop())


def _positive(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if number > 0 else None


def _file_import_tax(chain: Any) -> float:
    if not isinstance(chain, dict) or (chain.get("sources") or {}).get("import_tax_pct") != "file":
        return 0.0
    return float((chain.get("inputs") or {}).get("import_tax_pct") or 0)


def _shipping_distributors(
    session: Session, pairs: set[tuple[int, int]], *, as_of: date
) -> tuple[dict[tuple[int, int], set[int]], dict[int, set[int]]]:
    """Who shipped each product to each customer, and who shipped anything there in 12 months."""
    fact = FactInboundShipment
    shipped = (
        fact.line_state == "shipped",
        fact.superseded_by_fact_id.is_(None),
        fact.distributor_id.is_not(None),
        fact.customer_id.in_(sorted({c for c, _p in pairs})),
    )
    by_product: dict[tuple[int, int], set[int]] = defaultdict(set)
    for cid, pid, did in session.execute(
        select(fact.customer_id, fact.product_id, fact.distributor_id)
        .where(*shipped, fact.product_id.in_(sorted({p for _c, p in pairs})))
        .distinct()
    ).all():
        by_product[(int(cid), int(pid))].add(int(did))
    by_customer: dict[int, set[int]] = defaultdict(set)
    for cid, did in session.execute(
        select(fact.customer_id, fact.distributor_id)
        .where(
            *shipped,
            fact.ship_confirm_date > as_of - timedelta(days=RECENT_DAYS),
            fact.ship_confirm_date <= as_of,
        )
        .distinct()
    ).all():
        by_customer[int(cid)].add(int(did))
    return by_product, by_customer


def load_reservation_inputs(
    session: Session,
    pairs: Iterable[tuple[int | None, int]],
    *,
    extra_distributor_ids: Iterable[int] = (),
    as_of: date | None = None,
) -> ReservationInputs:
    """Read every input once for the given (customer, product) pairs."""
    wanted = {(None if c is None else int(c), int(p)) for c, p in pairs}
    products = sorted({p for _c, p in wanted})
    customers = sorted({c for c, _p in wanted if c is not None})
    out = ReservationInputs()
    if not products:
        return out
    out.values = load_values(session, products, customer_ids=customers)

    by_pair: dict[tuple[int, int], set[int]] = defaultdict(set)
    line = CommercialLineupLine
    for cid, pid, did, msrp, chain in session.execute(
        select(
            line.customer_id,
            line.product_id,
            line.distributor_id,
            line.msrp_local,
            line.pricing_chain_json,
        )
        .join(CommercialLineupCase, CommercialLineupCase.id == line.case_id)
        .where(line.product_id.in_(products), CommercialLineupCase.superseded_by_case_id.is_(None))
        .order_by(line.id.desc())
    ).all():
        key = None if cid is None else (int(cid), int(pid))
        if key is not None and key in wanted and did is not None:
            by_pair[key].add(int(did))
        srp = _positive(msrp)
        if srp is None:
            continue
        priced = (srp, _file_import_tax(chain))
        out.srp_by_product.setdefault(int(pid), priced)
        if key is not None:
            out.srp_by_pair.setdefault(key, priced)
    out.distributor_source = dict.fromkeys(by_pair, FROM_LINEUP)
    unnamed = {(c, p) for c, p in wanted if c is not None and (c, p) not in by_pair}
    if unnamed:
        by_product, by_customer = _shipping_distributors(
            session, unnamed, as_of=as_of or date.today()
        )
        for pair in unnamed:
            if pair in by_product:
                by_pair[pair] = by_product[pair]
                out.distributor_source[pair] = FROM_PRODUCT_SHIPMENTS
            elif pair[0] in by_customer:
                by_pair[pair] = by_customer[pair[0]]
                out.distributor_source[pair] = FROM_CUSTOMER_SHIPMENTS
    out.distributors_by_pair = dict(by_pair)

    if customers:
        for cid, margin, rebate in session.execute(
            select(
                CommercialCustomerTerm.customer_id,
                CommercialCustomerTerm.customer_margin_pct,
                CommercialCustomerTerm.customer_rebate_pct,
            ).where(CommercialCustomerTerm.customer_id.in_(customers))
        ).all():
            out.customer_terms[int(cid)] = (float(margin), float(rebate))
        for cid, name in session.execute(
            select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(customers))
        ).all():
            out.customer_names[int(cid)] = str(name)

    distributors = sorted(
        {d for ids in by_pair.values() for d in ids} | {int(d) for d in extra_distributor_ids}
    )
    if distributors:
        for did, margin in session.execute(
            select(
                CommercialDistributorTerm.distributor_id,
                CommercialDistributorTerm.distributor_margin_pct,
            ).where(CommercialDistributorTerm.distributor_id.in_(distributors))
        ).all():
            out.distributor_terms[int(did)] = float(margin)
        for did, name in session.execute(
            select(DimDistributor.id, DimDistributor.name).where(DimDistributor.id.in_(distributors))
        ).all():
            out.distributor_names[int(did)] = str(name)
    return out


def reserve_item(
    inputs: ReservationInputs,
    *,
    customer_id: int | None,
    product_id: int,
    units: float,
    quarter: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """(economics, None) for one line-up item of ``quarter``, or (None, reason)."""
    if units <= 0:
        return None, ZERO_QTY
    values: ProductValues | None = inputs.values.get(product_id, quarter, customer_id)
    if values is None or missing_fields(values, RESERVATION_FIELDS):
        return None, MISSING_SKU
    priced = inputs.srp(customer_id, product_id)
    if priced is None:
        return None, MISSING_SRP
    if customer_id is None:
        return None, NO_CUSTOMER
    terms = inputs.customer_terms.get(customer_id)
    if terms is None:
        return None, MISSING_CUSTOMER_TERMS
    distributor = inputs.distributor_margin(customer_id, product_id)
    if distributor.margin_pct is None:
        return None, distributor.reason
    economics = compute_profit_with_reservation(
        net_requirement_units=units,
        target_srp_local=priced[0],
        promo_srp_local=None,
        controlled_cost_amount=values.controlled_cost_amount,
        reserve_total_pct=values.reserve_total_pct,
        promo_reserve_split_pct=values.promo_reserve_split_pct,
        customer_margin_pct=terms[0],
        customer_rebate_pct=terms[1],
        distributor_margin_pct=distributor.margin_pct,
        import_tax_pct=priced[1],
        vat_rate_pct=values.vat_rate_pct,
        fx_plan_currency_per_cost_currency=values.fx_plan_currency_per_cost_currency,
    )
    if economics["reservation"]["total"] is None:
        return None, NOT_CALCULABLE
    return economics, None
