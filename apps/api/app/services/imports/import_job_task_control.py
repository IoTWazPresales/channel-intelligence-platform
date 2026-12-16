"""Cancel and retry import jobs with Celery background work."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from celery.result import AsyncResult
from sqlalchemy.orm import Session

from app.models.ingestion import ImportJob
from app.services.imports.import_background_slots import iter_slot_task_ids
from app.services.imports.import_job_background_metadata import (
    CANCELLED_BY_USER,
    clear_background_task_metadata_on_job,
)
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


class ShipmentApplyRetryBlocked(Exception):
    """Apply retry must not run. ``code`` is ``unsafe_facts`` or ``needs_validation``."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def shipment_apply_retry_recovery(
    *,
    import_mode: str | None,
    status: str | None,
    fact_count: int,
    evidence_count: int,
) -> str:
    """How a failed inbound-shipment job may be retried.

    ``reapply`` is the canonical apply writer. ``not_apply`` stays on process_job.
    ``unsafe_facts`` and ``needs_validation`` do not change the job.
    """
    if (import_mode or "").strip().lower() != "apply":
        return "not_apply"
    if (status or "").strip().lower() != "failed":
        return "not_failed"
    if int(fact_count) > 0:
        return "unsafe_facts"
    if int(evidence_count) <= 0:
        return "needs_validation"
    return "reapply"


def _collect_celery_task_ids(meta: dict[str, Any]) -> list[str]:
    """Every in-flight Celery task across all registered slots (main, dsi_bulk, pm_*, dsi_*,
    lineup) so cancel revokes them all — not just the main + dsi_bulk pair."""
    return list(iter_slot_task_ids(meta))


def _revoke_celery_tasks(task_ids: list[str]) -> None:
    for task_id in task_ids:
        try:
            celery_app.control.revoke(task_id, terminate=True, signal="SIGTERM")
            AsyncResult(task_id, app=celery_app).revoke(terminate=True, signal="SIGTERM")
        except Exception as exc:
            logger.debug("revoke failed task_id=%s: %s", task_id, exc)


def cancel_import_job_sync(session: Session, job_id: int) -> dict[str, Any]:
    """Revoke in-flight Celery work, clear metadata, mark job failed (including stale queued refs)."""
    job = session.get(ImportJob, job_id)
    if job is None:
        raise ValueError("job_not_found")

    previous_status = str(job.status or "")
    meta = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
    task_ids = _collect_celery_task_ids(meta)
    if task_ids:
        _revoke_celery_tasks(task_ids)

    clear_background_task_metadata_on_job(job)
    job.status = "failed"
    job.error_summary = CANCELLED_BY_USER
    job.stage = "failed"
    job.completed_at = datetime.now(timezone.utc)
    session.add(job)
    session.commit()
    session.refresh(job)

    return {
        "cancelled": True,
        "job_id": int(job.id),
        "previous_status": previous_status,
    }


def prepare_import_job_retry_sync(session: Session, job_id: int) -> ImportJob:
    """Reset a failed job for re-dispatch; caller enqueues Celery and stores task id."""
    job = session.get(ImportJob, job_id)
    if job is None:
        raise ValueError("job_not_found")
    if str(job.status or "").strip() != "failed":
        raise ValueError("job_not_failed")

    clear_background_task_metadata_on_job(job)
    job.status = "pending"
    job.error_summary = None
    slug = (job.template_slug or "").strip()
    if slug == "distributor_inventory":
        job.stage = "dsi_mapping_ready"
    elif slug == "inbound_shipments":
        job.stage = "shipment_mapping_ready"
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def prepare_failed_shipment_apply_retry_sync(session: Session, job_id: int) -> ImportJob:
    """Re-claim a failed shipment apply without re-parsing the workbook.

    Facts from this attempt commit only with stage ``loaded``. A failed or
    cancelled apply that left no facts can run ``imports.shipment_apply`` again.
    Evidence and stewardship are left in place. A job that already has facts is
    not restarted.
    """
    from sqlalchemy import func, select

    from app.models.facts import FactInboundShipment
    from app.models.shipment_evidence import ShipmentEvidenceLine
    from app.services.imports.import_pipeline_dispatch_claim import (
        claim_import_pipeline_dispatch_sync,
    )

    job = session.execute(
        select(ImportJob).where(ImportJob.id == int(job_id)).with_for_update()
    ).scalar_one_or_none()
    if job is None or (job.template_slug or "") != "inbound_shipments":
        session.rollback()
        raise ValueError("job_not_found")

    fact_count = int(
        session.scalar(
            select(func.count())
            .select_from(FactInboundShipment)
            .where(FactInboundShipment.import_job_id == int(job_id))
        )
        or 0
    )
    evidence_count = int(
        session.scalar(
            select(func.count())
            .select_from(ShipmentEvidenceLine)
            .where(ShipmentEvidenceLine.import_job_id == int(job_id))
        )
        or 0
    )
    decision = shipment_apply_retry_recovery(
        import_mode=job.import_mode,
        status=job.status,
        fact_count=fact_count,
        evidence_count=evidence_count,
    )
    if decision == "not_apply":
        session.rollback()
        raise ValueError("not_apply_failure")
    if decision == "not_failed":
        session.rollback()
        raise ValueError("job_not_failed")
    if decision == "unsafe_facts":
        session.rollback()
        raise ShipmentApplyRetryBlocked(
            "unsafe_facts",
            "Apply already wrote shipment facts for this job, so it was not started again. "
            "Open the job in Import Centre and review the shipment there.",
        )
    if decision == "needs_validation":
        session.rollback()
        raise ShipmentApplyRetryBlocked(
            "needs_validation",
            "This apply has no shipment evidence left to write. "
            "Open the job in Import Centre and run validation again.",
        )

    job.stage = "validated"
    session.flush()
    try:
        claim_import_pipeline_dispatch_sync(session, job_id, import_mode="apply")
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(job)
    return job
