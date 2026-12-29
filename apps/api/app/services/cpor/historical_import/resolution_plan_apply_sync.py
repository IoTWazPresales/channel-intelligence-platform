"""CPOR historical resolution-plan apply (Unit C, D-013).

Locked: per-token → its own top suggestion target — never a bulk single target across many
different tokens (that would be the DSI/shipment "bulk map to one dim" pattern, which does not
apply here since each CPOR token can suggest a *different* dim). Each ready candidate is
mapped individually via :func:`app.services.cpor.historical_import.resolve.map_staging_token`.
No dim auto-create; not-ready candidates are skipped, never forced.

A name that several products share is mapped per row: its High rows are written per version, with the
evidence, as one batch that can be undone (:mod:`...product_versions`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session_sync import SessionLocal
from app.models.ingestion import ImportJob
from app.services.cpor.historical_import import product_versions
from app.services.cpor.historical_import.history_store import HistoryStore
from app.services.cpor.historical_import.ignored_names import PAYMENTS, store_of
from app.services.cpor.historical_import.job_view import current_revision
from app.services.cpor.historical_import.matched_names import APPLY_READY
from app.services.cpor.historical_import.resolution_plan import (
    build_cpor_historical_resolution_plan_sync,
)
from app.services.cpor.historical_import.resolve import map_staging_token, map_staging_tokens
from app.services.steward_audit import record_steward_audit_sync

logger = logging.getLogger(__name__)


def _apply_version_rows(
    session: Session, job_id: int, row: dict[str, Any], decisions: dict[int, Any], batch_id: str, user: Any
) -> int:
    """High rows of one version. The history is read again, and every row must still say the same."""
    target = int(row["suggested_target_id"])
    if any(
        i not in decisions or decisions[i].level != product_versions.HIGH or decisions[i].product_id != target
        for i in row["line_ids"]
    ):
        raise product_versions.VersionChoiceError("Some of these rows changed. Refresh the plan.")
    with session.begin_nested():
        return product_versions.write_choice(
            session,
            session.get(ImportJob, job_id),
            token=str(row["token"]),
            product_id=target,
            line_ids=row["line_ids"],
            decisions=decisions,
            by=product_versions.BY_HISTORY,
            batch_id=batch_id,
            user=user,
        )


def _record_names(session: Session, job_id: int, user: Any, matched: dict[str, dict[str, int]]) -> None:
    """Keep which whole names were matched, by whom and to what, so they can be set back to open."""
    job = session.get(ImportJob, job_id)
    for entity, targets in matched.items():
        record_steward_audit_sync(
            {**(user or {}), "tenant_id": job.tenant_id},
            db=session,
            action=APPLY_READY,
            importer=store_of(job).importer,
            entity_type=entity,
            import_job_id=job_id,
            target_dim=entity,
            payload={"token_count": len(targets), "reviewed_targets": targets},
        )


def _empty_combined(job_id: int) -> dict[str, Any]:
    return {
        "import_job_id": job_id,
        "applied": 0,
        "failed": 0,
        "skipped_not_ready": 0,
        "results": [],
    }


def run_cpor_historical_resolution_plan_apply_orchestrator(
    session: Session,
    job_id: int,
    payload: dict[str, Any],
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    candidate_ids = list(dict.fromkeys(int(x) for x in payload.get("candidate_ids") or []))
    expected = payload.get("expected_targets")
    expected_rows = payload.get("expected_rows") or {}
    total = len(candidate_ids)
    combined = _empty_combined(job_id)
    revision = payload.get("revision")
    if revision and current_revision(session, job_id) != revision:
        return {**combined, "list_changed": True}

    # Made for this apply, so sales, stock and shipments are read now and only once.
    history = HistoryStore()
    plan = build_cpor_historical_resolution_plan_sync(
        session, job_id, candidate_ids=candidate_ids, history=history
    )
    rows_by_cid = {int(r["candidate_id"]): r for r in plan.get("rows") or []}
    shared = {str(r["token"]) for r in rows_by_cid.values() if r.get("parent_candidate_id")}
    batch_id = product_versions.new_batch_id()
    decisions: dict[int, Any] = {}
    if shared:
        _, decisions, _ = product_versions.decisions_for_names(
            session, session.get(ImportJob, job_id), shared, history
        )
    if revision:
        # Reading took a while. Hold the job so that no save comes between this check and the writes.
        session.execute(select(ImportJob.id).where(ImportJob.id == job_id).with_for_update())
        if current_revision(session, job_id) != revision:
            session.rollback()
            return {**combined, "list_changed": True}

    matched: dict[str, dict[str, int]] = {}
    for idx, cid in enumerate(candidate_ids):
        row = rows_by_cid.get(cid)
        if row is None:
            combined["failed"] += 1
            combined["results"].append(
                {"candidate_id": cid, "status": "failed", "detail": "candidate_not_found"}
            )
        elif not row.get("ready") or row.get("suggested_target_id") is None:
            combined["skipped_not_ready"] += 1
            combined["results"].append(
                {
                    "candidate_id": cid,
                    "status": "skipped_not_ready",
                    "detail": str(row.get("plan_class") or "not_ready"),
                }
            )
        elif expected is not None and expected.get(str(cid)) != row["suggested_target_id"]:
            combined["failed"] += 1
            combined["results"].append(
                {"candidate_id": cid, "status": "failed", "detail": "target_changed_refresh_plan"}
            )
        elif str(cid) in expected_rows and expected_rows[str(cid)] != row.get("row_count"):
            combined["failed"] += 1
            combined["results"].append(
                {"candidate_id": cid, "status": "failed", "detail": "rows_changed_refresh_plan"}
            )
        else:
            try:
                if row.get("parent_candidate_id"):
                    updated = _apply_version_rows(
                        session, job_id, row, decisions, batch_id, payload.get("user")
                    )
                    combined["batch"] = batch_id
                else:
                    updated = map_staging_token(
                        session,
                        job_id=job_id,
                        entity=str(row["entity"]),
                        token=str(row["token"]),
                        dim_id=int(row["suggested_target_id"]),
                    )
                    if updated:
                        matched.setdefault(str(row["entity"]), {})[str(row["token"])] = int(row["suggested_target_id"])
                if updated:
                    combined["applied"] += 1
                    combined["results"].append(
                        {"candidate_id": cid, "status": "applied", "updated_rows": updated}
                    )
                else:
                    combined["failed"] += 1
                    combined["results"].append(
                        {"candidate_id": cid, "status": "failed", "detail": "no_open_rows"}
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "cpor_historical_resolution_plan_apply failed candidate_id=%s job_id=%s", cid, job_id
                )
                combined["failed"] += 1
                combined["results"].append(
                    {"candidate_id": cid, "status": "failed", "detail": str(exc)[:400]}
                )
        if on_progress is not None:
            on_progress(idx + 1, total or 1)

    if matched:
        _record_names(session, job_id, payload.get("user"), matched)
    session.commit()
    combined["processed"] = total
    combined["partial_success"] = bool(combined["applied"] and combined["failed"])
    return combined


def _apply_payment_plan(
    session: Session, job: ImportJob, payload: dict[str, Any], on_progress: Callable[[int, int], None] | None
) -> dict[str, Any]:
    """The same for a payment file: customers, distributors and case codes, one write per type."""
    from app.services.cpor.payment_evidence import names_view

    job_id = int(job.id)
    combined = _empty_combined(job_id)
    revision = payload.get("revision")
    ids = list(dict.fromkeys(int(x) for x in payload.get("candidate_ids") or []))
    view = names_view.build_view(session, job)
    # Hold the job so that no save comes between this check and the writes.
    session.refresh(job, with_for_update=True)
    now = names_view.current_revision(session, job_id)
    if now != view.revision or (revision and now != revision):
        session.rollback()
        return {**combined, "list_changed": True}
    plan = {int(r["candidate_id"]): r for r in view.plan["rows"]}
    expected, rows_shown = payload.get("expected_targets"), payload.get("expected_rows") or {}
    matched: dict[str, dict[str, int]] = {}
    for cid in ids:
        row = plan.get(cid)
        answer: dict[str, Any] = {"candidate_id": cid, "status": "failed"}
        if row is None:
            answer["detail"] = "candidate_not_found"
        elif not row["ready"] or row.get("suggested_target_id") is None:
            answer |= {"status": "skipped_not_ready", "detail": str(row.get("plan_class") or "not_ready")}
        elif expected is not None and expected.get(str(cid)) != row["suggested_target_id"]:
            answer["detail"] = "target_changed_refresh_plan"
        elif rows_shown.get(str(cid), row["row_count"]) != row["row_count"]:
            answer["detail"] = "rows_changed_refresh_plan"
        else:
            matched.setdefault(str(row["entity"]), {})[str(row["token"])] = int(row["suggested_target_id"])
            answer |= {"status": "applied", "updated_rows": row["row_count"]}
        combined["results"].append(answer)
    for n, (entity, targets) in enumerate(matched.items(), 1):
        if not map_staging_tokens(
            session, job_id=job_id, entity=entity, tokens=list(targets), dim_id=targets, store=PAYMENTS,
            expected_counts={str(r["token"]): r["row_count"] for r in plan.values()
                             if r["entity"] == entity and r["token"] in targets},
        ):
            session.rollback()
            return {**_empty_combined(job_id), "list_changed": True}
        if on_progress is not None:
            on_progress(n, len(matched))
    if matched:
        _record_names(session, job_id, payload.get("user"), matched)
    session.commit()
    for answer in combined["results"]:
        combined[answer["status"]] += 1
    return {
        **combined, "processed": len(ids), "partial_success": bool(combined["applied"] and combined["failed"]),
    }


def run_cpor_historical_resolution_plan_apply_sync(
    job_id: int,
    payload: dict[str, Any],
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    with SessionLocal() as session:
        job = session.get(ImportJob, job_id)
        if job is not None and store_of(job).payments:
            return _apply_payment_plan(session, job, payload, on_progress)
        return run_cpor_historical_resolution_plan_apply_orchestrator(
            session, job_id, payload, on_progress=on_progress
        )
