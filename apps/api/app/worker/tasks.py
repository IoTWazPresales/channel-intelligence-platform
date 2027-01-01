import logging
import time
from datetime import datetime, timezone
from typing import Any

from app.core.dev_celery_logging import DEV_CELERY_LOGGER
from app.ingestion.pipeline import process_import_job_sync
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


def _celery_progress_meta(**fields: Any) -> dict[str, Any]:
    """PROGRESS meta with ``progress_at`` heartbeat for reaper / UI liveness."""
    return {
        **fields,
        "progress_at": datetime.now(timezone.utc).isoformat(),
    }


def _write_task_level_failure(job_id: int) -> None:
    """Best-effort STAGE_FAILED writeback for exceptions that escape process_import_job_sync.

    Called when an exception is raised outside the inner try/except in the pipeline (e.g.
    RawFileMetadata not found, storage read failure, or post-processing hook failure). The inner
    handler already covers exceptions inside the pipeline try block, so this is a safety net for
    the edges that sit outside it.
    """
    from datetime import datetime, timezone

    from app.db.session_sync import SessionLocal
    from app.ingestion.pipeline import STAGE_FAILED
    from app.models.ingestion import ImportJob

    try:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            if job and job.stage != STAGE_FAILED:
                job.status = "failed"
                job.stage = STAGE_FAILED
                job.error_summary = "Task-level failure; see worker log for exception detail."
                job.completed_at = datetime.now(timezone.utc)
                db.commit()
    except Exception:
        logger.exception("STAGE_FAILED writeback also failed job_id=%s", job_id)


def run_product_master_commit_job(
    job_id: int,
    confirm_destructive: bool,
    *,
    celery_task_id: str | None,
) -> int:
    """Shared implementation for Celery worker and explicit dev-only dispatch paths."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.product_master_workflow import run_pm_commit_worker

    if celery_task_id == "dev-in-process-thread":
        DEV_CELERY_LOGGER.warning(
            "EXECUTION: Product Master commit job_id=%s running in-process (DEV ONLY, "
            "CIP_DEV_CELERY_DISPATCH=in_process_thread). Not broker-isolated.",
            job_id,
        )

    try:
        with SessionLocal() as db:
            run_pm_commit_worker(
                db,
                job_id,
                confirm_destructive=confirm_destructive,
                celery_task_id=celery_task_id,
            )
    except Exception:
        logger.exception("product_master_commit job failed job_id=%s", job_id)
        raise
    return job_id


def _persist_process_job_celery_slot(job_id: int, celery_task_id: str | None) -> None:
    """Ensure ``staged_metadata.celery_task_id`` is set for activity-feed / dsi-progress polling.

    HTTP dispatch writes this slot before the worker starts, but validate heartbeats can
    overwrite staged_metadata from an in-memory snapshot that predates that write. Re-assert
    the broker task id at worker entry so the bell and background-tasks list stay wired.
    """
    if not celery_task_id or not str(celery_task_id).strip():
        return
    from app.services.imports.import_background_slots import SLOT_MAIN, set_task_slot_by_job_id

    set_task_slot_by_job_id(job_id, SLOT_MAIN, task_id=str(celery_task_id).strip())


@celery_app.task(name="imports.process_job", bind=True)
def process_import_job_task(self, job_id: int) -> int:
    from app.db.session_sync import SessionLocal

    _persist_process_job_celery_slot(job_id, str(self.request.id) if self.request else None)

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        with SessionLocal() as db:
            job = process_import_job_sync(db, job_id, on_progress=_on_progress)
            dsi_failed = job is not None and job.template_slug == "distributor_inventory" and job.status == "failed"
    except Exception:
        logger.exception("process_import_job_task failed job_id=%s — writing STAGE_FAILED", job_id)
        _write_task_level_failure(job_id)
        raise
    # The pipeline already persisted the original error. Do not write it a second time.
    if dsi_failed:
        raise RuntimeError(f"DSI import {job_id} failed. See the import job for details.")
    return job_id


@celery_app.task(name="imports.shipment_apply", bind=True, ack_late=True)
def shipment_apply_task(self, job_id: int) -> dict:
    """Background apply for an ``inbound_shipments`` job (auto-map → batched fact upsert → loaded)."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.shipment_apply_sync import run_shipment_apply_sync

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                
                ),
            )
        except Exception:
            pass

    started = time.perf_counter()
    try:
        with SessionLocal() as db:
            result = run_shipment_apply_sync(db, job_id, on_progress=_on_progress)
            logger.info(
                "shipment_stage job_id=%s stage=%s elapsed_s=%.3f",
                int(job_id),
                "shipment_apply_task",
                time.perf_counter() - started,
            )
            if result.get("outcome") == "failed":
                return result
            return result
    except Exception as exc:
        logger.exception("shipment_apply_task failed job_id=%s — recording failure", job_id)
        from app.services.imports.shipment_apply_failure import record_shipment_apply_failure

        return record_shipment_apply_failure(job_id, exc)


@celery_app.task(name="imports.cst_apply", bind=True, ack_late=True)
def cst_apply_task(
    self, job_id: int, preview_token: str | None = None, preview_task_id: str | None = None
) -> dict:
    """Background apply for a ``customer_sell_through`` job (N-0111; mirrors ``imports.shipment_apply``)."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.cst_apply_sync import record_cst_apply_failure, run_cst_apply_sync

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(
                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                ),
            )
        except Exception:
            pass

    try:
        with SessionLocal() as db:
            return run_cst_apply_sync(
                db, job_id, on_progress=_on_progress,
                preview_token=preview_token, preview_task_id=preview_task_id,
            )
    except Exception as exc:
        logger.exception("cst_apply_task failed job_id=%s — recording failure", job_id)
        return record_cst_apply_failure(job_id, exc, expected_task_id=preview_task_id)


def _shipment_bulk_progress(self, phase: str, phase_label: str):
    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase=phase,
                    phase_label=phase_label,
                    current_row=current,
                    total_rows=total,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    return _on_progress


@celery_app.task(name="imports.shipment_bulk_map_customer", bind=True, ack_late=True)
def shipment_bulk_map_customer_task(self, job_id: int, payload: dict) -> dict:
    """Background bulk-map of shipment customer candidates to one customer (progress per candidate)."""
    from app.services.imports.shipment_bulk_steward_enqueue import run_shipment_bulk_map_customer_sync

    try:
        return run_shipment_bulk_map_customer_sync(
            job_id, payload, on_progress=_shipment_bulk_progress(self, "mapping_customers", "Mapping channel partners")
        )
    except Exception:
        logger.exception("shipment_bulk_map_customer failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.shipment_bulk_apply_plans", bind=True, ack_late=True)
def shipment_bulk_apply_plans_task(self, job_id: int, payload: dict) -> dict:
    """Background apply of persisted shipment candidate plans (progress per candidate)."""
    from app.services.imports.shipment_bulk_steward_enqueue import run_shipment_bulk_apply_plans_sync

    try:
        return run_shipment_bulk_apply_plans_sync(
            job_id, payload, on_progress=_shipment_bulk_progress(self, "applying_plans", "Applying confirmed plans")
        )
    except Exception:
        logger.exception("shipment_bulk_apply_plans failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.shipment_bulk_provisional_customers", bind=True, ack_late=True)
def shipment_bulk_provisional_customers_task(self, job_id: int, payload: dict) -> dict:
    """Background bulk provisional customer creation for shipment steward (progress per group)."""
    from app.services.imports.shipment_bulk_steward_enqueue import (
        run_shipment_bulk_provisional_customers_sync,
    )

    try:
        return run_shipment_bulk_provisional_customers_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "creating_provisional_customers", "Creating provisional customers"),
        )
    except Exception:
        logger.exception("shipment_bulk_provisional_customers failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.shipment_bulk_ignore", bind=True, ack_late=True)
def shipment_bulk_ignore_task(self, job_id: int, payload: dict) -> dict:
    """Batch reject shipment mapping candidates (steward_rejected per candidate commit)."""
    from app.services.imports.shipment_bulk_steward_enqueue import run_shipment_bulk_ignore_sync

    candidate_ids = payload.get("candidate_ids") or []

    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase="rejecting_candidates",
                    phase_label="Rejecting steward candidates",
                    current_row=current,
                    total_rows=total,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        return run_shipment_bulk_ignore_sync(
            job_id,
            payload,
            on_progress=_on_progress,
        )
    except Exception:
        logger.exception("shipment_bulk_ignore failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.shipment_resolution_plan_compute", bind=True, ack_late=True)
def shipment_resolution_plan_compute_task(self, job_id: int, payload: dict) -> dict:
    from app.services.imports.shipment_resolution_plan_compute_sync import run_shipment_resolution_plan_compute_sync

    try:
        return run_shipment_resolution_plan_compute_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "computing_plan", "Computing resolution plan"),
        )
    except Exception:
        logger.exception("shipment_resolution_plan_compute failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.shipment_resolution_plan_apply", bind=True, ack_late=True)
def shipment_resolution_plan_apply_task(self, job_id: int, payload: dict) -> dict:
    from app.services.imports.shipment_resolution_plan_apply_sync import run_shipment_resolution_plan_apply_sync

    try:
        return run_shipment_resolution_plan_apply_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "applying_plan", "Applying resolution plan"),
        )
    except Exception:
        logger.exception("shipment_resolution_plan_apply failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cpor_historical_resolution_plan_compute", bind=True, ack_late=True)
def cpor_historical_resolution_plan_compute_task(self, job_id: int, payload: dict) -> dict:
    """Build the CPOR historical steward resolution plan off the HTTP request path (D-013)."""
    from app.services.cpor.historical_import.resolution_plan_enqueue import (
        run_cpor_historical_resolution_plan_compute_sync,
    )

    try:
        return run_cpor_historical_resolution_plan_compute_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "computing_plan", "Computing CPOR resolution plan"),
        )
    except Exception:
        logger.exception("cpor_historical_resolution_plan_compute failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cpor_historical_resolution_plan_apply", bind=True, ack_late=True)
def cpor_historical_resolution_plan_apply_task(self, job_id: int, payload: dict) -> dict:
    """Apply CPOR historical resolution-plan rows — per-token map_staging_token calls (D-013)."""
    from app.services.cpor.historical_import.resolution_plan_enqueue import (
        run_cpor_historical_resolution_plan_apply_sync,
    )

    try:
        return run_cpor_historical_resolution_plan_apply_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "applying_plan", "Applying CPOR resolution plan"),
        )
    except Exception:
        logger.exception("cpor_historical_resolution_plan_apply failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cst_resolution_plan_compute", bind=True, ack_late=True)
def cst_resolution_plan_compute_task(self, job_id: int, payload: dict) -> dict:
    """Build the CST steward resolution plan off the HTTP request path (Unit E2)."""
    from app.services.imports.cst_resolution_plan_enqueue import run_cst_resolution_plan_compute_sync

    try:
        return run_cst_resolution_plan_compute_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "computing_plan", "Computing CST resolution plan"),
        )
    except Exception:
        logger.exception("cst_resolution_plan_compute failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cst_resolution_plan_apply", bind=True, ack_late=True)
def cst_resolution_plan_apply_task(self, job_id: int, payload: dict) -> dict:
    """Apply CST resolution-plan rows — per-candidate resolve_cst_candidate_sync (Unit E2)."""
    from app.services.imports.cst_resolution_plan_enqueue import run_cst_resolution_plan_apply_sync

    try:
        return run_cst_resolution_plan_apply_sync(
            job_id,
            payload,
            on_progress=_shipment_bulk_progress(self, "applying_plan", "Applying CST resolution plan"),
        )
    except Exception:
        logger.exception("cst_resolution_plan_apply failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cst_bulk_ignore", bind=True, ack_late=True)
def cst_bulk_ignore_task(self, job_id: int, payload: dict) -> dict:
    """Background CST bulk ignore (Unit E S8)."""
    from app.services.imports.cst_steward_bulk_enqueue import run_cst_bulk_ignore_sync

    try:
        return run_cst_bulk_ignore_sync(job_id, payload)
    except Exception:
        logger.exception("cst_bulk_ignore failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.cpor_historical_apply", bind=True, ack_late=True)
def cpor_historical_apply_task(self, job_id: int) -> dict:
    """Background apply for ``cpor_historical_cases`` (staging → case/line upsert)."""
    from app.services.cpor.historical_import.apply_sync import run_cpor_historical_apply_sync

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        return run_cpor_historical_apply_sync(job_id, on_progress=_on_progress)
    except Exception:
        logger.exception("cpor_historical_apply_task failed job_id=%s", job_id)
        _write_task_level_failure(job_id)
        raise


@celery_app.task(name="imports.cpor_payment_apply", bind=True, ack_late=True)
def cpor_payment_apply_task(self, job_id: int) -> dict:
    """Background apply for ``cpor_payment_evidence`` (staged payments → payments in CIP)."""
    from app.services.cpor.payment_evidence.pipeline import run_cpor_payment_apply_job

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(
                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                ),
            )
        except Exception:
            pass

    try:
        return run_cpor_payment_apply_job(job_id, on_progress=_on_progress)
    except Exception:
        logger.exception("cpor_payment_apply_task failed job_id=%s", job_id)
        _write_task_level_failure(job_id)
        raise


@celery_app.task(name="imports.dsi_apply", bind=True, ack_late=True)
def dsi_apply_task(self, job_id: int) -> dict:
    """Background apply for a ``distributor_inventory`` job (pipeline apply → complete-to-loaded)."""
    from app.services.imports.dsi_apply_sync import run_dsi_apply_sync

    def _on_progress(phase: str, phase_label: str, current_row: int, total_rows: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase=phase,
                    phase_label=phase_label,
                    current_row=current_row,
                    total_rows=total_rows,
                    pct=round(current_row / total_rows * 100) if total_rows else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        return run_dsi_apply_sync(job_id, on_progress=_on_progress)
    except Exception:
        logger.exception("dsi_apply_task failed job_id=%s — writing STAGE_FAILED", job_id)
        _write_task_level_failure(job_id)
        raise


@celery_app.task(name="imports.infer_dsi")
def infer_dsi_import_job_task(job_id: int) -> int:
    """DSI upload infer (headers + initial field_mapping → ``dsi_mapping_ready``)."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.dsi_mapping_workflow import infer_dsi_job_sync

    with SessionLocal() as db:
        infer_dsi_job_sync(db, job_id)
    return job_id


@celery_app.task(name="imports.dsi_bulk_ignore", bind=True, ack_late=True)
def dsi_bulk_ignore_task(self, job_id: int, payload: dict) -> dict:
    """Batch ignore DSI mapping candidates (single commit; one staging demotion pass)."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.dsi_bulk_ignore_sync import run_dsi_bulk_ignore_sync

    candidate_ids = payload.get("candidate_ids") or []
    notes = payload.get("notes")

    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase="ignoring_candidates",
                    phase_label="Ignoring steward candidates",
                    current_row=current,
                    total_rows=total,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        with SessionLocal() as db:
            return run_dsi_bulk_ignore_sync(
                db,
                job_id,
                list(candidate_ids),
                notes=notes,
                on_progress=_on_progress,
            )
    except Exception:
        logger.exception("dsi_bulk_ignore failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_bulk_provisional_customers", bind=True, ack_late=True)
def dsi_bulk_provisional_customers_task(self, job_id: int, payload: dict) -> dict:
    """Batch provisional customer creates for DSI bulk steward (single commit, one replan on client)."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.dsi_bulk_provisional_customers_sync import run_dsi_bulk_provisional_customers_sync
    from app.services.imports.dsi_follow_up import after_customer_match

    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase="creating_provisional_customers",
                    phase_label="Creating provisional customers",
                    current_row=current,
                    total_rows=total,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        with SessionLocal() as db:
            result = run_dsi_bulk_provisional_customers_sync(
                db, job_id, payload, on_progress=_on_progress
            )
        from app.services.imports.dsi_post_validate_auto_apply import try_flush_deferred_dsi_post_validate_auto_apply

        with SessionLocal() as flush_db:
            if try_flush_deferred_dsi_post_validate_auto_apply(flush_db, job_id):
                flush_db.commit()
        after_customer_match(job_id)
        return result
    except Exception:
        logger.exception("dsi_bulk_provisional_customers failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_resolution_plan_apply", bind=True, ack_late=True)
def dsi_resolution_plan_apply_task(self, job_id: int, payload: dict) -> dict:
    """Apply DSI resolution-plan rows (steward map/provisional/product) with progress updates."""
    from app.services.imports.dsi_post_validate_auto_apply import try_flush_deferred_dsi_post_validate_auto_apply
    from app.services.imports.dsi_follow_up import after_customer_match
    from app.services.imports.dsi_resolution_plan_apply_sync import run_dsi_resolution_plan_apply_sync
    from app.db.session_sync import SessionLocal

    candidate_ids = payload.get("candidate_ids") or []
    total_rows = len(candidate_ids) if isinstance(candidate_ids, list) else 0

    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase="applying_resolution_plan",
                    phase_label="Applying resolution plan",
                    current_row=current,
                    total_rows=total or total_rows,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        _on_progress(0, total_rows or 1)
        result = run_dsi_resolution_plan_apply_sync(job_id, payload, on_progress=_on_progress)
        with SessionLocal() as db:
            if try_flush_deferred_dsi_post_validate_auto_apply(db, job_id):
                db.commit()
        after_customer_match(job_id)
        return result
    except Exception:
        logger.exception("dsi_resolution_plan_apply failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_resolution_plan_compute", bind=True, ack_late=True)
def dsi_resolution_plan_compute_task(self, job_id: int, payload: dict) -> dict:
    """Build DSI steward resolution plan off the HTTP request path."""
    from app.services.imports.dsi_post_validate_auto_apply import try_flush_deferred_dsi_post_validate_auto_apply
    from app.services.imports.dsi_resolution_plan_compute_sync import run_dsi_resolution_plan_compute_sync
    from app.db.session_sync import SessionLocal

    def _on_progress(current: int, total: int) -> None:
        try:
            self.update_state(
                state="PROGRESS",
                meta=_celery_progress_meta(

                    phase="computing_resolution_plan",
                    phase_label="Computing resolution plan",
                    current_row=current,
                    total_rows=total,
                    pct=round(current / total * 100) if total else 0,
                
                ),
            )
        except Exception:
            pass

    try:
        result = run_dsi_resolution_plan_compute_sync(job_id, payload, on_progress=_on_progress)
        with SessionLocal() as db:
            if try_flush_deferred_dsi_post_validate_auto_apply(db, job_id):
                db.commit()
        return result
    except Exception:
        logger.exception("dsi_resolution_plan_compute failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_soh_reconciliation", bind=True, ack_late=True)
def dsi_soh_reconciliation_task(self, job_id: int, payload: dict) -> dict:
    """Background SOH reconciliation after DSI apply."""
    from app.services.imports.dsi_soh_reconciliation_sync import run_dsi_soh_reconciliation_sync

    try:
        return run_dsi_soh_reconciliation_sync(job_id, payload)
    except Exception:
        logger.exception("dsi_soh_reconciliation failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_velocity_compute", bind=True, ack_late=True)
def dsi_velocity_compute_task(self, job_id: int, payload: dict) -> dict:
    """Background sell-out velocity compute after DSI apply."""
    from app.services.imports.dsi_velocity_sync import run_dsi_velocity_compute_sync

    try:
        return run_dsi_velocity_compute_sync(job_id, payload)
    except Exception:
        logger.exception("dsi_velocity_compute failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_recompute_distributors", bind=True, ack_late=True)
def dsi_recompute_distributors_task(self, job_id: int, payload: dict) -> dict:
    """Everything derived from a distributor's sales, after other rows count than before."""
    from app.services.imports.dsi_follow_up import run_recompute_sync

    return run_recompute_sync(job_id, payload)


@celery_app.task(name="imports.dsi_open_rows", bind=True, ack_late=True)
def dsi_open_rows_task(self, job_id: int, payload: dict) -> dict:
    """Load the rows of loaded files that waited for their customer."""
    from app.services.imports.dsi_follow_up import run_open_rows_sync

    return run_open_rows_sync(job_id, payload)


@celery_app.task(name="imports.woc_observation_reconstruct", bind=True, ack_late=True)
def woc_observation_reconstruct_task(self, job_id: int, payload: dict) -> dict:
    """Ops replay / retry of weeks-of-cover observation reconstruct (BACKLOG-097-D)."""
    from app.services.imports.woc_observation_sync import run_woc_observation_after_apply_sync

    try:
        return run_woc_observation_after_apply_sync(job_id, payload)
    except Exception:
        logger.exception("woc_observation_reconstruct failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.dsi_forecasting", bind=True, ack_late=True)
def dsi_forecasting_task(self, job_id: int, payload: dict) -> dict:
    """Background DSI forecasting after velocity compute."""
    from app.services.imports.dsi_forecasting_sync import run_dsi_forecasting_sync

    try:
        return run_dsi_forecasting_sync(job_id, payload)
    except Exception:
        logger.exception("dsi_forecasting failed job_id=%s", job_id)
        raise


@celery_app.task(name="customers.full_merge_confirm", bind=True, ack_late=True)
def customer_full_merge_confirm_task(self, payload: dict) -> dict:
    """Steward-confirmed full customer merge (name-similarity group)."""
    from app.db.session_sync import SessionLocal
    from app.services.customer_full_merge import confirm_customer_full_merge_sync

    with SessionLocal() as db:
        return confirm_customer_full_merge_sync(
            db,
            similarity_key=str(payload["similarity_key"]),
            survivor_id=int(payload["survivor_id"]),
            audit_note=str(payload["audit_note"]),
            performed_by=payload.get("performed_by"),
            customer_ids=payload.get("customer_ids"),
        )


@celery_app.task(name="distributors.full_merge_confirm", bind=True, ack_late=True)
def distributor_full_merge_confirm_task(self, payload: dict) -> dict:
    """Steward-confirmed full distributor merge (name-similarity group)."""
    from app.db.session_sync import SessionLocal
    from app.services.distributor_full_merge import confirm_distributor_full_merge_sync

    with SessionLocal() as db:
        return confirm_distributor_full_merge_sync(
            db,
            similarity_key=str(payload["similarity_key"]),
            survivor_id=int(payload["survivor_id"]),
            audit_note=str(payload["audit_note"]),
            performed_by=payload.get("performed_by"),
            distributor_ids=payload.get("distributor_ids"),
        )


@celery_app.task(name="customers.alias_scope_merge_confirm", bind=True, ack_late=True)
def customer_alias_scope_merge_confirm_task(self, payload: dict) -> dict:
    """Steward-confirmed customer alias-scope merge."""
    from app.db.session_sync import SessionLocal
    from app.services.customer_alias_scope_merge import confirm_customer_alias_scope_merge_sync

    with SessionLocal() as db:
        return confirm_customer_alias_scope_merge_sync(
            db,
            normalized_token=str(payload["normalized_token"]),
            source_definition_id=payload.get("source_definition_id"),
            distributor_id=payload.get("distributor_id"),
            survivor_id=int(payload["survivor_id"]),
            audit_note=str(payload["audit_note"]),
            performed_by=payload.get("performed_by"),
        )


def run_product_master_validate_job(job_id: int, *, celery_task_id: str | None) -> int:
    """Shared implementation for Celery worker and explicit dev-only dispatch paths."""
    from app.services.imports.pm_validate_sync import run_product_master_validate_sync

    if celery_task_id == "dev-in-process-thread":
        DEV_CELERY_LOGGER.warning(
            "EXECUTION: Product Master validate job_id=%s running in-process (DEV ONLY, "
            "CIP_DEV_CELERY_DISPATCH=in_process_thread). Not broker-isolated.",
            job_id,
        )

    try:
        return run_product_master_validate_sync(job_id, celery_task_id=celery_task_id)
    except Exception:
        logger.exception("product_master_validate job failed job_id=%s", job_id)
        raise


@celery_app.task(name="imports.product_master_validate", bind=True, ack_late=True)
def product_master_validate_task(self, job_id: int) -> int:
    """Background Product Master validation: must be enqueued via try_enqueue_pm_validate_sync first."""
    celery_id = getattr(getattr(self, "request", None), "id", None)
    return run_product_master_validate_job(
        job_id,
        celery_task_id=str(celery_id) if celery_id else None,
    )


@celery_app.task(name="commercial_planner.parse_lineup_case", bind=True, ack_late=True)
def commercial_planner_lineup_parse_task(
    self,
    case_id: int,
    filename: str,
    file_b64: str,
    import_job_id: int,
    template_slug: str = "current_lineup",
    source_code: str = "current_lineup_system",
) -> dict:
    """Background lineup parse for large uploads (current_lineup or unified_lineup)."""
    from app.services.commercial_planner.lineup_parse_worker import run_lineup_case_parse_job

    celery_id = getattr(getattr(self, "request", None), "id", None)
    if celery_id == "dev-in-process-thread":
        DEV_CELERY_LOGGER.warning(
            "EXECUTION: lineup parse case_id=%s in-process (DEV ONLY).",
            case_id,
        )
    try:
        return run_lineup_case_parse_job(
            case_id,
            filename,
            file_b64,
            import_job_id,
            celery_task_id=str(celery_id) if celery_id else None,
            template_slug=template_slug,
            source_code=source_code,
        )
    except Exception:
        logger.exception("lineup parse failed case_id=%s", case_id)
        raise


@celery_app.task(name="imports.product_master_commit", bind=True, ack_late=True)
def product_master_commit_task(self, job_id: int, confirm_destructive: bool) -> int:
    """Background Product Master apply: must be enqueued via try_enqueue_pm_commit_sync first."""
    celery_id = getattr(getattr(self, "request", None), "id", None)
    return run_product_master_commit_job(
        job_id,
        confirm_destructive,
        celery_task_id=str(celery_id) if celery_id else None,
    )


@celery_app.task(name="imports.reap_stale_running_jobs")
def reap_stale_running_jobs_task() -> dict:
    """Beat task: fail import jobs stuck ``running`` when Celery confirms work is dead."""
    from app.services.imports.running_import_job_reaper import reap_stale_running_import_jobs_sync
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}

    return reap_stale_running_import_jobs_sync()


@celery_app.task(name="imports.cst_advance_report_slots")
def cst_advance_report_slots_task() -> dict:
    """Beat task: create/advance CST expected-report slots (due→late→missing). Idempotent."""
    from app.db.session_sync import SessionLocal
    from app.services.imports.cst_d1 import advance_cst_report_slots
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}

    with SessionLocal() as session:
        result = advance_cst_report_slots(session)
        session.commit()
        return result


@celery_app.task(name="reports.run_due_schedules")
def reports_run_due_schedules_task() -> dict:
    """Beat/interval task: deliver enabled weekly/daily schedules whose next_run_at is due."""
    from app.services.report_schedule_runner import run_due_schedules_sync
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}

    return run_due_schedules_sync()


@celery_app.task(name="reports.fanout_import_complete")
def reports_fanout_import_complete_task(tenant_id: str) -> dict:
    """Event task: fan-out on_import_complete schedules after DSI/shipment apply."""
    from app.services.report_schedule_runner import fanout_on_import_complete_sync

    return fanout_on_import_complete_sync(tenant_id=str(tenant_id or "default"))


def _listing_live_fetch_enabled() -> bool:
    """`CIP_LISTING_LIVE_FETCH` truthy values: 1/true/on — default off (P5)."""
    from app.services.listing_capture.observation import listing_live_fetch_enabled

    return listing_live_fetch_enabled()


@celery_app.task(name="listing_capture.autoconfigure_sites")
def listing_capture_autoconfigure_sites_task(
    tenant_id: str | None = None,
    on_demand: bool = False,
    tenant_ids: list[str] | None = None,
    startup: bool = False,
    customer_id: int | None = None,
    site_key: str | None = None,
    attempt_id: str | None = None,
) -> dict:
    """Beat task: fill empty listing-site rows for reporting customers. Idempotent.

    Scheduled daily at 05:20 UTC. The listing-capture poll runs every 30 minutes.
    ``on_demand=True`` runs even when dev beat is disabled (the steward endpoint
    calls the service directly). ``startup=True`` is the worker-up catch-up: it
    uses the scheduled tenant gates and is not skipped because beat is off.
    """
    import logging

    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.autoconfig import autoconfigure_sites
    from app.services.listing_capture.observation import default_http_hop
    from app.worker.celery_queues import dev_beat_disabled

    log = logging.getLogger(__name__)
    if dev_beat_disabled() and not on_demand and not startup:
        return {"skipped": True, "reason": "dev_beat_disabled"}

    live = _listing_live_fetch_enabled()
    if not on_demand:
        # Scheduled run: discovery runs only for tenants whose user switched
        # ``discovery.schedule_enabled`` on, and only when that tenant saved both
        # timings. Off by default; a missing timing is not filled in.
        if tenant_ids:
            scheduled_tenants = [str(item) for item in tenant_ids]
        else:
            from app.services.listing_capture.autoconfig_schedule import due_scheduled_tenants
            from app.services.tenant_settings import KEY_DISCOVERY_SCHEDULE, tenants_with_true

            with SessionLocal() as gate_session:
                enabled = tenants_with_true(gate_session, KEY_DISCOVERY_SCHEDULE)
                if tenant_id is not None:
                    enabled = [item for item in enabled if item == tenant_id]
                if not enabled:
                    log.info("listing capture autoconfigure skipped: discovery_schedule_off")
                    return {"skipped": True, "reason": "discovery_schedule_off"}
                due, skipped_tenants = due_scheduled_tenants(gate_session)
            if tenant_id is not None:
                due = [item for item in due if item == tenant_id]
                skipped_tenants = [
                    row for row in skipped_tenants if row.get("tenant_id") == tenant_id
                ]
            if not due:
                log.info("listing capture autoconfigure skipped: %s", skipped_tenants)
                reason = (
                    skipped_tenants[0]["reason"]
                    if len(skipped_tenants) == 1
                    else "discovery_timing_not_configured"
                )
                return {"skipped": True, "reason": reason, "tenants": skipped_tenants}
            scheduled_tenants = due
    else:
        scheduled_tenants = None
    pair = (
        on_demand
        and tenant_id
        and customer_id is not None
        and bool(str(site_key or "").strip())
    )
    task_id = None
    if pair:
        from celery import current_task

        from app.services.listing_capture.autoconfig_schedule import claim_pair_continuation

        task_id = getattr(getattr(current_task, "request", None), "id", None)
        claimed = claim_pair_continuation(
            str(tenant_id),
            int(customer_id),
            str(site_key),
            attempt_id=attempt_id,
            task_id=task_id,
        )
        if not claimed:
            log.info(
                "listing capture autoconfigure skipped stale or duplicate pair attempt %s:%s",
                customer_id,
                site_key,
            )
            return {"skipped": True, "reason": "stale_or_duplicate_attempt"}
    try:
        with SessionLocal() as session:
            report = autoconfigure_sites(
                session,
                tenant_id=tenant_id,
                tenant_ids=scheduled_tenants,
                http_get=default_http_hop if live else None,
                customer_id=customer_id,
                site_key=site_key,
                # One pair: find and store the reader only. Its product pages are found by the
                # matching run, in short steps that do not hold this worker.
                **({"product_limit": 1, "time_limit_seconds": 90.0} if pair else {}),
            )
            session.commit()
    except Exception:
        if pair:
            from app.services.listing_capture.autoconfig_schedule import (
                mark_pair_continuation_interrupted,
            )

            mark_pair_continuation_interrupted(
                str(tenant_id),
                int(customer_id),
                str(site_key),
                task_id=task_id,
                attempt_id=attempt_id,
            )
        raise
    if pair:
        from app.services.listing_capture.autoconfig_schedule import (
            mark_pair_continuation_finished,
            pair_owns_attempt,
            resume_pending_pair_activation,
        )

        if not pair_owns_attempt(
            str(tenant_id),
            int(customer_id),
            str(site_key),
            attempt_id=attempt_id,
            statuses=frozenset({"running"}),
        ):
            log.info(
                "listing capture autoconfigure skipped superseded pair attempt %s:%s",
                customer_id,
                site_key,
            )
            return {"skipped": True, "reason": "superseded_attempt", **report}
        _queue_pair_price_check(
            tenant_id=str(tenant_id),
            customer_id=int(customer_id),
            site_key=str(site_key),
            live=live,
            log=log,
            attempt_id=attempt_id,
        )
        if not pair_owns_attempt(
            str(tenant_id),
            int(customer_id),
            str(site_key),
            attempt_id=attempt_id,
            statuses=frozenset({"running"}),
        ):
            return {"skipped": True, "reason": "superseded_attempt", **report}
        finished = mark_pair_continuation_finished(
            str(tenant_id),
            int(customer_id),
            str(site_key),
            task_id=task_id,
            attempt_id=attempt_id,
        )
        if finished:
            resume_pending_pair_activation(str(tenant_id), int(customer_id), str(site_key))
    if scheduled_tenants:
        from app.services.listing_capture.match_schedule import START_TASK, TRIGGER_DAILY

        celery_app.send_task(
            START_TASK,
            kwargs={"tenant_ids": scheduled_tenants, "trigger": TRIGGER_DAILY},
            ignore_result=True,
        )
    log.info(
        "listing capture autoconfigure: configured=%s excluded=%s needs_pattern=%s not_polled=%s",
        len(report["configured"]),
        len(report["excluded"]),
        len(report["needs_pattern"]),
        {
            f"{s['tenant_id']}/{s['site_key']}": s["skipped_not_configured"]
            for s in (report.get("run") or {}).get("sites") or []
            if int(s.get("skipped_not_configured") or 0) > 0
        },
    )
    return {"skipped": False, **report}


def _queue_pair_price_check(
    *,
    tenant_id: str,
    customer_id: int,
    site_key: str,
    live: bool,
    log: Any,
    attempt_id: str | None = None,
    store: Any = None,
) -> dict[str, Any]:
    """Publish only this attempt's registered price-check chunks."""
    from kombu.exceptions import OperationalError

    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.autoconfig_schedule import (
        FETCH_NOW_TASK_NAME,
        accept_pair_poll_chunk,
        eligible_pair_listing_ids,
        read_pair_continuation,
        record_pair_poll_blocker,
        register_pair_poll_chunks,
        retire_pair_poll_plans,
    )

    pair = (tenant_id, customer_id, site_key)
    if not attempt_id:
        return {"status": "failed", "reason": "missing_attempt"}
    ownership = {"attempt_id": attempt_id, "store": store}

    def current_poll() -> dict[str, Any]:
        record = read_pair_continuation(*pair, store=store) or {}
        if record.get("attempt_id") != attempt_id:
            return {}
        return record.get("poll") or {}

    if not live:
        record_pair_poll_blocker(*pair, **ownership, reason="live_fetch_not_enabled")
        return current_poll()
    try:
        with SessionLocal() as session:
            eligible = eligible_pair_listing_ids(
                session, tenant_id=tenant_id, customer_id=customer_id, site_key=site_key,
            )
            session.rollback()
    except Exception:
        log.exception("listing capture: could not read listings for a pair price check")
        record_pair_poll_blocker(*pair, **ownership, reason="listing_read_failed")
        return current_poll()
    if eligible is None:
        record_pair_poll_blocker(*pair, **ownership, reason="reader_not_configured")
        return current_poll()

    if not register_pair_poll_chunks(*pair, **ownership, eligible_ids=eligible):
        record_pair_poll_blocker(
            *pair, **ownership, reason="registration_failed", eligible_ids=eligible,
        )
        return current_poll()

    for batch in current_poll().get("batches") or []:
        chunk_id = batch["chunk_id"]
        record = read_pair_continuation(*pair, store=store) or {}
        if record.get("attempt_id") != attempt_id or record.get("status") != "running":
            break
        if not any(
            row.get("chunk_id") == chunk_id and row.get("status") == "planned"
            for row in (record.get("poll") or {}).get("batches") or []
        ):
            break
        try:
            celery_app.send_task(
                FETCH_NOW_TASK_NAME,
                args=[batch["listing_ids"]],
                kwargs={
                    "tenant_id": tenant_id,
                    "customer_id": customer_id,
                    "site_key": site_key,
                    "attempt_id": attempt_id,
                    "chunk_id": chunk_id,
                },
                ignore_result=True,
            )
        except Exception as exc:
            log.exception("listing capture: could not queue a pair price check after autoconfigure")
            reason = "publication_unknown" if isinstance(
                exc, (OperationalError, ConnectionError, TimeoutError, OSError)
            ) else "enqueue_failed"
            retire_pair_poll_plans(*pair, **ownership, reason=reason)
            break
        if not accept_pair_poll_chunk(*pair, **ownership, chunk_id=chunk_id):
            retire_pair_poll_plans(*pair, **ownership, reason="publication_unknown")
            break
    if any(row.get("status") == "planned" for row in current_poll().get("batches") or []):
        retire_pair_poll_plans(*pair, **ownership, reason="publication_unknown")
    return current_poll()


@celery_app.task(name="listing_capture.discovery_preview")
def listing_capture_discovery_preview_task(tenant_id: str, preview_id: str, request: dict) -> dict:
    """On-demand Discovery V2 preview. Writes nothing to the database.

    The session runs ``SET TRANSACTION READ ONLY`` first and is rolled back at the end; only Redis
    (the plan, the caches and the site pause records) is written. There is no beat entry: a
    preview only ever starts from a steward's request. The ``wd:running`` lock is always released.
    Restart the worker after deploying this task.
    """
    import logging

    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.observation import POLL_RUN_TIME_LIMIT_SECONDS
    from app.services.listing_capture.site_fetch import FetchPolicy
    from app.services.listing_capture.web_discovery import preview as web_preview
    from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache, SearchCache
    from app.services.listing_capture.web_discovery.pages import make_page_finder
    from app.services.listing_capture.web_discovery.polite import PoliteGetter, dns_resolve

    log = logging.getLogger(__name__)
    try:
        store = web_preview.default_plan_store()
    except web_preview.StoreUnavailable:
        log.warning("discovery preview %s: plan store unavailable", preview_id)
        return {"status": web_preview.STATUS_FAILED, "error": "store_unavailable"}
    try:
        if not _listing_live_fetch_enabled():
            web_preview.mark_failed(store, tenant_id, preview_id, "live_fetch_off")
            return {"status": web_preview.STATUS_FAILED, "error": "live_fetch_off"}
        log.info("discovery preview %s started", preview_id)
        getter = PoliteGetter(
            FetchPolicy(time_limit_seconds=POLL_RUN_TIME_LIMIT_SECONDS),
            HttpCache(),
            RobotsCache(),
            resolve=dns_resolve,
        )
        search_cache = SearchCache()
        with SessionLocal() as session:
            try:
                plan = web_preview.run_preview(
                    session,
                    tenant_id=tenant_id,
                    preview_id=preview_id,
                    request=request,
                    getter=getter,
                    resolve=dns_resolve,
                    plan_store=store,
                    search_factory=lambda settings: web_preview.default_search_fn(
                        settings, getter, search_cache
                    ),
                    find_pages=make_page_finder(),
                )
            finally:
                session.rollback()
        log.info("discovery preview %s finished status=%s", preview_id, plan.get("status"))
        return {"status": plan.get("status"), "error": plan.get("error")}
    except Exception as exc:  # noqa: BLE001 - the plan records the class name, never the message
        log.exception("discovery preview %s failed", preview_id)
        try:
            web_preview.mark_failed(store, tenant_id, preview_id, type(exc).__name__)
        except Exception:  # noqa: BLE001
            log.warning("discovery preview %s: could not record the failure", preview_id)
        return {"status": web_preview.STATUS_FAILED, "error": type(exc).__name__}
    finally:
        store.release(tenant_id, preview_id)


@celery_app.task(name="listing_capture.competition_preview")
def listing_capture_competition_preview_task(tenant_id: str, preview_id: str) -> dict:
    """On-demand competitor preview. Writes no competitor rows and has no beat entry.

    Live fetch stays off unless ``CIP_LISTING_LIVE_FETCH`` is set, same as discovery
    preview. The session is read only and rolled back. Plans use a competition key,
    so a shop discovery plan is left alone. Restart the worker after deploying this task.
    """
    import logging

    from sqlalchemy import text

    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.observation import POLL_RUN_TIME_LIMIT_SECONDS
    from app.services.listing_capture.site_fetch import FetchPolicy
    from app.services.listing_capture.web_discovery import preview as web_preview
    from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache, SearchCache
    from app.services.listing_capture.web_discovery.competition_preview import (
        StoreUnavailable,
        default_plan_store,
        record_preview_failure,
        run_for_session,
    )
    from app.services.listing_capture.web_discovery.polite import PoliteGetter, dns_resolve
    from app.services.listing_capture.web_discovery.settings import settings_from_values
    from app.services.tenant_settings import list_settings

    log = logging.getLogger(__name__)
    if not _listing_live_fetch_enabled():
        try:
            record_preview_failure(default_plan_store(), tenant_id, preview_id, "live_fetch_off")
        except Exception:  # noqa: BLE001 - a missing store still reports the flag
            log.warning("competition preview %s: could not record live_fetch_off", preview_id)
        return {"status": "failed", "error": "live_fetch_off"}
    try:
        store = default_plan_store()
    except StoreUnavailable:
        log.warning("competition preview %s: plan store unavailable", preview_id)
        return {"status": "failed", "error": "store_unavailable"}
    try:
        log.info("competition preview %s started", preview_id)
        started = store.load(tenant_id, preview_id)
        running = (
            started
            if isinstance(started, dict)
            else {"preview_id": preview_id, "candidates": []}
        )
        running["status"] = "running"
        running["error"] = None
        running.setdefault("started_at", None)
        if not running.get("started_at"):
            from datetime import UTC, datetime

            running["started_at"] = datetime.now(UTC).isoformat()
        running["progress"] = {"done": 0, "total": 0, "phase": "starting"}
        store.save(tenant_id, preview_id, running)

        def on_progress(done: int, total: int, phase: str) -> None:
            try:
                current = store.load(tenant_id, preview_id)
                plan_now = current if isinstance(current, dict) else dict(running)
                plan_now["status"] = "running"
                plan_now["progress"] = {"done": int(done), "total": int(total), "phase": phase}
                store.save(tenant_id, preview_id, plan_now)
            except Exception:  # noqa: BLE001 - progress is display only
                log.warning("competition preview %s: could not save progress", preview_id)

        getter = PoliteGetter(
            FetchPolicy(time_limit_seconds=POLL_RUN_TIME_LIMIT_SECONDS),
            HttpCache(),
            RobotsCache(),
            resolve=dns_resolve,
        )
        with SessionLocal() as session:
            try:
                session.execute(text("SET TRANSACTION READ ONLY"))
                discovery_settings = settings_from_values(list_settings(session, tenant_id))
                search = web_preview.default_search_fn(discovery_settings, getter, SearchCache())
                plan = run_for_session(
                    session,
                    tenant_id=tenant_id,
                    search=search,
                    getter=getter,
                    on_progress=on_progress,
                )
                try:
                    latest = store.load(tenant_id, preview_id)
                except Exception:  # noqa: BLE001 - the finished plan still saves below
                    latest = None
                    log.warning("competition preview %s: could not read the last progress", preview_id)
                latest_progress = (
                    latest.get("progress")
                    if isinstance(latest, dict) and isinstance(latest.get("progress"), dict)
                    else {}
                )
                plan["started_at"] = running.get("started_at")
                plan["progress"] = {
                    "done": int(latest_progress.get("done") or 0),
                    "total": int(latest_progress.get("total") or 0),
                    "phase": "done",
                }
            finally:
                session.rollback()
        store.save(tenant_id, preview_id, plan)
        try:
            # Start already points the queue at this preview. A later preview must not be
            # replaced when this older run finishes.
            if store.latest(tenant_id) in (None, preview_id):
                store.remember(tenant_id, preview_id)
        except Exception:  # noqa: BLE001 - the plan is already stored
            log.warning("competition preview %s: could not remember the preview", preview_id)
        log.info("competition preview %s finished status=%s", preview_id, plan.get("status"))
        return {"status": plan.get("status"), "error": plan.get("error")}
    except Exception as exc:  # noqa: BLE001 - the plan records the class name, never the message
        log.exception("competition preview %s failed", preview_id)
        try:
            record_preview_failure(store, tenant_id, preview_id, type(exc).__name__)
        except Exception:  # noqa: BLE001
            log.warning("competition preview %s: could not record the failure", preview_id)
        return {"status": "failed", "error": type(exc).__name__}
    finally:
        store.release(tenant_id, preview_id)


@celery_app.task(name="listing_capture.poll_listings")
def listing_capture_poll_listings_task(run: dict | None = None) -> dict:
    """Beat task: one small batch per invocation, then the next batch is queued.

    A full poll used to hold the solo worker for minutes. Each task now fetches
    about five listings and enqueues the rest, so an import waiting on this
    worker sits behind at most the batch already running. Back-off, pause,
    stopped_reason and duration are summed into one run record, logged once
    when the run finishes.
    """
    import logging

    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.observation import POLL_RUN_TIME_LIMIT_SECONDS, default_http_get
    from app.services.listing_capture.registry import (
        LISTING_POLL_BATCH_SIZE,
        finish_listing_poll_run,
        fresh_listing_poll_run,
        merge_listing_poll_batch,
        poll_active_listings,
        scheduler_should_run,
    )
    from app.worker.celery_queues import dev_beat_disabled

    log = logging.getLogger(__name__)
    continuing = run is not None
    if not continuing and dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}

    with SessionLocal() as session:
        gate: dict = {}
        if not continuing:
            gate = scheduler_should_run(session)
            if not gate["should_run"]:
                return {"skipped": True, "reason": "schedule_disabled_or_empty", **gate}
            if not _listing_live_fetch_enabled():
                return {"skipped": True, "reason": "live_fetch_not_enabled", **gate}
            run = fresh_listing_poll_run()

        assert run is not None
        spent = float(run.get("duration_seconds") or 0)
        remaining = POLL_RUN_TIME_LIMIT_SECONDS - spent
        if remaining <= 0:
            run = {**run, "stopped_reason": run.get("stopped_reason") or "time_limit"}
            record = finish_listing_poll_run(run, log)
            return {"skipped": False, **record, **gate} if gate else {"skipped": False, **record}

        batch = poll_active_listings(
            session,
            http_get=default_http_get,
            limit=LISTING_POLL_BATCH_SIZE,
            exclude_ids=list(run.get("visited_ids") or []),
            time_limit_seconds=remaining,
            log_result=False,
        )
        run = merge_listing_poll_batch(run, batch)
        session.commit()

        traversed = batch.get("traversed_ids")
        page_ids = traversed if isinstance(traversed, list) else (batch.get("considered_ids") or [])
        page_full = len(page_ids) >= LISTING_POLL_BATCH_SIZE
        if not run.get("stopped_reason") and page_full:
            listing_capture_poll_listings_task.apply_async(kwargs={"run": run})
            return {"continued": True, "polled": run["polled"], "duration_seconds": run["duration_seconds"]}

        record = finish_listing_poll_run(run, log)
        if gate:
            return {"skipped": False, **record, **gate}
        return {"skipped": False, **record}


@celery_app.task(name="listing_capture.start_matching")
def listing_capture_start_matching_task(
    trigger: str,
    customer_ids: list[int] | None = None,
    tenant_ids: list[str] | None = None,
    database: str | None = None,
) -> dict:
    """Start one matching run for each site of these customers. See ``match_schedule``."""
    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.match_schedule import start_matching

    with SessionLocal() as session:
        own = session.get_bind().url.database
        if database is not None and database != own:
            return {"skipped": True, "reason": "other_database"}
        started = start_matching(
            session,
            customer_ids=customer_ids or (),
            tenant_ids=tenant_ids or (),
            trigger=trigger,
        )
        session.rollback()
    return {"skipped": False, "trigger": trigger, "runs": started}


@celery_app.task(name="listing_capture.match_listings")
def listing_capture_match_listings_task(
    tenant_id: str, customer_id: int, site_key: str, attempt_id: str, step: int
) -> dict:
    """One short step of a matching run. It queues the next step itself."""
    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.match_schedule import run_step

    with SessionLocal() as session:
        return run_step(
            session,
            tenant_id=tenant_id,
            customer_id=int(customer_id),
            site_key=site_key,
            attempt_id=attempt_id,
            step=int(step),
            live=_listing_live_fetch_enabled(),
        )


@celery_app.task(name="listing_capture.resume_matching")
def listing_capture_resume_matching_task() -> dict:
    """Beat task: continue matching runs that waited for a paused site or lost their worker."""
    from app.services.listing_capture.match_schedule import resume_matching

    return {"resumed": resume_matching()}


@celery_app.task(name="listing_capture.fetch_now")
def listing_capture_fetch_now_task(
    listing_ids: list[int],
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
    attempt_id: str | None = None,
    chunk_id: str | None = None,
) -> dict:
    """Fetch now: poll exactly these listings, whatever their stock-scope tier."""
    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.observation import default_http_get
    from app.services.listing_capture.registry import poll_active_listings

    tenant = str(tenant_id).strip() if tenant_id is not None else ""
    site = str(site_key).strip().lower() if site_key is not None else ""
    supplied = (
        tenant_id is not None or customer_id is not None or site_key is not None
        or attempt_id is not None or chunk_id is not None
    )
    complete = bool(tenant and site and attempt_id and chunk_id) and (
        isinstance(customer_id, int) and not isinstance(customer_id, bool) and customer_id > 0
    )
    if supplied and not complete:
        return {"skipped": True, "reason": "incomplete_scope"}
    if complete:
        if (
            not isinstance(listing_ids, list)
            or not 0 < len(listing_ids) <= 50
            or any(type(item) is not int or item <= 0 for item in listing_ids)
            or len(set(listing_ids)) != len(listing_ids)
        ):
            return {"skipped": True, "reason": "invalid_chunk_ids"}
        ids = list(listing_ids)
        from app.services.listing_capture.autoconfig_schedule import (
            claim_pair_poll_chunk,
            read_pair_continuation,
        )

        current = read_pair_continuation(tenant, customer_id, site) or {}
        if current.get("attempt_id") != attempt_id:
            return {"skipped": True, "reason": "stale_attempt"}
        if not claim_pair_poll_chunk(
            tenant,
            int(customer_id),
            site,
            attempt_id=attempt_id,
            chunk_id=chunk_id,
            listing_ids=ids,
        ):
            return {"skipped": True, "reason": "duplicate_or_stale_chunk"}
    else:
        ids = [int(i) for i in listing_ids or []][:50]
    if not _listing_live_fetch_enabled():
        if complete and attempt_id:
            from app.services.listing_capture.autoconfig_schedule import record_pair_poll_chunk

            record_pair_poll_chunk(
                tenant,
                int(customer_id),
                site,
                attempt_id=attempt_id,
                chunk_id=chunk_id,
                listing_ids=ids,
                result={"blocked": True, "reason": "live_fetch_not_enabled"},
            )
        return {"skipped": True, "reason": "live_fetch_not_enabled"}
    if not ids:
        return {"skipped": True, "reason": "no_listings"}
    try:
        with SessionLocal() as session:
            poll_kwargs: dict[str, Any] = {"http_get": default_http_get, "listing_ids": ids}
            if complete:
                poll_kwargs.update(
                    tenant_id=tenant,
                    customer_id=int(customer_id),
                    site_key=site,
                )
            result = poll_active_listings(session, **poll_kwargs)
            session.commit()
    except Exception:
        if complete and attempt_id:
            from app.services.listing_capture.autoconfig_schedule import record_pair_poll_chunk

            record_pair_poll_chunk(
                tenant,
                int(customer_id),
                site,
                attempt_id=attempt_id,
                chunk_id=chunk_id,
                listing_ids=ids,
                result={"polled": 0, "failed": 0, "considered_ids": [], "lost": True},
            )
        raise
    if complete and attempt_id:
        from app.services.listing_capture.autoconfig_schedule import record_pair_poll_chunk, resume_pending_pair_activation

        recorded = record_pair_poll_chunk(
            tenant,
            int(customer_id),
            site,
            attempt_id=attempt_id,
            chunk_id=chunk_id,
            listing_ids=ids,
            result=result,
        )
        if not recorded:
            logging.getLogger(__name__).warning(
                "listing capture: committed chunk %s but could not acknowledge its continuation",
                chunk_id,
            )
            return {"skipped": False, **result, "continuation_recorded": False}
        resume_pending_pair_activation(tenant, int(customer_id), site)
    return {"skipped": False, **result}


@celery_app.task(name="listing_capture.clear_expired_snapshots")
def listing_capture_clear_expired_snapshots_task() -> dict:
    """Beat task (daily): clear raw page snapshots older than 90 days (payload only, rows kept)."""
    from app.db.session_sync import SessionLocal
    from app.services.listing_capture.snapshot_retention import clear_expired_snapshots
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}

    with SessionLocal() as session:
        result = clear_expired_snapshots(session)
        session.commit()
        return {"skipped": False, **result}


@celery_app.task(name="cpor.fetch_daily_fx_rate")
def cpor_fetch_daily_fx_rate_task() -> dict:
    """Beat/lifespan task: persist today's USDZAR quote. Never raises to the worker."""
    from app.services.cpor.fx_rate_poller import fetch_daily_fx_rate_safe
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}
    return fetch_daily_fx_rate_safe(reason="beat")


@celery_app.task(name="cpor.close_ended_windows_for_review")
def cpor_close_ended_windows_for_review_task() -> dict:
    """Beat task (daily): reconcile active sell-through promotions whose window ended; end them."""
    from app.db.session_sync import SessionLocal
    from app.services.cpor.close_for_review import close_due_cases
    from app.worker.celery_queues import dev_beat_disabled

    if dev_beat_disabled():
        return {"skipped": True, "reason": "dev_beat_disabled"}
    with SessionLocal() as session:
        return {"skipped": False, **close_due_cases(session)}


@celery_app.task(name="imports.flush_deferred_dsi_post_validate_auto_apply")
def flush_deferred_dsi_post_validate_auto_apply_task(job_id: int) -> dict:
    """Batch-queue task: enqueue deferred historical auto-apply when steward is idle."""
    from app.services.imports.dsi_post_validate_auto_apply import (
        run_flush_deferred_dsi_post_validate_auto_apply_sync,
    )

    return run_flush_deferred_dsi_post_validate_auto_apply_sync(job_id)
