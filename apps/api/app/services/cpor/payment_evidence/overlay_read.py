"""Read model over applied cpor_payment_evidence — not a writer.

Exact Case ID match only. Latest Comment is read from raw_source_row so already-loaded
jobs surface dispute text even when description was mapped from Subject.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase
from app.models.cpor_payment import CporPaymentEvidence
from app.services.cpor.case_customers import payments_shown
from app.services.cpor.evidence_basis import load_unmatched_payments, summarize_unmatched_file
from app.services.cpor.payment_evidence.profile_defaults import normalize_header

PENDING_PAYMENT_STATUSES = frozenset({"to_be_applied", "to_be_clarified", "processed"})


def raw_lookup(raw: dict[str, Any] | None, *aliases: str) -> str | None:
    """First non-empty raw_source_row value whose header matches an alias (newline-tolerant)."""
    if not isinstance(raw, dict):
        return None
    index = {normalize_header(str(k)): k for k in raw}
    for alias in aliases:
        src_key = index.get(normalize_header(alias))
        if src_key is None:
            continue
        value = raw.get(src_key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def latest_comment_from_raw(raw: dict[str, Any] | None) -> str | None:
    return raw_lookup(raw, "Latest Comment", "latest comment")


def deduction_no_from_raw(raw: dict[str, Any] | None) -> str | None:
    return raw_lookup(raw, "Deduction No")


def cn_status_from_raw(raw: dict[str, Any] | None) -> str | None:
    return raw_lookup(raw, "CN Status")


def cn_closed_date_from_raw(raw: dict[str, Any] | None) -> str | None:
    return raw_lookup(raw, "CN Closed Date")


def build_payment_evidence_overlay(session: Session) -> dict[str, Any]:
    """Live Payments-lens figures from applied evidence. Does not write.

    Counted by the database; only the open rows and the codes without a case are read."""
    paid, shown = CporPaymentEvidence, payments_shown()
    cip_set = {str(c) for c in session.scalars(select(CporCase.case_code)) if c}
    by_code = session.execute(
        select(paid.external_case_code, paid.payment_status, paid.case_id, func.count())
        .where(shown)
        .group_by(paid.external_case_code, paid.payment_status, paid.case_id)
    ).all()
    file_codes = {str(code) for code, *_ in by_code if code}
    # A payment can be linked by a part of a combined code: then the case has a payment too.
    linked_ids = sorted({int(case_id) for _, _, case_id, _ in by_code if case_id is not None})
    linked_cases = {
        str(c) for c in session.scalars(select(CporCase.case_code).where(CporCase.id.in_(linked_ids)))
    } if linked_ids else set()
    linked_codes = {str(code) for code, _, case_id, _ in by_code if code and case_id is not None}
    matched = sorted(cip_set & (file_codes | linked_cases))
    unmatched_cip = sorted(cip_set - set(matched))
    unmatched_file = sorted(file_codes - cip_set - linked_codes)

    status_counts: dict[str, int] = {}
    linked_rows = row_count = 0
    for _, status, case_id, n in by_code:
        status_counts[status or "(blank)"] = status_counts.get(status or "(blank)", 0) + int(n)
        row_count += int(n)
        linked_rows += int(n) if case_id is not None else 0
    pending: list[dict[str, Any]] = []
    pending_with_comment = 0
    open_status = func.lower(func.trim(func.coalesce(paid.payment_status, "")))
    for r in session.execute(
        select(
            paid.id, paid.external_case_code, paid.case_id, paid.payment_status, paid.credit_note_id, paid.amount,
            paid.currency_code, paid.description, paid.raw_source_row,
        ).where(shown, open_status.in_(("", *PENDING_PAYMENT_STATUSES))).order_by(paid.id)
    ):
        comment = latest_comment_from_raw(r.raw_source_row) or None
        if comment:
            pending_with_comment += 1
        pending.append(
            {
                "id": r.id,
                "external_case_code": r.external_case_code,
                "case_id": r.case_id,
                "payment_status": r.payment_status,
                "latest_comment": comment,
                "deduction_no": deduction_no_from_raw(r.raw_source_row),
                "cn_no": (r.credit_note_id or None),
                "cn_status": cn_status_from_raw(r.raw_source_row),
                "cn_closed_date": cn_closed_date_from_raw(r.raw_source_row),
                "amount": float(r.amount) if r.amount is not None else None,
                "currency_code": r.currency_code,
                "description": r.description,
            }
        )

    pending.sort(key=lambda x: (x["payment_status"] or "", x["external_case_code"] or ""))
    unmatched_summary = summarize_unmatched_file(load_unmatched_payments(session), cip_set, limit=200)
    cip_n = len(cip_set)
    return {
        "row_count": row_count,
        "distinct_file_case_codes": len(file_codes),
        "cip_case_count": cip_n,
        "matched_cip_case_count": len(matched),
        "unmatched_cip_case_count": len(unmatched_cip),
        "unmatched_file_case_count": unmatched_summary["unmatched_file_case_count"],
        "unmatched_file_attested_count": unmatched_summary["unmatched_file_attested_count"],
        "unmatched_file_attested_amount_by_currency": unmatched_summary[
            "unmatched_file_attested_amount_by_currency"
        ],
        "unmatched_file_amount_note": unmatched_summary["unmatched_file_amount_note"],
        "unmatched_file_rows": unmatched_summary["unmatched_file_rows"],
        "match_rate": round(len(matched) / cip_n, 4) if cip_n else None,
        "linked_row_count": linked_rows,
        "unlinked_row_count": row_count - linked_rows,
        "status_counts": status_counts,
        "pending_row_count": len(pending),
        "pending_with_comment_count": pending_with_comment,
        "pending_rows": pending,
        "unmatched_cip_sample": unmatched_cip[:20],
        "unmatched_file_sample": unmatched_file[:20],
        "match_rule": "same case code, or linked by a person; no fuzzy; unmatched stays reviewable",
        "not_claim_evidence": True,
        "not_budget_ledger": True,
        "paid_note": (
            "Paid on the ZAR open book only sums linked evidence in the case currency. "
            "Rows in this report in another currency do not move the ZAR paid or "
            "outstanding figures."
        ),
        "unmatched_cip_note": (
            "CIP case_codes with no exact Case ID in this pending report — created in CIP and "
            "never submitted, or cancelled upstream. Observation only; not acted on."
        ),
    }


def exact_case_code(raw: str | None) -> str | None:
    """Trim only. Empty after trim is not a Case ID. Never case-fold or substring-match."""
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def evidence_rows_matching_exact_code(rows: list[Any], code: str | None) -> list[Any]:
    exact = exact_case_code(code)
    if exact is None:
        return []
    return [row for row in rows if getattr(row, "external_case_code", None) == exact]


def serialize_payment_evidence_focus_row(row: Any) -> dict[str, Any]:
    amount = getattr(row, "amount", None)
    return {
        "id": getattr(row, "id", None),
        "external_case_code": getattr(row, "external_case_code", None),
        "case_id": getattr(row, "case_id", None),
        "payment_status": getattr(row, "payment_status", None),
        "amount": float(amount) if amount is not None else None,
        "currency_code": getattr(row, "currency_code", None),
        "customer_token": getattr(row, "customer_token", None),
        "latest_comment": latest_comment_from_raw(getattr(row, "raw_source_row", None)),
        "minted": False,
    }


def lookup_payment_evidence_by_exact_code(session: Session, code: str | None) -> dict[str, Any]:
    """ORM equality on external_case_code. Does not insert cpor_case."""
    exact = exact_case_code(code)
    if exact is None:
        return {"code": None, "rows": [], "match_count": 0, "minted": False}
    rows = list(
        session.scalars(
            select(CporPaymentEvidence).where(CporPaymentEvidence.external_case_code == exact, payments_shown())
        ).all()
    )
    return {
        "code": exact,
        "rows": [serialize_payment_evidence_focus_row(r) for r in rows],
        "match_count": len(rows),
        "minted": False,
    }
