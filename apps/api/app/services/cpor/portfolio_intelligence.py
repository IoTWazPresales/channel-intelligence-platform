"""CPOR portfolio intelligence (A2-U1) — A2-01 / A2-02 / A2-06.

Compute and aggregate in USD; ZAR is summed from each line's own totals (per-case FX).
Voided / zero-estimate lines excluded (same rule as pivot). Support below zero counts as zero, and the
units of such a line stay in the averages, as those of a line made in CIP with support 0 do. The units of a
line whose support is not known are left out of support per unit sold.
Claim rate (A2-03) is intentionally absent — see COMMERCIAL_SEMANTICS non-computable register.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer, DimProduct
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.case_customers import case_customer_ids, case_of_customer, line_customer_id
from app.services.cpor.intelligence_scope import where_commercial_intelligence
from app.services.cpor.evidence_basis import (
    CLAIM_EVIDENCED,
    evidence_basis_counts,
    load_evidence_basis_by_case,
)
from app.services.cpor.pivot import (
    claims_back_by_tenant,
    counted_support,
    counted_ttl_support_usd,
    is_voided_line,
    support_unknown,
)


def build_portfolio_intelligence(
    session: Session, *, tenant_id: str | None = None, customer_id: int | None = None,
    bu: str | None = None, include_incremental: bool = True,
) -> dict[str, Any]:
    """Portfolio aggregates over non-superseded cases.

    Query filters select cases/lines before every rollup, including ratio
    denominators. The query caller omits the separate incremental-cost summary;
    that summary has its own cohort and is not one of these governed measures.
    Existing owner-surface calls without arguments retain their full payload.
    """
    scoped = tenant_id is not None or customer_id is not None or bu is not None
    stmt = (
        select(CporCase)
        .where(CporCase.superseded_by_case_id.is_(None))
        .where(where_commercial_intelligence())
        .options(joinedload(CporCase.lines))
    )
    if tenant_id is not None:
        stmt = stmt.where(CporCase.tenant_id == tenant_id)
    if customer_id is not None:
        stmt = stmt.where(case_of_customer(customer_id))
    # My accounts limits the cases and their lines for every read (``db/case_line_scope.py``).
    cases = list(
        session.scalars(stmt).unique().all()
    )
    if not cases:
        return _empty_payload(cases_in_scope=0, lines_included=0, tenant_id=tenant_id)

    customer_ids = {c for case in cases for c in case_customer_ids(case, case.lines or [])}
    cust_rows = (
        session.execute(
            select(DimCustomer.id, DimCustomer.code, DimCustomer.name).where(
                DimCustomer.id.in_(customer_ids)
            )
        ).all()
        if customer_ids
        else []
    )
    cust_meta = {int(r[0]): (r[1], r[2]) for r in cust_rows}

    product_ids: set[int] = set()
    for case in cases:
        for line in case.lines or []:
            if line.product_id is not None:
                product_ids.add(int(line.product_id))
    prod_rows = (
        session.execute(
            select(DimProduct.id, DimProduct.product_line).where(DimProduct.id.in_(product_ids))
        ).all()
        if product_ids
        else []
    )
    bu_by_product = {
        int(r[0]): (str(r[1]).strip() if r[1] else None) or "(unassigned)" for r in prod_rows
    }
    # Do not mutate ORM relationships: another caller may reuse this session.
    lines_by_case = {
        int(case.id): [
            line for line in case.lines or []
            if (customer_id is None or line_customer_id(line, case) == customer_id)
            and (bu is None or bu_by_product.get(line.product_id, "(unassigned)").casefold() == bu.strip().casefold())
        ]
        for case in cases
    }
    if bu is not None:
        cases = [case for case in cases if lines_by_case[int(case.id)]]
        if not cases:
            return _empty_payload(cases_in_scope=0, lines_included=0, tenant_id=tenant_id)

    by_customer: dict[int, dict[str, float]] = defaultdict(
        lambda: {
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "sold_usd": 0.0,
            "sold_zar": 0.0,
            **_NOTHING_SEEN,
        }
    )
    by_bu: dict[str, dict[str, float]] = defaultdict(
        lambda: {
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "sold_usd": 0.0,
            "sold_zar": 0.0,
            **_NOTHING_SEEN,
        }
    )
    by_promo: dict[str, dict[str, float]] = defaultdict(
        lambda: {
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "sold_usd": 0.0,
            "sold_zar": 0.0,
            **_NOTHING_SEEN,
        }
    )

    tot_usd = 0.0
    tot_zar = 0.0
    tot_est = 0.0
    tot_res = 0.0
    tot_sold_usd = tot_sold_zar = 0.0  # units sold on lines whose support is known
    lines_included = 0
    lines_excluded_voided = 0
    claim_usd = 0.0
    claim_zar = 0.0
    claim_est = 0.0
    claim_res = 0.0
    claim_sold_usd = claim_sold_zar = 0.0
    claim_lines = 0
    whole, claim = dict(_NOTHING_SEEN), dict(_NOTHING_SEEN)

    basis_by = load_evidence_basis_by_case(session, cases)
    mix = evidence_basis_counts(basis_by)
    claims_back_of = claims_back_by_tenant()

    for case in cases:
        claims_back = claims_back_of(getattr(case, "tenant_id", None))
        promo = (case.promotion_type or "").strip() or "(unknown)"
        is_claim = basis_by.get(int(case.id)) == CLAIM_EVIDENCED
        for line in lines_by_case[int(case.id)]:
            if is_voided_line(line):
                lines_excluded_voided += 1
                continue
            try:
                est = float(line.estimate_qty or 0)
            except (TypeError, ValueError):
                est = 0.0
            if est <= 0:
                lines_excluded_voided += 1
                continue

            usd = counted_ttl_support_usd(line, claims_back=claims_back)
            local = counted_support(line, "ttl_support", claims_back=claims_back)
            zar = None if local is None else float(local)
            usd_v = float(usd) if usd is not None else 0.0
            zar_v = float(zar) if zar is not None else 0.0
            res = float(line.result_qty) if line.result_qty is not None else 0.0

            sold_usd = res if usd is not None else 0.0
            sold_zar = res if zar is not None else 0.0

            tot_usd += usd_v
            tot_zar += zar_v
            tot_est += est
            tot_res += res
            tot_sold_usd += sold_usd
            tot_sold_zar += sold_zar
            lines_included += 1
            if is_claim:
                claim_usd += usd_v
                claim_zar += zar_v
                claim_est += est
                claim_res += res
                claim_sold_usd += sold_usd
                claim_sold_zar += sold_zar
                claim_lines += 1

            line_bu = bu_by_product.get(int(line.product_id), "(unassigned)") if line.product_id else "(unassigned)"

            buckets = (by_customer[line_customer_id(line, case) or 0], by_bu[line_bu], by_promo[promo])
            unknown = support_unknown(line, claims_back=claims_back)
            for seen in (*buckets, whole, *((claim,) if is_claim else ())):
                seen["unknown"] += unknown
                seen["known_usd"] += usd is not None
                seen["known_zar"] += zar is not None
            for bucket in buckets:
                bucket["support_usd"] += usd_v
                bucket["support_zar"] += zar_v
                bucket["estimate_qty"] += est
                bucket["result_qty"] += res
                bucket["sold_usd"] += sold_usd
                bucket["sold_zar"] += sold_zar

    delivery_rate = (tot_res / tot_est) if tot_est > 0 else None
    support_per_unit_usd = (tot_usd / tot_sold_usd) if tot_sold_usd > 0 else None
    support_per_unit_zar = (tot_zar / tot_sold_zar) if tot_sold_zar > 0 else None

    def _rate(bucket: dict[str, float]) -> float | None:
        e = bucket["estimate_qty"]
        return (bucket["result_qty"] / e) if e > 0 else None

    def _spu_usd(bucket: dict[str, float]) -> float | None:
        r = bucket["sold_usd"]
        return (bucket["support_usd"] / r) if r > 0 else None

    def _spu_zar(bucket: dict[str, float]) -> float | None:
        r = bucket["sold_zar"]
        return (bucket["support_zar"] / r) if r > 0 else None

    customers_out = []
    for cid, b in sorted(by_customer.items(), key=lambda kv: -kv[1]["support_usd"]):
        code, name = cust_meta.get(cid, (None, None))
        customers_out.append(
            {
                "customer_id": cid,
                "customer_code": code,
                "customer_name": name,
                "support_usd": _support(b["support_usd"], b, "usd"),
                "support_zar": _support(b["support_zar"], b, "zar"),
                "estimate_qty": round(b["estimate_qty"], 4),
                "result_qty": round(b["result_qty"], 4),
                "delivery_rate": _rate(b),
                "support_per_unit_sold_usd": _spu_usd(b),
                "support_per_unit_sold_zar": _spu_zar(b),
            }
        )

    bu_out = []
    for bu, b in sorted(by_bu.items(), key=lambda kv: -kv[1]["support_usd"]):
        bu_out.append(
            {
                "bu": bu,
                "support_usd": _support(b["support_usd"], b, "usd"),
                "support_zar": _support(b["support_zar"], b, "zar"),
                "estimate_qty": round(b["estimate_qty"], 4),
                "result_qty": round(b["result_qty"], 4),
                "delivery_rate": _rate(b),
                "support_per_unit_sold_usd": _spu_usd(b),
                "support_per_unit_sold_zar": _spu_zar(b),
            }
        )

    promo_out = []
    for promo, b in sorted(by_promo.items(), key=lambda kv: -kv[1]["support_usd"]):
        promo_out.append(
            {
                "promotion_type": promo,
                "support_usd": _support(b["support_usd"], b, "usd"),
                "support_zar": _support(b["support_zar"], b, "zar"),
                "estimate_qty": round(b["estimate_qty"], 4),
                "result_qty": round(b["result_qty"], 4),
                "delivery_rate": _rate(b),
                "support_per_unit_sold_usd": _spu_usd(b),
                "support_per_unit_sold_zar": _spu_zar(b),
            }
        )

    from app.services.cpor.incremental_unit_cost import build_portfolio_incremental_summary

    # This separate metric has no matching filter contract. Never attach an
    # unfiltered supplement to a scoped portfolio, even for a direct caller.
    incremental = build_portfolio_incremental_summary(session) if include_incremental and not scoped else None

    claim_delivery = (claim_res / claim_est) if claim_est > 0 else None
    claim_spu_usd = (claim_usd / claim_sold_usd) if claim_sold_usd > 0 else None
    claim_spu_zar = (claim_zar / claim_sold_zar) if claim_sold_zar > 0 else None

    return {
        "currency_compute": "USD",
        "currency_display_secondary": tenant_currency_code(tenant_id or "default"),
        "fx_note": (
            "ZAR totals sum each line at its case FX (booked or floating); "
            "never one period rate applied to a USD total."
        ),
        "cases_in_scope": len(cases),
        "lines_included": lines_included,
        "lines_excluded_voided": lines_excluded_voided,
        "evidence_basis_mix": mix,
        "evidence_basis_note": (
            "Headline totals mix all CIP cases. claim_evidenced_only is the same formulas "
            "restricted to cases with cpor_claim_evidence_line rows. Source-attested history "
            "is not in these support/delivery figures (those cases often have no result_qty)."
        ),
        "totals": {
            "support_usd": _support(tot_usd, whole, "usd"),
            "support_zar": _support(tot_zar, whole, "zar"),
            "estimate_qty": round(tot_est, 4),
            "result_qty": round(tot_res, 4),
            "delivery_rate": delivery_rate,
            "support_per_unit_sold_usd": support_per_unit_usd,
            "support_per_unit_sold_zar": support_per_unit_zar,
        },
        "claim_evidenced_only": {
            "cases_in_scope": mix.get(CLAIM_EVIDENCED, 0),
            "lines_included": claim_lines,
            "support_usd": _support(claim_usd, claim, "usd"),
            "support_zar": _support(claim_zar, claim, "zar"),
            "estimate_qty": round(claim_est, 4),
            "result_qty": round(claim_res, 4),
            "delivery_rate": claim_delivery,
            "support_per_unit_sold_usd": claim_spu_usd,
            "support_per_unit_sold_zar": claim_spu_zar,
        },
        "incremental_unit_cost": incremental,
        "by_customer": customers_out,
        "by_bu": bu_out,
        "by_promotion_type": promo_out,
    }


# Lines without a known support because the cost is missing below zero, and lines with one.
_NOTHING_SEEN = {"unknown": 0, "known_usd": 0, "known_zar": 0}


def _support(total: float, seen: dict[str, float], currency: str) -> float | None:
    """A total; None when a line without a cost is below zero and no other line gives an amount."""
    return None if seen["unknown"] and not seen[f"known_{currency}"] else round(total, 4)


def _empty_payload(*, cases_in_scope: int, lines_included: int, tenant_id: str | None) -> dict[str, Any]:
    return {
        "currency_compute": "USD",
        "currency_display_secondary": tenant_currency_code(tenant_id or "default"),
        "fx_note": (
            "ZAR totals sum each line at its case FX (booked or floating); "
            "never one period rate applied to a USD total."
        ),
        "cases_in_scope": cases_in_scope,
        "lines_included": lines_included,
        "lines_excluded_voided": 0,
        "evidence_basis_mix": {"claim_evidenced": 0, "source_attested": 0, "none": 0},
        "evidence_basis_note": (
            "Headline totals mix all CIP cases. claim_evidenced_only is the same formulas "
            "restricted to cases with cpor_claim_evidence_line rows."
        ),
        "totals": {
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "delivery_rate": None,
            "support_per_unit_sold_usd": None,
            "support_per_unit_sold_zar": None,
        },
        "claim_evidenced_only": {
            "cases_in_scope": 0,
            "lines_included": 0,
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "delivery_rate": None,
            "support_per_unit_sold_usd": None,
            "support_per_unit_sold_zar": None,
        },
        "by_customer": [],
        "by_bu": [],
        "by_promotion_type": [],
    }
