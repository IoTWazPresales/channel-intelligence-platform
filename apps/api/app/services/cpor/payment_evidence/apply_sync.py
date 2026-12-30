"""Apply payment staging → cpor_payment_evidence (+ a new case for the codes a person ticked).

- The case status of the file is evidence only. A payment never changes the status of a case.
- The same payment applied twice changes nothing the second time.
- A payment without a case, or without a matched customer, loads too and says so.
- One paid row per paid payment in the budget ledger (``budget_ledger.sync_paid_evidence``).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseEvent
from app.models.cpor_payment import CporPaymentEvidence, ImportCporPaymentStagingLine
from app.models.ingestion import ImportJob
from app.services.budget_ledger import sync_paid_evidence
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.historical_import.ignored_names import IGNORED_KEY, NEW_CASE_KEY, PAYMENT_CHECK
from app.services.cpor.historical_import.product_versions import UNMATCHED_KEY
from app.services.cpor.lifecycle import workflow_status_for
from app.services.cpor.payment_evidence.account import account_for_payments
from app.services.cpor.payment_evidence.case_link import find_fits, parties_of_cases
from app.services.cpor.payment_evidence.resolve import link_open_cases
from app.services.cpor.payment_evidence.same_payment import left_out_by_check, recognise_before_apply
from app.services.cpor.promotion_type_vocab import require_channel
from app.utils.json_safe import to_jsonable

ProgressFn = Callable[[str, str, int, int], None]

_Line = ImportCporPaymentStagingLine
CREATED, UPDATED, UNCHANGED = "created", "updated", "unchanged"
#: How a payment got its case, when that was not the import (:mod:`...link_existing`).
LINK_KEY = "case_link"
_CHUNK = 500
_PAYMENTS_LOCK = "cpor_payments_apply"
#: Not part of what a payment says: where it was read last, and when.
_RECORD_ONLY = ("import_job_id", "applied_at")


def _default_promo(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return "Sell out PP"
    # ASUS often prefixes "PR02 - Stock PP (Indirect)"
    if " - " in s:
        s = s.split(" - ", 1)[-1].strip()
    return s[:128] or "Sell out PP"


def _new_case(
    db: Session, lines: list[_Line], *, customer_id: int, tenant_id: str, currency_code: str, actor: str | None
) -> CporCase:
    head = lines[0]
    starts = [d for ln in lines if (d := ln.window_start or ln.payment_date)]
    ends = [d for ln in lines if (d := ln.window_end or ln.window_start or ln.payment_date)]
    ws = min(starts, default=date.today())
    case = CporCase(
        case_code=head.external_case_code,
        case_name=(head.description or head.external_case_code)[:256],
        tenant_id=tenant_id,
        customer_id=customer_id,
        promotion_type=_default_promo(head.promotion_type_raw),
        window_start=ws,
        window_end=max(ends, default=ws),
        status="draft",
        currency_code=currency_code,
        channel=require_channel(tenant_id, ((head.flags_json or {}).get(NEW_CASE_KEY) or {}).get("channel")),
        origin="payment_evidence",
        notes=(
            "Shell case created from payment/CN evidence import. "
            f"File case_status_raw={head.case_status_raw!r} stored on evidence only."
        ),
        created_by=actor or "payment_evidence",
        workflow_status=workflow_status_for("draft"),
    )
    db.add(case)
    db.flush()
    db.add(
        CporCaseEvent(
            case_id=case.id,
            event_type="shell_from_payment_evidence",
            actor=actor or "payment_evidence",
            payload_json={
                "external_case_code": head.external_case_code,
                "credit_note_id": head.credit_note_id,
                "case_status_raw": head.case_status_raw,
            },
        )
    )
    return case


def _make_new_cases(
    db: Session, lines: list[_Line], *, tenant_id: str, currency_of: Callable[[_Line], str], actor: str | None
) -> tuple[int, dict[str, str]]:
    """One case per ticked code that no case fits. ``not made``: code -> why. The others go through."""
    by_code: dict[str, list[_Line]] = defaultdict(list)
    for ln in lines:
        if ln.create_shell_case and ln.linked_case_id is None:
            by_code[ln.external_case_code].append(ln)
    fits = find_fits(db, tenant_id, by_code)
    made, not_made = 0, {}
    for code, group in sorted(by_code.items()):
        found = fits.get(code.strip(), [])
        if len(found) > 1:
            not_made[code] = f"{len(found)} cases fit this code now. Choose one of them."
            continue
        if found:
            # It was loaded after the code was ticked: the payment belongs to the real case.
            for ln in group:
                ln.linked_case_id, ln.create_shell_case = found[0].case_id, False
            continue
        customer = next((ln.resolved_customer_id for ln in group if ln.resolved_customer_id is not None), None)
        if customer is None:
            not_made[code] = "No customer is matched for its payments."
            continue
        try:
            with db.begin_nested():
                case = _new_case(
                    db, group, customer_id=customer, tenant_id=tenant_id, currency_code=currency_of(group[0]),
                    actor=actor,
                )
        except Exception as exc:  # noqa: BLE001 - one case that cannot be made does not stop the payments
            not_made[code] = str(exc).split("\n")[0][:300]
            continue
        made += 1
        for ln in group:
            ln.linked_case_id = case.id
    db.flush()
    return made, not_made


def _evidence_values(ln: _Line, *, tenant_id: str, job_id: int, currency: str) -> dict[str, Any]:
    own = (IGNORED_KEY, UNMATCHED_KEY, NEW_CASE_KEY, PAYMENT_CHECK)
    flags = {k: v for k, v in (ln.flags_json or {}).items() if k not in own}
    return {
        "tenant_id": tenant_id,
        "source_key": ln.source_key,
        "import_job_id": job_id,
        "external_case_code": ln.external_case_code,
        "credit_note_id": ln.credit_note_id,
        "case_status_raw": ln.case_status_raw,
        "payment_status_raw": ln.payment_status_raw,
        "payment_status": ln.payment_status,
        "payment_date": ln.payment_date,
        "amount": ln.amount,
        "currency_code": currency,
        "customer_token": ln.customer_token,
        "distributor_token": ln.distributor_token,
        "description": ln.description,
        "customer_id": ln.resolved_customer_id,
        "distributor_id": ln.resolved_distributor_id,
        "case_id": ln.linked_case_id,
        "evidence_json": {
            "window_start": ln.window_start.isoformat() if ln.window_start else None,
            "window_end": ln.window_end.isoformat() if ln.window_end else None,
            "promotion_type_raw": ln.promotion_type_raw,
            "flags": flags,
            "owed_amount_file": flags.get("owed_amount_file"),
            "latest_comment": flags.get("latest_comment"),
            "application_no": flags.get("application_no"),
            "deduction_no": flags.get("deduction_no"),
            "cn_status_raw": flags.get("cn_status_raw"),
            "cn_closed_date": flags.get("cn_closed_date"),
        },
        "raw_source_row": ln.raw_source_row or {},
        "applied_at": datetime.now(timezone.utc),
    }


def _keep_what_cip_knows(values: dict[str, Any], stored: Any) -> None:
    """A payment matched in CIP before does not lose that because this file could not match it."""
    for entity in ("customer", "distributor"):
        same_name = getattr(stored, f"{entity}_token") == values[f"{entity}_token"]
        if values[f"{entity}_id"] is None and same_name:
            values[f"{entity}_id"] = getattr(stored, f"{entity}_id")
    if values["case_id"] is None and stored.external_case_code == values["external_case_code"]:
        values["case_id"] = stored.case_id
    if link := (stored.evidence_json or {}).get(LINK_KEY):
        values["evidence_json"][LINK_KEY] = link


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return a is not None and b is not None and Decimal(str(a)) == Decimal(str(b))
    return bool(a == b)


def _write_payments(
    db: Session, payloads: list[dict[str, Any]], progress: Callable[[int], None]
) -> tuple[Counter[str], set[str]]:
    """Insert new payments and write the ones that changed. Also gives the keys that have a case."""
    outcomes: Counter[str] = Counter()
    linked: set[str] = set()
    columns = [c for c in payloads[0] if c not in ("source_key", "tenant_id")] if payloads else []
    for i in range(0, len(payloads), _CHUNK):
        batch = payloads[i : i + _CHUNK]
        stored = {
            e.source_key: e
            for e in db.scalars(
                select(CporPaymentEvidence)
                .where(CporPaymentEvidence.source_key.in_([p["source_key"] for p in batch]))
                .execution_options(populate_existing=True)
            )
        }
        write, same = [], []
        for values in batch:
            before = stored.get(values["source_key"])
            if before is not None:
                _keep_what_cip_knows(values, before)
            if values["case_id"] is not None:
                linked.add(values["source_key"])
            if before is None:
                outcomes[CREATED] += 1
                write.append(values)
            elif all(_same(getattr(before, c), values[c]) for c in columns if c not in _RECORD_ONLY):
                outcomes[UNCHANGED] += 1
                same.append(before.id)
            else:
                outcomes[UPDATED] += 1
                write.append(values)
        if write:
            stmt = insert(CporPaymentEvidence).values(write)
            db.execute(
                stmt.on_conflict_do_update(
                    index_elements=["source_key"], set_={c: getattr(stmt.excluded, c) for c in columns}
                )
            )
        if same:
            db.execute(
                update(CporPaymentEvidence)
                .where(
                    CporPaymentEvidence.id.in_(same),
                    CporPaymentEvidence.import_job_id.is_distinct_from(batch[0]["import_job_id"]),
                )
                .values(import_job_id=batch[0]["import_job_id"], updated_at=CporPaymentEvidence.updated_at)
                .execution_options(synchronize_session=False)
            )
        for e in stored.values():
            db.expunge(e)
        progress(i + len(batch))
    return outcomes, linked


def run_cpor_payment_apply_sync(
    db: Session,
    *,
    import_job_id: int,
    tenant_id: str = "default",
    actor: str | None = None,
    on_progress: ProgressFn | None = None,
) -> dict[str, Any]:
    job = db.get(ImportJob, import_job_id)
    if job is None:
        raise ValueError("Import job not found")

    def progress(done: int, total: int) -> None:
        if on_progress is not None:
            on_progress("applying_payments", "Applying payments", done, total)

    # Two files at once could both add the same new payment.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"{_PAYMENTS_LOCK}:{tenant_id}"))))
    link_open_cases(db, job)
    staged = list(
        db.scalars(
            select(_Line)
            .where(_Line.import_job_id == import_job_id)
            .order_by(_Line.id)
            .execution_options(populate_existing=True)
        )
    )
    recognise_before_apply(db, job, staged)
    lines = [ln for ln in staged if not ln.skip_apply]
    tenant_ccy = tenant_currency_code(tenant_id)

    def currency_of(ln: _Line) -> str:
        ccy = (ln.currency_code or "").strip().upper() or tenant_ccy
        if not ccy:
            raise ValueError("currency_not_configured")
        return ccy[:8]

    for ln in lines:
        currency_of(ln)
    progress(0, len(lines))
    made, not_made = _make_new_cases(db, lines, tenant_id=tenant_id, currency_of=currency_of, actor=actor)

    payloads = [
        _evidence_values(ln, tenant_id=tenant_id, job_id=import_job_id, currency=currency_of(ln)) for ln in lines
    ]
    for values in payloads:
        values["evidence_json"] = to_jsonable(values["evidence_json"])
    outcomes, linked = _write_payments(db, payloads, lambda n: progress(n, len(lines)))
    db.flush()

    keys = [p["source_key"] for p in payloads]
    ids: list[int] = []
    for i in range(0, len(keys), 5000):
        ids += db.scalars(select(CporPaymentEvidence.id).where(CporPaymentEvidence.source_key.in_(keys[i : i + 5000])))
    ledger_rows = sync_paid_evidence(db, ids, actor=actor)

    groups = {
        int(ln.id): (left_out_by_check(ln) or "ignored") if ln.skip_apply
        else "new_case" if ln.create_shell_case and ln.linked_case_id is not None
        else "with_case" if ln.source_key in linked
        else "without_case"
        for ln in staged
    }
    parties = parties_of_cases(db, {p["case_id"] for p in payloads if p["case_id"] is not None})
    not_on_case = [
        p for p in payloads
        if p["case_id"] is not None and p["customer_id"] is not None
        and p["customer_id"] not in parties.get(p["case_id"], ({p["customer_id"]}, set()))[0]
    ]
    left_out = ((job.staged_metadata or {}).get("cpor_payment_evidence") or {}).get("left_out")
    return {
        "import_job_id": import_job_id,
        "upserted": len(payloads),
        "outcomes": {k: outcomes[k] for k in (CREATED, UPDATED, UNCHANGED)},
        "shell_cases_created": made,
        "new_cases_not_made": not_made,
        "ledger_payments_written": ledger_rows,
        # For information: these payments count on the case under their own customer.
        "customer_not_on_case": len(not_on_case),
        "without_customer": sum(1 for p in payloads if p["customer_id"] is None),
        "same_credit_note": sum(1 for p in payloads if p["credit_note_id"] and "#" in p["source_key"][-5:]),
        "file_account": account_for_payments(staged, groups, left_out, tenant_ccy or "?"),
    }
