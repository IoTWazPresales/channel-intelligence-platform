"""DSI import: finalize apply — refresh staging resolutions, upsert facts, promote job to loaded."""

from __future__ import annotations

import logging
from typing import Any

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingestion.pipeline import STAGE_LOADED, STAGE_VALIDATED
from app.models.import_distributor_si import ImportDistributorSiStagingLine
from app.models.ingestion import ImportJob
from app.services.imports.distributor_sales_inventory import (
    _load_product_resolution_index,
    build_refresh_context,
    refresh_dsi_staging_line_resolution,
    upsert_dsi_facts_for_staging_job,
)

logger = logging.getLogger(__name__)


class DsiApplyCompletionError(ValueError):
    """Business-rule failure for DSI apply completion."""


def complete_dsi_import_job_to_loaded(db: Session, job_id: int, *, on_progress: Any = None) -> dict[str, Any]:
    """Re-resolve staging lines, upsert facts, set job to ``loaded`` when rules pass.

    Completion rules:
    - Template ``distributor_inventory``
    - Stage ``validated``
    - ``import_mode == apply``
    - No human-fixable staging line with ``resolution_status == blocked`` after refresh
      (structural / master-data exclusions and auto-excludes do not gate apply). A sale that waits
      only for its customer does not gate apply either: it stays open, and a later match adds it.
    - Fact upsert completes without recorded errors
    """
    job = db.get(ImportJob, int(job_id))
    if not job:
        raise DsiApplyCompletionError("Import job not found")
    if (job.template_slug or "") != "distributor_inventory":
        raise DsiApplyCompletionError("Job is not a distributor_inventory (DSI) import")
    if (job.stage or "") != STAGE_VALIDATED:
        raise DsiApplyCompletionError(f"Job stage must be {STAGE_VALIDATED!r}; current is {job.stage!r}")
    if (job.import_mode or "") != "apply":
        raise DsiApplyCompletionError("import_mode must be apply to complete DSI fact apply")

    # The products of the job's own tenant, as at validation.
    tenant_id = str(getattr(job, "tenant_id", None) or "default")
    prod_idx = _load_product_resolution_index(db, **({} if tenant_id == "default" else {"tenant_id": tenant_id}))
    lines = list(
        db.scalars(
            select(ImportDistributorSiStagingLine)
            .where(ImportDistributorSiStagingLine.import_job_id == job.id)
            .order_by(ImportDistributorSiStagingLine.source_row_number)
        ).all()
    )
    if not lines:
        raise DsiApplyCompletionError("No DSI staging lines for this job")

    # Shipment-evidence cache and ignored customers are loaded once for the whole job: a per-row
    # shipment-evidence count took ~1 s each and made a 36k-line apply run for hours.
    ctx = build_refresh_context(db, job, lines, prod_idx)
    total = len(lines)
    for i, line in enumerate(lines, start=1):
        refresh_dsi_staging_line_resolution(db, job, line, prod_idx, **ctx)
        if on_progress is not None and (i % 500 == 0 or i == total):
            try:
                on_progress("refreshing_lines", "Re-checking staged rows", i, total)
            except Exception:
                pass
        if i % 5000 == 0:
            logger.info("DSI apply refresh job_id=%s %d / %d lines", job.id, i, total)

    from app.services.imports.dsi_product_running_change import (
        build_dsi_apply_exclusion_summary,
        is_human_fixable_dsi_blocked_staging_line,
        reapply_dsi_steward_ignored_customer_staging_lines,
        reapply_dsi_steward_ignored_product_staging_lines,
    )

    reapply_dsi_steward_ignored_product_staging_lines(db, int(job.id))
    reapply_dsi_steward_ignored_customer_staging_lines(db, int(job.id))
    db.flush()

    from app.services.imports.dsi_follow_up import enqueue_open_rows, enqueue_recompute, jobs_with_open_rows, waits_for_customer

    open_lines = [ln for ln in lines if waits_for_customer(ln)]
    blocked = [ln for ln in lines if is_human_fixable_dsi_blocked_staging_line(ln) and not waits_for_customer(ln)]
    if blocked:
        raise DsiApplyCompletionError(
            f"{len(blocked)} staging line(s) still human-fixable blocked after refresh "
            f"(e.g. row {blocked[0].source_row_number})"
        )

    open_rows = len(open_lines)
    open_units = float(sum(abs(ln.quantity_sold or 0) for ln in open_lines))

    apply_exclusion = build_dsi_apply_exclusion_summary(db, int(job.id), lines)

    db.flush()
    _sell, _inv, _ret, apply_errors = upsert_dsi_facts_for_staging_job(db, job, on_progress=on_progress)
    if apply_errors:
        msg = "; ".join(apply_errors[:12])
        logger.warning("DSI fact apply reported errors job_id=%s: %s", job.id, msg)
        raise DsiApplyCompletionError(f"Fact upsert errors: {msg}")

    job.stage = STAGE_LOADED
    job.status = "completed"
    db.add(job)
    db.commit()
    db.refresh(job)

    # Distributors whose other files gave way, or count again: everything derived is worked out again.
    changed = {int(d) for d in ((job.staged_metadata or {}).get("distributor_si") or {}).get("counting_changed_for") or []}
    period_ends = db.execute(
        select(
            ImportDistributorSiStagingLine.resolved_distributor_id,
            func.max(ImportDistributorSiStagingLine.snapshot_date),
            func.max(ImportDistributorSiStagingLine.transaction_date),
        )
        .where(
            ImportDistributorSiStagingLine.import_job_id == job.id,
            ImportDistributorSiStagingLine.resolved_distributor_id.isnot(None),
        )
        .group_by(ImportDistributorSiStagingLine.resolved_distributor_id)
        .order_by(ImportDistributorSiStagingLine.resolved_distributor_id)
    ).all()
    for dist_id, last_stock, last_sale in period_ends:
        period_end = last_stock or last_sale
        if period_end is None or int(dist_id) in changed:
            continue
        _dispatch_derived(db, job, int(dist_id), period_end, tenant_id=tenant_id)
    try:
        enqueue_recompute(int(job.id), changed, tenant_id=tenant_id)
        # Customers matched on this file can be the ones an earlier file waits for.
        if jobs_with_open_rows(db, tenant_id):
            enqueue_open_rows(int(job.id), tenant_id=tenant_id)
    except Exception:
        logger.exception("DSI follow-up tasks not started job_id=%s; the job remains loaded", job.id)
        db.rollback()

    # Import-complete rail: merged-id leftover flag (warning, not a block) then report fan-out.
    from app.services.imports.merged_id_leftover_check import run_import_complete_rail

    run_import_complete_rail(db, job)

    return {
        "ok": True,
        "import_job_id": int(job.id),
        "stage": job.stage,
        "status": job.status,
        "staging_rows": len(lines),
        "apply_exclusion": apply_exclusion,
        "open_customer_rows": open_rows,
        "open_customer_units": open_units,
    }


def _dispatch_derived(db: Session, job: ImportJob, distributor_id: int, period_end: date, *, tenant_id: str) -> None:
    """Start what is derived from one distributor's facts.

    The facts are committed and the job is loaded by now. A failure here must not revert that, so it is
    only logged: the job stays ``loaded``, never ``failed``.
    """
    try:
        from app.services.imports.dsi_soh_reconciliation_enqueue import dispatch_dsi_soh_reconciliation_after_apply
        from app.services.imports.dsi_velocity_enqueue import dispatch_dsi_velocity_after_apply
        from app.services.imports.woc_observation import WOC_TRIGGER_DSI_APPLY
        from app.services.imports.woc_observation_sync import run_woc_observation_for_distributor_sync

        dispatch_dsi_soh_reconciliation_after_apply(db, job, distributor_id=distributor_id, period_end_date=period_end)
        dispatch_dsi_velocity_after_apply(db, job, distributor_id)
        run_woc_observation_for_distributor_sync(
            tenant_id=tenant_id,
            distributor_id=distributor_id,
            import_job_id=int(job.id),
            trigger=WOC_TRIGGER_DSI_APPLY,
            file_period_end=period_end,
        )
        db.commit()
        db.refresh(job)
    except Exception:
        logger.exception(
            "DSI post-load derivation dispatch failed job_id=%s distributor_id=%s; facts applied and job remains loaded",
            job.id, distributor_id,
        )
        try:
            db.rollback()
        except Exception:
            logger.exception("DSI post-load rollback failed job_id=%s", job.id)
