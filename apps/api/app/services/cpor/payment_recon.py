"""BACKLOG-092 — paid vs owed recon (distributor payment evidence vs case support).

Owed (interim) = Σ non-voided line ``ttl_support`` in case currency. Support below zero counts as zero
(``pivot.counted_support``): it never lowers what is owed.
Paid = Σ linked ``cpor_payment_evidence.amount`` whose mapped ``payment_status``
is paid / processed / closed.
Never invent owed from ``result_qty × support_unit``.
Never silent-convert FX — FLAG ``currency_mismatch`` and keep other-currency paid aside.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from types import SimpleNamespace
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, load_only

from app.models.cpor import CporCase, CporCaseLine
from app.models.cpor_payment import CporPaymentEvidence
from app.models.dimensions import DimCustomer
from app.services.cpor.case_customers import (
    cases_with_hidden_lines,
    line_customer_id,
    payment_visible,
    shown_customer,
)
from app.services.commercial_tenant_profile import claims_back_negative_support
from app.services.cpor.pivot import (
    SUPPORT_RULE_FIELDS,
    claims_back_by_tenant,
    counted_support,
    is_voided_line,
    no_support_due,
)

PAID_STATUSES = frozenset({"paid", "processed", "closed"})
INELIGIBLE_CASE_STATUSES = frozenset({"cancelled", "rejected", "superseded"})


def _f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ttl_figure(case_ccy: str) -> str:
    """Stored ttl_support (case currency) or ttl_support_usd — never qty × support_unit."""
    return "ttl_support_usd" if case_ccy == "USD" else "ttl_support"


def _case_ineligible_for_owed(case: Any) -> bool:
    """Cancelled/rejected status, or soft-superseded via FK (status stays approved)."""
    status = str(getattr(case, "status", None) or "").lower()
    if status in INELIGIBLE_CASE_STATUSES:
        return True
    return getattr(case, "superseded_by_case_id", None) is not None


def _file_owed_from_evidence(ev: Any) -> float | None:
    blob = getattr(ev, "evidence_json", None) or {}
    if not isinstance(blob, dict):
        return None
    if blob.get("owed_amount_file") is not None:
        return _f(blob.get("owed_amount_file"))
    flags = blob.get("flags") or {}
    if isinstance(flags, dict) and flags.get("owed_amount_file") is not None:
        return _f(flags.get("owed_amount_file"))
    return None


def compute_case_payment_recon(
    *,
    case: Any,
    lines: list[Any],
    evidence: list[Any],
    customer: Any | None = None,
    customer_names: dict[int, str] | None = None,
    partly_shown: bool = False,
    claims_back: bool | None = None,
) -> dict[str, Any]:
    """Pure recon math. ``case`` / ``lines`` / ``evidence`` are duck-typed.

    ``partly_shown``: this person does not see every line or payment, so nothing is said about the
    whole case. ``claims_back``: the tenant setting, read here when not given."""
    if claims_back is None:
        claims_back = claims_back_negative_support(getattr(case, "tenant_id", None))
    flags: list[str] = []
    case_ccy = str(getattr(case, "currency_code", None) or "").upper()
    if not case_ccy:
        flags.append("currency_not_configured")

    figure = _ttl_figure(case_ccy)
    owed: float | None = None
    if _case_ineligible_for_owed(case):
        flags.append("owed_unknown")
        flags.append("case_ineligible")
    else:
        ttl_vals: list[float] = []
        missing = 0
        for line in lines:
            if is_voided_line(line):
                continue
            ttl = _f(counted_support(line, figure, claims_back=claims_back))
            if ttl is None:
                missing += 1
                continue
            ttl_vals.append(ttl)
        if not ttl_vals:
            flags.append("owed_unknown")
        else:
            owed = round(sum(ttl_vals), 4)
            if missing:
                flags.append("partial_ttl_support")

    paid_same = 0.0
    paid_other = 0.0
    other_ccys: set[str] = set()
    last_paid: date | None = None
    latest_any_status: str | None = None
    latest_any_sort: tuple[str, int] = ("", -1)
    cn_ids: list[str] = []
    paid_row_count = 0
    pending_row_count = 0
    file_owed_vals: list[float] = []

    for ev in evidence:
        ev_id = int(getattr(ev, "id", 0) or 0)
        st = str(getattr(ev, "payment_status", None) or "").lower() or None
        amt = _f(getattr(ev, "amount", None))
        # Evidence without a currency is never counted as case currency.
        ccy = str(getattr(ev, "currency_code", None) or "").upper()
        pd = getattr(ev, "payment_date", None)
        pd_key = pd.isoformat() if hasattr(pd, "isoformat") else str(pd or "")
        sort_key = (pd_key, ev_id)
        if sort_key > latest_any_sort:
            latest_any_sort = sort_key
            latest_any_status = st

        file_owed = _file_owed_from_evidence(ev)
        if file_owed is not None:
            file_owed_vals.append(file_owed)

        if st in PAID_STATUSES and amt is not None:
            paid_row_count += 1
            cn = getattr(ev, "credit_note_id", None)
            if cn:
                cn_ids.append(str(cn))
            if pd is not None:
                if last_paid is None or pd > last_paid:
                    last_paid = pd
            if ccy and ccy == case_ccy:
                paid_same += amt
            else:
                paid_other += amt
                other_ccys.add(ccy)
                flags.append("currency_mismatch")
        else:
            pending_row_count += 1

    flags = list(dict.fromkeys(flags))

    owed_amount_file: float | None = None
    if file_owed_vals:
        uniq = {round(v, 4) for v in file_owed_vals}
        if len(uniq) == 1:
            owed_amount_file = uniq.pop()
        else:
            flags.append("owed_file_inconsistent")

    paid_amount = round(paid_same, 4)
    outstanding = round(owed - paid_same, 4) if owed is not None else None

    if "owed_unknown" in flags:
        recon_status = "owed_unknown"
    elif "currency_mismatch" in flags:
        recon_status = "fx_undeclared"
    elif outstanding is None:
        recon_status = "no_owed"
    elif outstanding > 0.005:
        recon_status = "outstanding"
    elif outstanding < -0.005:
        recon_status = "overpaid"
    else:
        recon_status = "cleared"

    explanations = [
        {
            "field": "owed_amount",
            "source": "cpor_case_line.ttl_support",
            "rule": (
                f"Sum of non-voided line ttl_support in case currency {case_ccy}. "
                + ("" if claims_back else "Support below zero counts as 0. ")
                + "Never result_qty × support_unit. Cancelled/rejected/superseded → owed_unknown."
            ),
        },
        {
            "field": "paid_amount",
            "source": "cpor_payment_evidence.amount",
            "rule": (
                "Sum of linked evidence amounts whose payment_status is paid, processed, or closed, "
                f"in case currency {case_ccy} only."
            ),
        },
        {
            "field": "outstanding_amount",
            "source": "owed_amount − paid_amount",
            "rule": "Same-currency only. Other-currency paid is flagged, never converted.",
        },
    ]
    if owed_amount_file is not None:
        explanations.append(
            {
                "field": "owed_amount_file",
                "source": "cpor_payment_evidence.evidence_json.owed_amount_file",
                "rule": "Tenant-file owed/outstanding column. Shown vs CIP owed; never replaces it.",
            }
        )

    none_due = [ln for ln in lines if not is_voided_line(ln) and no_support_due(ln, claims_back=claims_back)]
    last_iso = last_paid.isoformat() if hasattr(last_paid, "isoformat") else (str(last_paid) if last_paid else None)
    unique_cns = list(dict.fromkeys(cn_ids))

    return {
        "case_id": getattr(case, "id", None),
        "case_code": getattr(case, "case_code", None),
        "customer_id": getattr(case, "customer_id", None),
        "customer_code": getattr(customer, "code", None) if customer is not None else None,
        "customer_name": getattr(customer, "name", None) if customer is not None else None,
        "case_status": getattr(case, "status", None),
        "currency_code": case_ccy,
        "owed_amount": owed,
        "paid_amount": paid_amount,
        "paid_other_currency_amount": round(paid_other, 4) if paid_other else None,
        "paid_other_currencies": sorted(other_ccys),
        "outstanding_amount": outstanding,
        # Lines with support below zero: what was calculated, in the case currency. Not part of owed.
        "no_support_due_lines": len(none_due),
        "no_support_due_calculated": (
            round(sum(_f(getattr(ln, figure, None)) or 0.0 for ln in none_due), 4) if none_due else None
        ),
        "owed_amount_file": owed_amount_file,
        "last_payment_date": last_iso,
        "credit_note_ids": unique_cns,
        "payment_evidence_count": len(evidence),
        "paid_row_count": paid_row_count,
        "pending_row_count": pending_row_count,
        "latest_payment_status": latest_any_status,
        "flags": flags,
        "recon_status": recon_status,
        "explanations": explanations,
        # The rows add up to the owed and paid amounts above.
        "customers": _per_customer(
            case, lines, evidence, case_ccy, owed is not None, customer_names or {}, claims_back=claims_back
        ),
        "information": [] if partly_shown else _information(case, evidence, owed, paid_same),
    }


def _per_customer(
    case: Any,
    lines: list[Any],
    evidence: list[Any],
    case_ccy: str,
    owed_known: bool,
    names: dict[int, str],
    *,
    claims_back: bool,
) -> list[dict[str, Any]]:
    """Owed by the customer of the line, paid by the customer of the payment. A payment never takes
    the case's customer: without one of its own it has its own row."""
    owed: dict[int | None, float | None] = {}  # None: none of the customer's lines has a known amount
    on_case: set[int | None] = set()
    for line in lines:
        if is_voided_line(line):
            continue
        cid = line_customer_id(line, case)
        on_case.add(cid)
        amount = _f(counted_support(line, _ttl_figure(case_ccy), claims_back=claims_back))
        owed[cid] = owed.get(cid) if amount is None else (owed.get(cid) or 0.0) + amount
    if not on_case:
        on_case.add(getattr(case, "customer_id", None))
    paid: dict[int | None, dict[str, float]] = {}
    count: dict[int | None, int] = {}
    for ev in evidence:
        cid = getattr(ev, "customer_id", None)
        count[cid] = count.get(cid, 0) + 1
        amount = _f(getattr(ev, "amount", None))
        if str(getattr(ev, "payment_status", None) or "").lower() in PAID_STATUSES and amount is not None:
            by_currency = paid.setdefault(cid, {})
            ccy = str(getattr(ev, "currency_code", None) or "").upper()
            by_currency[ccy] = by_currency.get(ccy, 0.0) + amount
    out = []
    for cid in [*owed, *(c for c in count if c not in owed)]:
        by_currency = paid.get(cid, {})
        same = round(by_currency.get(case_ccy, 0.0), 4) if case_ccy else 0.0
        due = owed.get(cid, 0.0)
        mine = round(due, 4) if owed_known and due is not None else None
        out.append(
            {
                "customer_id": cid,
                "customer_name": names.get(cid) if cid is not None else None,
                "owed_amount": mine,
                "paid_amount": same,
                "outstanding_amount": round(mine - same, 4) if mine is not None else None,
                "paid_other_currency": {
                    c: round(v, 4) for c, v in sorted(by_currency.items()) if not case_ccy or c != case_ccy
                },
                "payment_count": count.get(cid, 0),
                # For information: this payment names a customer that the case does not have.
                "on_case": cid is None or cid in on_case,
            }
        )
    return out


def _information(case: Any, evidence: list[Any], owed: float | None, paid: float) -> list[dict[str, str]]:
    """What a person may want to look at. A payment never changes the status of a case."""
    status = str(getattr(case, "status", None) or "").lower()
    if status == "settled" and not evidence:
        return [{"code": "settled_without_payment", "message": "This case is settled, and no payment is linked to it."}]
    if status not in ("settled", "ended") and not _case_ineligible_for_owed(case) and owed and paid >= owed - 0.005:
        return [
            {
                "code": "open_but_fully_paid",
                "message": "This case is still open, and its payments cover all that is owed. The status stays as it is.",
            }
        ]
    return []


def shown_as_customer(customers: list[dict[str, Any]]) -> SimpleNamespace:
    """The case's customers in the shape ``compute_case_payment_recon`` reads: every name."""
    shown = shown_customer(customers)
    return SimpleNamespace(id=shown["customer_id"], code=shown["customer_code"], name=shown["customer_name"])


def load_payment_recon_by_case_id(
    session: Session,
    cases: list[CporCase],
    *,
    customers: dict[int, DimCustomer] | None = None,
) -> dict[int, dict[str, Any]]:
    """Batch recon for a page of cases. Dedupes evidence by id; links via case_id then code."""
    if not cases:
        return {}
    ids = [c.id for c in cases]
    codes = [c.case_code for c in cases]
    id_set = set(ids)
    code_to_id = {c.case_code: c.id for c in cases}

    # List recon reads the support figures and void markers only. Window columns stay on the model;
    # this query does not need them, so a database that has not added them yet still loads.
    lines = list(
        session.scalars(
            select(CporCaseLine)
            .options(
                load_only(
                    CporCaseLine.id,
                    CporCaseLine.case_id,
                    CporCaseLine.customer_id,
                    *(getattr(CporCaseLine, name) for name in SUPPORT_RULE_FIELDS),
                    CporCaseLine.remark,
                    CporCaseLine.voided_at,
                )
            )
            .where(CporCaseLine.case_id.in_(ids))
        ).all()
    )
    lines_by: dict[int, list[CporCaseLine]] = defaultdict(list)
    for ln in lines:
        lines_by[ln.case_id].append(ln)

    evs = list(
        session.scalars(
            select(CporPaymentEvidence)
            .options(
                load_only(
                    CporPaymentEvidence.id,
                    CporPaymentEvidence.case_id,
                    CporPaymentEvidence.external_case_code,
                    CporPaymentEvidence.customer_id,
                    CporPaymentEvidence.credit_note_id,
                    CporPaymentEvidence.payment_status,
                    CporPaymentEvidence.payment_date,
                    CporPaymentEvidence.amount,
                    CporPaymentEvidence.currency_code,
                    CporPaymentEvidence.evidence_json,
                )
            )
            .where(
                or_(
                    CporPaymentEvidence.case_id.in_(ids),
                    CporPaymentEvidence.external_case_code.in_(codes),
                )
            )
        ).all()
    )
    ev_by: dict[int, list[CporPaymentEvidence]] = defaultdict(list)
    seen: dict[int, set[int]] = defaultdict(set)
    for ev in evs:
        cid: int | None
        if ev.case_id is not None:
            cid = ev.case_id if ev.case_id in id_set else None
        else:
            cid = code_to_id.get(ev.external_case_code)
        if cid is None:
            continue
        if ev.id in seen[cid]:
            continue
        seen[cid].add(ev.id)
        ev_by[cid].append(ev)

    cust_map = customers or {}
    # My accounts: only payments that name one of this person's customers, on every case.
    shared = cases_with_hidden_lines(session, ids)
    partly: set[int] = set(shared)
    for cid, found in list(ev_by.items()):
        ev_by[cid] = [ev for ev in found if payment_visible(ev, shared_case=cid in shared)]
        if len(ev_by[cid]) != len(found):
            partly.add(cid)
    named = {int(ln.customer_id) for ln in lines if ln.customer_id is not None} | {
        int(ev.customer_id) for found in ev_by.values() for ev in found if ev.customer_id is not None
    }
    names = {
        int(i): str(n)
        for i, n in session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(named)))
    } if named else {}
    out: dict[int, dict[str, Any]] = {}
    claims_back_of = claims_back_by_tenant()
    for case in cases:
        cust = cust_map.get(case.customer_id)
        out[case.id] = compute_case_payment_recon(
            case=case,
            lines=lines_by.get(case.id) or [],
            evidence=ev_by.get(case.id) or [],
            customer=cust,
            customer_names=names,
            partly_shown=case.id in partly,
            claims_back=claims_back_of(getattr(case, "tenant_id", None)),
        )
    return out
