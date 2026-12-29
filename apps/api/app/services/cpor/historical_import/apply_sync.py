"""Async apply: staging rows into cpor_case and cpor_case_line.

- origin='historical_import'; a case created in CIP is never overwritten.
- Result totals are the file's (no waterfall rewrite); no cpor_claim_evidence_line writes.
- A case that cannot be written correctly is held with a plain reason; the rest continue.
- The same file applied twice changes nothing the second time, and writes no event.
- Every change saves the old values in the case event, enough to put them back.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from app.db.case_line_scope import INCLUDE_VOIDED
from app.db.session_sync import SessionLocal
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.services.commercial_tenant_profile import (
    configured_vat_rate_pct,
    require_tenant_currency_code,
)
from app.services.cpor.historical_import import case_rules as rules
from app.services.cpor.historical_import.case_rules import Note
from app.services.cpor.historical_import.case_reasons import REASONS
from app.services.cpor.historical_import.case_state import (
    IMPORT_EVENT,
    CaseCheck,
    account_for_file,
    check_cases,
    fingerprint,
    ignored_cases,
)
from app.services.cpor.lifecycle import workflow_status_for
from app.services.cpor.promotion_type_vocab import require_channel
from app.services.imports.import_job_background_metadata import persist_clear_background_task_metadata
from app.utils.json_safe import to_jsonable

ProgressFn = Callable[[str, str, int, int], None]
STAGE_LOADED = "loaded"
STAGE_FAILED = "failed"
TEMPLATE_SLUG = "cpor_historical_cases"

ALREADY_RUNNING_MESSAGE = (
    "This job is already being applied. Wait for it to finish. The second request did not start anything."
)
# Advisory lock namespace for "one apply per job"; released with the transaction.
_APPLY_LOCK = 1_307_001

CREATED, UPDATED, RECORD_ONLY, UNCHANGED = "created", "updated", "source_record_only", "unchanged"
_SOURCE_RECORD = "source_snapshot_json"

_CASE_FIELDS = (
    "case_name",
    "customer_id",
    "promotion_type",
    "window_start",
    "window_end",
    "status",
    "workflow_status",
    "roe_snapshot",
    "channel",
    "notes",
)
_LINE_FIELDS = (
    "customer_id",
    "split_no",
    "product_id",
    "distributor_id",
    "pod_quarter",
    "window_start",
    "window_end",
    "srp",
    "vat_rate",
    "dealer_margin_pct",
    "margin_source",
    "cost_basis",
    "cost_source",
    "estimate_qty",
    "soh_snapshot",
    "dealer_price",
    "support_unit",
    "ttl_support",
    "support_usd",
    "result_qty",
    "ttl_result",
    "ttl_support_usd",
    "ttl_result_usd",
    "remark",
    _SOURCE_RECORD,
)


def run_cpor_historical_apply_sync(
    job_id: int,
    *,
    on_progress: ProgressFn | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    def _emit(phase: str, label: str, current: int, total: int) -> None:
        if on_progress is not None:
            try:
                on_progress(phase, label, current, total)
            except Exception:
                pass

    with SessionLocal() as db:
        job = db.get(ImportJob, job_id)
        if job is None or (job.template_slug or "") != TEMPLATE_SLUG:
            return {"id": job_id, "outcome": "not_found"}
        # The endpoint refuses a second click; this also covers a task delivered twice.
        if not db.scalar(select(func.pg_try_advisory_xact_lock(_APPLY_LOCK, int(job_id)))):
            return {"id": job_id, "outcome": "already_running", "message": ALREADY_RUNNING_MESSAGE}

        staged = list(
            db.scalars(
                select(ImportCporHistoricalStagingLine).where(
                    ImportCporHistoricalStagingLine.import_job_id == job_id
                )
            )
        )
        checks = check_cases(db, job, staged)
        total = len(checks)
        outcomes: Counter[str] = Counter()
        held: dict[str, list[str]] = {}
        held_notes: dict[str, list[str]] = {}
        review: dict[str, list[str]] = {}
        file_totals = {name: Decimal(0) for name in rules.SUM_FIELDS}
        line_ids: list[int] = []
        lines_not_in_file: dict[str, list[int]] = {}
        voided_in_file: dict[str, list[int]] = {}
        hist_meta = (job.staged_metadata or {}).get("cpor_historical") or {}
        if actor is None:
            actor = hist_meta.get("apply_actor")

        _emit("applying_cases", "Applying historical CPOR cases", 0, total)
        for idx, (code, check) in enumerate(checks.items()):
            if check.blockers:
                held[code] = check.blockers
                if check.notes:
                    held_notes[code] = check.notes
            else:
                try:
                    with db.begin_nested():
                        done = _apply_one_case(
                            db, check, job_id=job_id, file_hash=hist_meta.get("file_sha256"), actor=actor
                        )
                except Exception as exc:
                    held[code] = [f"apply_error:{type(exc).__name__}:{exc}"]
                else:
                    outcomes[done["outcome"]] += 1
                    line_ids += done["line_ids"]
                    if done["lines_not_in_file"]:
                        lines_not_in_file[code] = done["lines_not_in_file"]
                    if done["voided_lines"]:
                        voided_in_file[code] = done["voided_lines"]
                    if done["review"]:
                        review[code] = done["review"]
                    for name in rules.SUM_FIELDS:
                        file_totals[name] += rules.total(done["rows"], name) or Decimal(0)
            _emit("applying_cases", "Applying historical CPOR cases", idx + 1, total)

        applied, blocked = sum(outcomes.values()), len(held)
        cases_left_out, cases_partly = ignored_cases(staged)
        result = {
            "applied_cases": applied,
            "blocked_cases": blocked,
            "outcomes": {k: outcomes[k] for k in (CREATED, UPDATED, RECORD_ONLY, UNCHANGED)},
            "held_by_reason": dict(Counter(r.split(":")[0] for reasons in held.values() for r in reasons)),
            "blocked_detail": held,
            "held_notes": held_notes,
            "review": review,
            "lines_not_in_file": lines_not_in_file,
            "voided_lines_in_file": voided_in_file,
            # Names a person ignored: cases left out whole, and rows missing from cases that load.
            "ignored": {"cases_left_out": cases_left_out, "cases_partly": cases_partly},
            # What each loaded case was made from: a later change of its rows makes it "ready" again.
            "loaded_cases": {code: fingerprint(checks[code]) for code in checks if code not in held},
            # Every row of the file, by where it went.
            "file_account": account_for_file(staged, set(checks) - set(held)),
            "totals": {
                "file": {k: float(v) for k, v in file_totals.items()},
                "loaded": _stored_totals(db, line_ids),
            },
        }
        meta = dict(job.staged_metadata or {})
        meta["cpor_historical"] = {
            **(meta.get("cpor_historical") or {}),
            "apply": {**result, "completed_at": datetime.now(timezone.utc).isoformat()},
        }
        job.staged_metadata = to_jsonable(meta)
        job.stage = STAGE_LOADED if applied > 0 else job.stage
        job.status = "completed" if blocked == 0 else "completed_with_errors"
        # The note describes this apply, so a later apply replaces an earlier "0 applied" note.
        job.error_summary = f"{blocked} case(s) blocked; {applied} applied"[0:2000] if blocked > 0 else None
        job.completed_at = datetime.now(timezone.utc)
        persist_clear_background_task_metadata(db, job)
        db.commit()
        _emit("loaded", "Historical CPOR apply complete", total, total)
        return {"id": job_id, "outcome": "applied", **result}


def _stored_totals(db: Session, line_ids: list[int]) -> dict[str, float]:
    """What the lines hold now, read back from the database."""
    out = {name: Decimal(0) for name in rules.SUM_FIELDS}
    for i in range(0, len(line_ids), 1000):
        row = db.execute(
            select(*(func.coalesce(func.sum(getattr(CporCaseLine, n)), 0) for n in rules.SUM_FIELDS)).where(
                CporCaseLine.id.in_(line_ids[i : i + 1000])
            )
        ).one()
        for name, value in zip(rules.SUM_FIELDS, row, strict=True):
            out[name] += value
    return {k: float(v) for k, v in out.items()}


def _differs(old: Any, new: Any) -> bool:
    if old is None or new is None:
        return old is not new
    if isinstance(old, (Decimal, float)) or isinstance(new, (Decimal, float)):
        return Decimal(str(old)) != Decimal(str(new))
    return old != new


def _values(obj: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {f: getattr(obj, f) for f in fields}


def _write(obj: Any, values: dict[str, Any]) -> list[str]:
    changed = [k for k, v in values.items() if _differs(getattr(obj, k), v)]
    for k in changed:
        setattr(obj, k, values[k])
    return changed


def _import_note(job_id: int, current: str | None) -> str | None:
    """The import owns only its own note; other text on the case is a person's."""
    own = f"Imported via historical job {job_id}"
    return own if not current or current.startswith("Imported via historical job ") else current


def _apply_one_case(
    db: Session, check: CaseCheck, *, job_id: int, file_hash: str | None, actor: str | None
) -> dict[str, Any]:
    head, existing, history = check.rows[0], check.history.case, check.history
    shell = history.payment_shell
    customer_id = rules.first_customer(
        check.rows, existing.customer_id if existing is not None and not shell else None
    )
    if existing is not None and not shell and (existing.origin or "native") != "historical_import":
        raise RuntimeError("native_collision")

    # A new historical case takes the model's default tenant (the apply sets no tenant id).
    tenant = (existing.tenant_id if existing is not None else None) or "default"
    channel = require_channel(tenant, (head.channel or "").strip() or None)
    plans = rules.build_line_plans(check.rows, tenant_vat_rate=configured_vat_rate_pct(tenant))

    decision = rules.decide_status(check.all_rows)
    file_status = decision.status
    if file_status is None:
        raise ValueError("status_unknown")
    kept_status = existing is not None and history.person_status is not None
    status = existing.status if existing is not None and kept_status else file_status

    rates = rules.file_rates(check.rows)
    stored_rate = existing.roe_snapshot if existing is not None else None
    booked = existing is not None and existing.fx_booked_source is not None
    rate = rates[0] if len(rates) == 1 and not booked else stored_rate

    promotion = (head.promotion_type or head.promotion_type_raw or "").strip() or "historical"
    values = {
        "case_name": head.case_name,
        "customer_id": customer_id,
        "promotion_type": promotion[:128],
        "window_start": min(r.window_start for r in check.rows),
        "window_end": max(r.window_end for r in check.rows),
        "status": status,
        "workflow_status": workflow_status_for(status),
        "roe_snapshot": rate,
        "channel": channel[:32],
    }

    before_case: dict[str, Any] | None = None
    case_changes: list[str] = []
    stored: list[CporCaseLine] = []
    old_window: tuple[date, date] | None = None
    if existing is None:
        case = CporCase(
            case_code=check.code,
            currency_code=require_tenant_currency_code(tenant),
            origin="historical_import",
            notes=_import_note(job_id, None),
            created_by=actor or "historical_import",
            **values,
        )
        db.add(case)
        db.flush()
    else:
        case = existing
        old_window = (case.window_start, case.window_end)
        before_case = _values(case, _CASE_FIELDS)
        stored = list(
            db.scalars(
                select(CporCaseLine)
                .where(CporCaseLine.case_id == case.id)
                .options(undefer(CporCaseLine.source_snapshot_json))
                .order_by(CporCaseLine.id)
                .execution_options(**INCLUDE_VOIDED)
            )
        )
        if shell and existing is not None:
            # Made for its payments only, in their currency. From here on it is this file's case.
            values |= {
                "origin": "historical_import",
                "currency_code": require_tenant_currency_code(tenant),
                "notes": _import_note(job_id, None),
            }
        case_changes = _write(case, values)

    live = [line for line in stored if line.voided_at is None]
    matched, unmatched = rules.match_stored_lines(plans, live, case_window=old_window)
    # A row whose line a person voided stays out. The voided line keeps the figures it had.
    kept_out = rules.match_voided_lines(
        {i: p for i, p in enumerate(plans) if i not in matched},
        [line for line in stored if line.voided_at is not None],
    )
    if kept_out:
        renumber = [i for i in range(len(plans)) if i not in kept_out]
        plans, matched = (
            [plans[i] for i in renumber],
            {n: matched[i] for n, i in enumerate(renumber) if i in matched},
        )
    rules.number_lines(plans, matched, unmatched)
    before_lines, line_changes = _update_lines(db, plans, matched)
    new_lines = [CporCaseLine(case_id=case.id, **p.values) for i, p in enumerate(plans) if i not in matched]
    db.add_all(new_lines)
    db.flush()

    surplus = [int(line.id) for line in unmatched]
    review = list(check.review)
    if surplus:
        review.append(
            Note(
                "lines_not_in_file",
                f"{len(surplus)} stored line(s) are not in this file and still count in the case "
                f"(line id {', '.join(map(str, surplus))}). They are not deleted.",
            )
        )
    if kept_out:
        ids = sorted(int(line.id) for line in kept_out.values())
        review.append(
            Note(
                "voided_line_in_file",
                f"{len(ids)} line(s) of this file were voided in CIP and stay out "
                f"(line id {', '.join(map(str, ids))}). Restore them on the case to count them.",
            )
        )

    figures = bool(case_changes or new_lines) or any(set(c) - {_SOURCE_RECORD} for c in line_changes.values())
    last = history.last_import
    if existing is None:
        outcome = CREATED
    elif figures:
        outcome = UPDATED
    elif (
        line_changes
        or review != (last.get("review") or [])
        or (kept_status and (last.get("status") or {}).get("file") != file_status)
    ):
        outcome = RECORD_ONLY
    else:
        outcome = UNCHANGED

    if outcome != UNCHANGED:
        if existing is not None and (figures or line_changes):
            note = _import_note(job_id, case.notes)
            if note != case.notes:
                case.notes = note
        db.add(
            CporCaseEvent(
                case_id=case.id,
                event_type=IMPORT_EVENT,
                actor=actor or "historical_import",
                payload_json=to_jsonable(
                    {
                        "import_job_id": job_id,
                        "file_sha256": file_hash,
                        "line_count": len(plans),
                        "channel": channel,
                        "outcome": outcome,
                        "status": {
                            "file": file_status,
                            "used": status,
                            "kept": kept_status,
                            "ended_without_result": decision.ended_without_result,
                            "person_event_id": history.person_status.id if history.person_status else None,
                        },
                        "rate": {"file": rates, "used": rate},
                        "review": review,
                        # The notes nobody has to decide on: the case page shows them as information.
                        "information": [n for n in review if REASONS[n.reason].decide is None],
                        "changed": {"case": case_changes, "lines": line_changes},
                        # Old values, enough to put the case back. A created case had none.
                        "before": {"case": before_case, "lines": before_lines},
                        "created_line_ids": [int(line.id) for line in new_lines],
                        "lines_not_in_file": surplus,
                    }
                ),
            )
        )
        db.flush()
    return {
        "outcome": outcome,
        "line_ids": [int(line.id) for line in (*matched.values(), *new_lines)],
        "lines_not_in_file": surplus,
        "voided_lines": sorted(int(line.id) for line in kept_out.values()),
        "review": review,
        "rows": [r for p in plans for r in p.rows],
    }


def _update_lines(
    db: Session, plans: list[rules.LinePlan], matched: dict[int, CporCaseLine]
) -> tuple[list[dict[str, Any]], dict[int, list[str]]]:
    """Write the matched lines. Returns their old values and the changed columns by line id."""
    before = {i: {"id": int(line.id), **_values(line, _LINE_FIELDS)} for i, line in matched.items()}
    # Two lines may swap start dates or products. Park every line that moves first, so the unique key
    # is never broken on the way. Only matched lines are parked, and each gets its own date just below.
    key = ("product_id", "distributor_id", "pod_quarter", "window_start", "split_no")
    moving = [line for i, line in matched.items() if any(getattr(line, k) != plans[i].values[k] for k in key)]
    if len(moving) > 1:
        for n, line in enumerate(moving):
            line.window_start = date(1900, 1, 1) + timedelta(days=n)
        db.flush()
    changes: dict[int, list[str]] = {}
    old_values = []
    for i, line in matched.items():
        _write(line, plans[i].values)
        changed = [f for f in _LINE_FIELDS if _differs(before[i][f], getattr(line, f))]
        if changed:
            changes[int(line.id)] = changed
            old_values.append(before[i])
    db.flush()
    return old_values, changes
