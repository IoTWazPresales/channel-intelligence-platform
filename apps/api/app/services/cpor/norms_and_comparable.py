"""CPOR A2-04 support norms + A2-05 comparable-case ranking.

Norms: trailing N quarters (tenant config default 4) — absolute support (USD + ZAR)
and unit support-% of SRP. Quarters from line ``pod_quarter`` (normalized) with
case ``window_start`` fallback.

Comparable: same customer only. Other customers are excluded and an empty list states why.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer, DimProduct
from app.services.cpor.case_customers import case_customer_ids, line_customer_id
from app.services.cpor.intelligence_scope import where_commercial_intelligence
from app.services.commercial_tenant_profile import (
    SUPPORT_NORMS_TRAILING_QUARTERS as TENANT_NORMS_DEFAULT,
    support_norms_trailing_quarters,
    tenant_currency_code,
)
from app.services.cpor.evidence_basis import (
    SOURCE_ATTESTED,
    evidence_basis_counts,
    load_evidence_basis_by_case,
    unmatched_file_evidence_rows,
)
from app.services.cpor.pivot import (
    SUPPORT_RULE_FIELDS,
    claims_back_by_tenant,
    counted_support,
    counted_ttl_support_usd,
    is_voided_line,
    support_unknown,
)

_Q_RE = re.compile(r"^(?:20)?(\d{2})Q([1-4])$", re.IGNORECASE)


def _window_provenance(*, query_override: int | None, n: int) -> dict[str, Any]:
    """Prove whether trailing window came from tenant profile vs env/query."""
    env_raw = os.environ.get("SUPPORT_NORMS_TRAILING_QUARTERS")
    env_set = bool(env_raw and str(env_raw).strip())
    if query_override is not None:
        source = "query_param"
    elif env_set:
        source = "env_override"
    else:
        source = "commercial_tenant_profile"
    return {
        "window_source": source,
        "env_override_active": bool(env_set and query_override is None),
        "tenant_profile_default": int(TENANT_NORMS_DEFAULT),
        "trailing_quarters": n,
    }


def normalize_quarter_label(raw: str | None, *, fallback: date | None = None) -> str | None:
    """Normalize ``2025Q2`` / ``25Q2`` / ``26Q1`` → ``2025Q2``-style YYYYQn."""
    if raw and str(raw).strip():
        m = _Q_RE.match(str(raw).strip().upper().replace(" ", ""))
        if m:
            yy = int(m.group(1))
            year = 2000 + yy if yy < 100 else yy
            return f"{year}Q{m.group(2)}"
    if fallback is not None:
        q = (fallback.month - 1) // 3 + 1
        return f"{fallback.year}Q{q}"
    return None


def quarter_index(label: str) -> int | None:
    m = _Q_RE.match(label.strip().upper())
    if not m:
        return None
    yy = int(m.group(1))
    year = 2000 + yy if yy < 100 else yy
    return year * 4 + int(m.group(2))


def trailing_quarter_labels(latest: str, n: int) -> list[str]:
    idx = quarter_index(latest)
    if idx is None or n <= 0:
        return []
    out: list[str] = []
    for i in range(n):
        cur = idx - i
        year = (cur - 1) // 4
        q = ((cur - 1) % 4) + 1
        out.append(f"{year}Q{q}")
    return out


def _attested_unmatched_payload(session: Session) -> dict[str, Any]:
    rows = unmatched_file_evidence_rows(session, limit=500)
    attested = [r for r in rows if r.get("evidence_basis") == SOURCE_ATTESTED]
    amount_by: dict[str, float] = {}
    for row in attested:
        ccy = (row.get("currency_code") or "(blank)").strip() or "(blank)"
        if row.get("amount") is not None:
            amount_by[ccy] = amount_by.get(ccy, 0.0) + float(row["amount"])
    return {
        "case_count": len(attested),
        "amount_by_currency": {k: round(v, 2) for k, v in sorted(amount_by.items())},
        "note": (
            "Pending-report CN/payment amounts for Case IDs with no cpor_case. "
            "Not mixed into support-%-of-SRP or ttl_support norms."
        ),
    }


def _load_cases(session: Session) -> list[CporCase]:
    return list(
        session.scalars(
            select(CporCase)
            .where(CporCase.superseded_by_case_id.is_(None))
            .where(where_commercial_intelligence())
            .options(
                joinedload(CporCase.lines).load_only(
                    CporCaseLine.id,
                    CporCaseLine.case_id,
                    CporCaseLine.customer_id,
                    CporCaseLine.product_id,
                    CporCaseLine.remark,
                    CporCaseLine.voided_at,
                    CporCaseLine.pod_quarter,
                    CporCaseLine.srp,
                    *(getattr(CporCaseLine, name) for name in SUPPORT_RULE_FIELDS),
                )
            )
        )
        .unique()
        .all()
    )


def _product_bu_map(session: Session, product_ids: set[int]) -> dict[int, str]:
    if not product_ids:
        return {}
    rows = session.execute(
        select(DimProduct.id, DimProduct.product_line).where(DimProduct.id.in_(product_ids))
    ).all()
    return {
        int(r[0]): (str(r[1]).strip() if r[1] else None) or "(unassigned)" for r in rows
    }


def build_support_norms(
    session: Session,
    *,
    trailing_quarters: int | None = None,
) -> dict[str, Any]:
    """A2-04 — per-customer norms over trailing quarters."""
    query_override = trailing_quarters
    tenant_n = support_norms_trailing_quarters()
    n = int(trailing_quarters) if trailing_quarters is not None else tenant_n
    if n <= 0:
        n = tenant_n
    provenance = _window_provenance(query_override=query_override, n=n)

    cases = _load_cases(session)

    # (customer_id, quarter) → accumulators
    cq: dict[tuple[int, str], dict[str, float]] = defaultdict(
        lambda: {
            "support_usd": 0.0,
            "support_zar": 0.0,
            "estimate_qty": 0.0,
            "result_qty": 0.0,
            "support_pct_sum": 0.0,
            "support_pct_n": 0.0,
        }
    )
    all_quarters: set[str] = set()
    claims_back_of = claims_back_by_tenant()

    for case in cases:
        claims_back = claims_back_of(getattr(case, "tenant_id", None))
        for line in case.lines or []:
            if is_voided_line(line):
                continue
            cid = line_customer_id(line, case)
            try:
                est = float(line.estimate_qty or 0)
            except (TypeError, ValueError):
                est = 0.0
            if est <= 0:
                continue
            q_label = normalize_quarter_label(
                getattr(line, "pod_quarter", None),
                fallback=case.window_start,
            )
            if not q_label:
                continue
            if support_unknown(line, claims_back=claims_back):
                continue  # not zero: it would lower the customer's average
            all_quarters.add(q_label)
            usd = counted_ttl_support_usd(line, claims_back=claims_back)
            local = counted_support(line, "ttl_support", claims_back=claims_back)
            zar = None if local is None else float(local)
            bucket = cq[(cid, q_label)]
            bucket["support_usd"] += float(usd) if usd is not None else 0.0
            bucket["support_zar"] += float(zar) if zar is not None else 0.0
            bucket["estimate_qty"] += est
            if line.result_qty is not None:
                bucket["result_qty"] += float(line.result_qty)
            try:
                srp = float(line.srp or 0)
                # No support due is 0% of the price, as it is on a line made in CIP. It is not left out:
                # that would make the usual support of a customer look higher than it was.
                unit = counted_support(line, "support_unit", claims_back=claims_back)
                su = None if unit is None else float(unit)
            except (TypeError, ValueError):
                srp, su = 0.0, None
            if su is not None and srp > 0:
                bucket["support_pct_sum"] += su / srp
                bucket["support_pct_n"] += 1.0

    if not all_quarters:
        return {
            "trailing_quarters": n,
            "window_quarters": [],
            "anchor_quarter": None,
            "by_customer": [],
            "currency_compute": "USD",
            "currency_display_secondary": tenant_currency_code(),
            "evidence_basis_mix": evidence_basis_counts(load_evidence_basis_by_case(session, cases)),
            "attested_unmatched_file": _attested_unmatched_payload(session),
            "evidence_basis_note": (
                "Absolute/% norms use CIP case lines only. Attested unmatched file amounts "
                "are listed separately and are not ttl_support."
            ),
            **provenance,
        }

    # Latest quarter by index
    latest = max(all_quarters, key=lambda q: quarter_index(q) or 0)
    window_list = trailing_quarter_labels(latest, n)
    window = set(window_list)

    cust_ids = {cid for (cid, q) in cq if q in window}
    cust_meta: dict[int, tuple[str | None, str | None]] = {}
    if cust_ids:
        rows = session.execute(
            select(DimCustomer.id, DimCustomer.code, DimCustomer.name).where(
                DimCustomer.id.in_(cust_ids)
            )
        ).all()
        cust_meta = {int(r[0]): (r[1], r[2]) for r in rows}

    by_customer_out: list[dict[str, Any]] = []
    for cid in sorted(cust_ids):
        q_rows = []
        abs_usd = 0.0
        abs_zar = 0.0
        pct_sum = 0.0
        pct_n = 0.0
        quarters_present = 0
        for q in window_list:
            b = cq.get((cid, q))
            if not b or b["support_usd"] == 0 and b["estimate_qty"] == 0:
                q_rows.append(
                    {
                        "quarter": q,
                        "support_usd": 0.0,
                        "support_zar": 0.0,
                        "support_pct_of_srp": None,
                        "present": False,
                    }
                )
                continue
            quarters_present += 1
            abs_usd += b["support_usd"]
            abs_zar += b["support_zar"]
            pct = (b["support_pct_sum"] / b["support_pct_n"]) if b["support_pct_n"] else None
            if pct is not None:
                pct_sum += pct
                pct_n += 1
            q_rows.append(
                {
                    "quarter": q,
                    "support_usd": round(b["support_usd"], 4),
                    "support_zar": round(b["support_zar"], 4),
                    "support_pct_of_srp": pct,
                    "present": True,
                }
            )
        denom = max(quarters_present, 1)
        code, name = cust_meta.get(cid, (None, None))
        by_customer_out.append(
            {
                "customer_id": cid,
                "customer_code": code,
                "customer_name": name,
                "quarters_present": quarters_present,
                "absolute_support_usd_avg": round(abs_usd / denom, 4),
                "absolute_support_zar_avg": round(abs_zar / denom, 4),
                "absolute_support_usd_total": round(abs_usd, 4),
                "absolute_support_zar_total": round(abs_zar, 4),
                "support_pct_of_srp_avg": (pct_sum / pct_n) if pct_n else None,
                "quarters": q_rows,
            }
        )

    by_customer_out.sort(key=lambda r: -r["absolute_support_usd_total"])
    return {
        "trailing_quarters": n,
        "window_quarters": window_list,
        "anchor_quarter": latest,
        "by_customer": by_customer_out,
        "currency_compute": "USD",
        "currency_display_secondary": tenant_currency_code(),
        "pct_definition": (
            "mean(support_unit / srp) over non-voided lines with srp > 0, a line with no support due as 0 "
            "(§4.3 case-value % = unit support vs SRP)"
        ),
        "absolute_definition": (
            f"sum of line ttl_support_(usd|zar) in window, avg over quarters_present "
            f"(trailing {n} from {latest})"
        ),
        **provenance,
        "evidence_basis_mix": evidence_basis_counts(load_evidence_basis_by_case(session, cases)),
        "attested_unmatched_file": _attested_unmatched_payload(session),
        "evidence_basis_note": (
            "Absolute/% norms use CIP case lines only. Attested unmatched file amounts "
            "are listed separately and are not ttl_support."
        ),
    }


def build_comparable_cases(
    session: Session,
    *,
    case_id: int,
    limit: int = 25,
) -> dict[str, Any]:
    """A2-05 — comparable cases for the same customer. Empty is explicit, not silent."""
    cases = _load_cases(session)
    basis_by = load_evidence_basis_by_case(session, cases)
    seed = next((c for c in cases if int(c.id) == int(case_id)), None)
    if seed is None:
        # May be superseded — try load directly
        seed = session.get(CporCase, int(case_id))
        if seed is None:
            return {"case_id": case_id, "error": "case_not_found", "items": []}

    product_ids: set[int] = set()
    for case in cases:
        for line in case.lines or []:
            if line.product_id is not None:
                product_ids.add(int(line.product_id))
    if seed.lines:
        for line in seed.lines:
            if line.product_id is not None:
                product_ids.add(int(line.product_id))
    bu_by_product = _product_bu_map(session, product_ids)

    customer_ids = {int(case.id): case_customer_ids(case, case.lines or []) for case in [*cases, seed]}

    def case_features(case: CporCase) -> dict[str, Any]:
        bus: set[str] = set()
        est = 0.0
        quarters: list[str] = []
        for line in case.lines or []:
            if is_voided_line(line):
                continue
            try:
                e = float(line.estimate_qty or 0)
            except (TypeError, ValueError):
                e = 0.0
            if e <= 0:
                continue
            est += e
            if line.product_id is not None:
                bus.add(bu_by_product.get(int(line.product_id), "(unassigned)"))
            q = normalize_quarter_label(getattr(line, "pod_quarter", None), fallback=case.window_start)
            if q:
                quarters.append(q)
        # modal quarter
        q_seed = None
        if quarters:
            q_seed = max(set(quarters), key=quarters.count)
        elif case.window_start:
            q_seed = normalize_quarter_label(None, fallback=case.window_start)
        return {
            "customer_ids": set(customer_ids[int(case.id)]),
            "promotion_type": (case.promotion_type or "").strip(),
            "bus": bus,
            "estimate_qty": est,
            "quarter": q_seed,
            "q_idx": quarter_index(q_seed) if q_seed else None,
        }

    seed_f = case_features(seed)
    cust_meta: dict[int, tuple[str | None, str | None]] = {}

    def names_of(case: CporCase) -> tuple[str | None, str | None]:
        found = [cust_meta.get(c, (None, None)) for c in customer_ids[int(case.id)]]
        return (", ".join(c for c, _ in found if c) or None, ", ".join(n for _, n in found if n) or None)

    cust_ids = {c for ids in customer_ids.values() for c in ids}
    if cust_ids:
        rows = session.execute(
            select(DimCustomer.id, DimCustomer.code, DimCustomer.name).where(
                DimCustomer.id.in_(cust_ids)
            )
        ).all()
        cust_meta.update({int(r[0]): (r[1], r[2]) for r in rows})

    ranked: list[dict[str, Any]] = []
    for case in cases:
        if int(case.id) == int(seed.id):
            continue
        f = case_features(case)
        # Scores — higher is better; axes ordered per semantics
        same_customer = 1 if f["customer_ids"] & seed_f["customer_ids"] else 0
        bu_overlap = len(f["bus"] & seed_f["bus"])
        bu_union = len(f["bus"] | seed_f["bus"]) or 1
        bu_score = bu_overlap / bu_union
        same_promo = 1 if f["promotion_type"] == seed_f["promotion_type"] else 0
        if f["q_idx"] is not None and seed_f["q_idx"] is not None:
            q_prox = 1.0 / (1.0 + abs(f["q_idx"] - seed_f["q_idx"]))
        else:
            q_prox = 0.0
        # volume similarity: 1 - relative abs diff, floored at 0
        a, b = f["estimate_qty"], seed_f["estimate_qty"]
        if a <= 0 and b <= 0:
            vol = 1.0
        elif max(a, b) <= 0:
            vol = 0.0
        else:
            vol = max(0.0, 1.0 - abs(a - b) / max(a, b))

        # Lexicographic-ish composite preserving axis priority
        composite = (
            same_customer * 1_000_000
            + bu_score * 100_000
            + same_promo * 10_000
            + q_prox * 1_000
            + vol * 100
        )
        code, name = names_of(case)
        ranked.append(
            {
                "case_id": int(case.id),
                "case_code": case.case_code,
                "customer_id": int(case.customer_id) if case.customer_id else None,
                "customer_code": code,
                "customer_name": name,
                "promotion_type": case.promotion_type,
                "status": case.status,
                "window_start": case.window_start.isoformat() if case.window_start else None,
                "window_end": case.window_end.isoformat() if case.window_end else None,
                "quarter": f["quarter"],
                "estimate_qty": round(f["estimate_qty"], 4),
                "bus": sorted(f["bus"]),
                "rank_axes": {
                    "same_customer": bool(same_customer),
                    "bu_overlap_ratio": round(bu_score, 4),
                    "same_promotion_type": bool(same_promo),
                    "quarter_proximity": round(q_prox, 4),
                    "volume_similarity": round(vol, 4),
                },
                "score": round(composite, 4),
                "evidence_basis": basis_by.get(int(case.id), "none"),
                "source": "cpor_case",
            }
        )

    ranked.sort(key=lambda r: (-r["score"], r["case_code"] or ""))
    lim = max(1, min(int(limit), 200))
    seed_code, seed_name = names_of(seed)
    seed_tokens = {(t or "").strip() for c in seed_f["customer_ids"] for t in cust_meta.get(c, (None, None))}
    seed_promo = (seed.promotion_type or "").strip()
    file_ranked: list[dict[str, Any]] = []
    for row in unmatched_file_evidence_rows(session, limit=80):
        if row.get("evidence_basis") != SOURCE_ATTESTED:
            continue
        token = (row.get("customer_token") or "").strip()
        same_customer = 1 if token and token in seed_tokens else 0
        promo_raw = (row.get("promotion_type_raw") or "").strip()
        same_promo = 1 if promo_raw and promo_raw == seed_promo else 0
        composite = same_customer * 1_000 + same_promo * 100 - 1_000_000_000
        code = row["external_case_code"]
        file_ranked.append(
            {
                "case_id": None,
                "external_case_code": code,
                "case_code": code,
                "customer_id": None,
                "customer_code": row.get("customer_token"),
                "customer_name": None,
                "promotion_type": row.get("promotion_type_raw"),
                "status": row.get("payment_status"),
                "window_start": row.get("window_start"),
                "window_end": row.get("window_end"),
                "quarter": None,
                "estimate_qty": 0.0,
                "bus": [],
                "evidence_basis": SOURCE_ATTESTED,
                "source": "cpor_payment_evidence",
                "rank_axes": {
                    "same_customer": bool(same_customer),
                    "bu_overlap_ratio": 0.0,
                    "same_promotion_type": bool(same_promo),
                    "quarter_proximity": 0.0,
                    "volume_similarity": 0.0,
                },
                "score": round(composite, 4),
            }
        )
    file_ranked.sort(key=lambda r: (-r["score"], r["case_code"] or ""))
    other_customers_excluded = sum(
        1 for row in ranked + file_ranked if not row["rank_axes"]["same_customer"]
    )
    ranked = [row for row in ranked if row["rank_axes"]["same_customer"]]
    file_ranked = [row for row in file_ranked if row["rank_axes"]["same_customer"]]
    combined = ranked + file_ranked
    empty_reason = None
    if not combined:
        empty_reason = (
            "No other cases for this customer. Other customers are not used as comparables."
        )
    return {
        "case_id": int(seed.id),
        "case_code": seed.case_code,
        "seed": {
            "customer_id": int(seed.customer_id) if seed.customer_id else None,
            "customer_code": seed_code,
            "customer_name": seed_name,
            "promotion_type": seed.promotion_type,
            "quarter": seed_f["quarter"],
            "estimate_qty": round(seed_f["estimate_qty"], 4),
            "bus": sorted(seed_f["bus"]),
        },
        "rank_order": ["customer", "bu", "promotion_type", "quarter_proximity", "volume"],
        "file_evidence_rank_note": (
            "Source-attested unmatched pending-report Case IDs rank below all CIP cases. "
            "Customer/promo match is exact token equality only."
        ),
        "same_customer_only": True,
        "other_customers_excluded": other_customers_excluded,
        "empty_reason": empty_reason,
        "total_candidates": len(combined),
        "cip_candidates": len(ranked),
        "attested_file_candidates": len(file_ranked),
        "items": combined[:lim],
    }
