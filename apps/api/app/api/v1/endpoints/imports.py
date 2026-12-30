import asyncio
import hashlib
import json
import logging
import threading
import uuid
from datetime import date
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_db
from app.core.config import get_settings
from app.core.dev_celery_logging import DEV_CELERY_LOGGER
from app.core.security import Role, get_current_user, get_optional_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user, where_tenant
from app.db.session_sync import SessionLocal
from app.ingestion.pipeline import process_import_job_sync
from app.services.platform_audit import actor_label_for
from app.services.steward_audit import record_steward_audit_sync
from app.services.imports.cst_mapping_candidates import (
    CstCandidateOpError,
    cst_mapping_state_dict,
    ignore_cst_candidate_sync,
    list_cst_mapping_candidates_sync,
    resolve_cst_candidate_sync,
    restore_cst_candidate_sync,
)
from app.services.imports.dsi_mapping_workflow import (
    dsi_mapping_gate_errors,
    dsi_mapping_state_dict,
    infer_dsi_job_sync,
    merge_dsi_mapping_memory,
    sanitize_dsi_field_mapping,
)
from app.services.imports.import_dispatch import enqueue_import_worker_task
from app.services.imports.shipment_field_mapping import (
    infer_shipment_import_job_sync,
    merge_shipment_mapping_memory,
    remember_selected_sheets,
    sanitize_shipment_field_mapping,
    shipment_mapping_gate_errors,
    shipment_mapping_state_dict,
)
from app.models.historical_lineup import HistoricalLineupImportHeader, HistoricalLineupImportLine
from app.models.ingestion import ImportJob, ImportRowResult, ImportTemplate, RawFileMetadata, SourceDefinition
from app.services.imports.steward_queue import DEFAULT_ITEM_LIMIT, MAX_ITEM_LIMIT, steward_failure_queue
from app.services.imports.stewardship_summary import stewardship_summary
from app.storage.local import get_storage_backend
from app.services.imports.import_background_slots import (
    SLOT_CST_BULK,
    SLOT_CST_RESOLUTION_PLAN,
    SLOT_MAIN,
    clear_task_slot_on_job,
    set_task_slot_on_job,
)
from app.services.imports.import_job_background_metadata import ACTIVE_CELERY_STATES, read_main_celery_state
from app.services.imports.import_job_bulk_delete import (
    MAX_JOBS,
    bulk_delete_import_jobs,
    normalize_job_ids,
    preview_import_job_bulk_delete,
)
from app.services.imports.import_job_archive import preview_import_job_archive, set_import_jobs_archived
from app.services.imports.db_transient_retry import is_readonly_db_error
from app.services.imports.template_definitions import product_master_sample_csv
from app.utils.json_safe import to_jsonable
from app.worker.celery_app import celery_app

router = APIRouter()
logger = logging.getLogger(__name__)


def _open_import_job_session():
    """Open the process sync session used by import-job retry writes."""
    return SessionLocal()

# N-0086 role gates (reads stay sign-in only; the router already requires sign-in).
# Steward writes: resolve / map / ignore candidates, bulk steward actions, resolution plans and the
# DSI / CST / shipment pipeline steps. Admin always passes require_roles.
_STEWARD_WRITE = [Depends(require_roles(Role.ADMIN, Role.STEWARD))]
# Upload / process / cancel / retry: viewers never; planners only on the job templates they own
# (checked per job by require_import_template_role); stewards and admins on every template.
_IMPORT_RUNNER = [Depends(require_roles(Role.ADMIN, Role.STEWARD, Role.PLANNER))]
# CPOR uploads only stage rows; every CPOR write after that is gated again on the CPOR routers (N-0038).
PLANNER_UPLOAD_TEMPLATES = frozenset({"cpor_historical_cases", "cpor_payment_evidence"})
# Warren 11 Dec 2026: CPOR historical cases and payment evidence are Import Centre types, the only
# place to upload them. Rows stored before this change still say hidden / admin-only from when each had
# its own page; the listing treats them as visible to every signed-in role whatever the row says. The
# seed (template_definitions) now writes them visible, so CPOR jobs also count in the steward summary.
IMPORT_CENTRE_CPOR_TEMPLATES = PLANNER_UPLOAD_TEMPLATES
# Lineup jobs are created by the commercial-planner routes; planners may cancel or retry them.
PLANNER_RUN_TEMPLATES = PLANNER_UPLOAD_TEMPLATES | frozenset(
    {"current_lineup", "unified_lineup", "bulk_lineup_backfill"}
)
_IMPORT_STEWARD_ROLES = frozenset({Role.ADMIN, Role.STEWARD})


def require_import_template_role(
    user: dict | None, template_slug: str | None, planner_templates: frozenset[str]
) -> None:
    """403 unless the user is steward/admin, or a planner acting on a template they own."""
    role = (user or {}).get("role")
    if role in _IMPORT_STEWARD_ROLES:
        return
    if role == Role.PLANNER and (template_slug or "").strip() in planner_templates:
        return
    raise HTTPException(status_code=403, detail="Insufficient role")


async def _async_import_job_with_source(db: AsyncSession, job_id: int) -> ImportJob | None:
    """Load ``ImportJob`` with ``source`` + ``import_template`` eager (avoids lazy IO under ``AsyncSession``)."""
    return await db.scalar(
        select(ImportJob)
        .options(joinedload(ImportJob.source).joinedload(SourceDefinition.import_template))
        .where(ImportJob.id == job_id)
    )


def _wants_inline_import_processing(run_sync_raw: str) -> bool:
    """Parse the multipart ``run_sync`` form value into a boolean.

    Returns True when processing should run inline in the API process.
    Returns False when the caller wants deferred/async processing.
    """
    s0 = str(run_sync_raw).strip()
    if len(s0) >= 2 and s0[0] == s0[-1] and s0[0] in "'\"":
        s0 = s0[1:-1].strip()
    s = s0.lower()
    if s in ("0", "false", "no", "off", "n"):
        return False
    if s in ("1", "true", "yes", "on", "y"):
        return True
    return True


def _enqueue_import_worker_task(
    job_id: int,
    *,
    task_name: str,
    log_label: str,
    in_process_thread_name: str,
    sync_work: Callable[[Session, int], Any],
) -> tuple[bool, str | None]:
    """Delegate to the shared dispatch helper (see ``import_dispatch.enqueue_import_worker_task``)."""
    return enqueue_import_worker_task(
        job_id,
        task_name=task_name,
        log_label=log_label,
        in_process_thread_name=in_process_thread_name,
        sync_work=sync_work,
    )


def _enqueue_import_pipeline_job(job_id: int, *, log_label: str, in_process_thread_name: str) -> tuple[bool, str | None]:
    """Enqueue full import pipeline (``imports.process_job``) — validate/apply processing."""
    return _enqueue_import_worker_task(
        job_id,
        task_name="imports.process_job",
        log_label=log_label,
        in_process_thread_name=in_process_thread_name,
        sync_work=process_import_job_sync,
    )


def _maybe_autostart_shipment_validate(job: ImportJob) -> None:
    """Start validation when the saved mapping covers these headers and sheets are already chosen."""
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    if not meta.get("shipment_mapping_auto"):
        return
    available = meta.get("available_sheets") if isinstance(meta.get("available_sheets"), list) else []
    if not meta.get("sheet_selection_confirmed") and len(available) > 1:
        return
    claim_import_pipeline_dispatch(int(job.id), import_mode="validate")
    dispatched, task_id = _enqueue_import_pipeline_job(
        int(job.id),
        log_label="Shipment validate",
        in_process_thread_name=f"shipment-validate-{job.id}",
    )
    if dispatched and task_id:
        with SessionLocal() as meta_db:
            j_meta = meta_db.get(ImportJob, int(job.id))
            if j_meta is not None:
                set_task_slot_on_job(j_meta, SLOT_MAIN, task_id=task_id)
                meta_db.commit()


from app.services.imports.import_pipeline_dispatch_claim import (
    claim_import_pipeline_dispatch,
    raise_if_import_pipeline_busy as _raise_if_import_pipeline_busy,
)


def _prepare_dsi_pipeline_dispatch(job_id: int) -> None:
    """Mark job running and atomically claim pipeline dispatch before broker enqueue."""
    claim_import_pipeline_dispatch(job_id, import_mode="validate")


def _dispatch_dsi_apply(job_id: int) -> tuple[bool, str | None]:
    """Publish ``imports.dsi_apply`` to the broker; mirror the shipment apply dispatch semantics.

    Returns ``(dispatched, task_id)``. ``dispatched`` is ``True`` when apply should be treated as
    async (broker accepted, or a dev in-process thread started). On broker failure with no dev
    thread it runs the apply inline (``False``) so the operation still completes. DSI validate is
    already async; this brings apply to parity without the enqueue-helper dedup (parked in BACKLOG).
    """
    import uuid

    from app.services.imports.dsi_apply_sync import run_dsi_apply_sync
    from app.services.task_run_ledger import (
        ENTITY_IMPORT_JOB,
        TRANSPORT_BROKER,
        TRANSPORT_INLINE_SYNC,
        TRANSPORT_IN_PROCESS_THREAD,
        create_queued_task_run,
        run_inline_with_ledger,
        spawn_in_process_thread_with_ledger,
    )

    settings = get_settings()
    task_name = "imports.dsi_apply"
    try:
        result = celery_app.send_task(task_name, args=[job_id], ignore_result=True)
        task_run_id = str(result.id)
        create_queued_task_run(
            task_run_id=task_run_id,
            task_name=task_name,
            entity_type=ENTITY_IMPORT_JOB,
            entity_id=job_id,
            transport=TRANSPORT_BROKER,
        )
        return True, result.id
    except Exception:
        logger.exception("DSI apply: Celery enqueue failed job_id=%s", job_id)
        if settings.cip_dev_celery_dispatch == "in_process_thread":
            task_run_id = f"thread-{uuid.uuid4().hex}"
            create_queued_task_run(
                task_run_id=task_run_id,
                task_name=task_name,
                entity_type=ENTITY_IMPORT_JOB,
                entity_id=job_id,
                transport=TRANSPORT_IN_PROCESS_THREAD,
            )

            def _in_process() -> None:
                try:
                    run_dsi_apply_sync(job_id)
                except Exception:
                    logger.exception(
                        "DSI apply: in-process thread failed job_id=%s "
                        "(CIP_DEV_CELERY_DISPATCH=in_process_thread after broker failure)",
                        job_id,
                    )
                    raise

            DEV_CELERY_LOGGER.warning(
                "ENQUEUE: DSI apply job_id=%s — in-process thread after broker failure (DEV ONLY).",
                job_id,
            )
            spawn_in_process_thread_with_ledger(
                task_run_id=task_run_id,
                thread_name=f"dsi-apply-{job_id}",
                target=_in_process,
            )
            return True, None

        task_run_id = f"inline-{uuid.uuid4().hex}"
        create_queued_task_run(
            task_run_id=task_run_id,
            task_name=task_name,
            entity_type=ENTITY_IMPORT_JOB,
            entity_id=job_id,
            transport=TRANSPORT_INLINE_SYNC,
        )
        run_inline_with_ledger(task_run_id, lambda: run_dsi_apply_sync(job_id))
        return False, None


def _persist_pipeline_celery_task_id(job_id: int, task_id: str | None) -> None:
    if not task_id:
        return
    with SessionLocal() as meta_db:
        j_meta = meta_db.get(ImportJob, job_id)
        if j_meta is None:
            return
        set_task_slot_on_job(j_meta, SLOT_MAIN, task_id=task_id)
        meta_db.commit()


# Generic wizard must not store a file for these. Dedicated lineup flows keep their own slugs.
STUB_IMPORT_REDIRECTS: dict[str, dict[str, str]] = {
    "customer_channel_mapping": {
        "message": "Customer and channel mapping is not an import. Set the channel on the customer master.",
        "href": "/admin/customers",
    },
    "customer_inventory_sales": {
        "message": "Customer stock and sales files use the retailer sell-through import.",
        "href": "/admin/imports?template=customer_sell_through",
    },
    "pricing_support": {
        "message": "List and net prices are recorded on Recorded prices. This import does not apply them.",
        "href": "/pricing",
    },
    "lineup_plan": {
        "message": "Lineup files use the lineup import on Import Center, not this template.",
        "href": "/admin/imports?unified=1",
    },
    "promotion_plan": {
        "message": "Promotion plans are promotion cases. This template does not apply.",
        "href": "/commercial-planner/cpor-cases",
    },
    "cpor_claim_evidence": {
        "message": "Claim evidence is uploaded on the case settlement desk.",
        "href": "/commercial-planner/cpor-cases",
    },
}


class ImportJobBulkIdsBody(BaseModel):
    job_ids: list[int] = Field(default_factory=list, max_length=200)


class ImportJobBulkDeleteConfirmBody(ImportJobBulkIdsBody):
    delete_semantic_artifacts: bool = False


class ImportJobBulkArchiveBody(ImportJobBulkIdsBody):
    # True archives, False unarchives (N-0113).
    archive: bool = True


def _template_visible_to_non_admin():
    """SQL filter: templates a non-admin may list (open ones, plus the CPOR Import Centre types)."""
    return or_(
        and_(ImportTemplate.hidden.is_(False), ImportTemplate.admin_only.is_(False)),
        ImportTemplate.slug.in_(sorted(IMPORT_CENTRE_CPOR_TEMPLATES)),
    )


def _template_to_api(t: ImportTemplate) -> dict[str, Any]:
    ec = t.expected_columns or {}
    required: list[str] = []
    optional: list[str] = []
    for key, meta in ec.items():
        if isinstance(meta, dict) and meta.get("required"):
            required.append(key)
        else:
            optional.append(key)
    return {
        "id": t.id,
        "slug": t.slug,
        "display_name": t.display_name,
        "description": t.description,
        "enabled": t.enabled,
        "hidden": False if t.slug in IMPORT_CENTRE_CPOR_TEMPLATES else t.hidden,
        "admin_only": False if t.slug in IMPORT_CENTRE_CPOR_TEMPLATES else t.admin_only,
        "requires_provider": t.requires_provider,
        "pipeline_handler": t.pipeline_handler,
        "destructive_apply_requires_confirm": t.destructive_apply_requires_confirm,
        "accepted_file_types": t.accepted_file_types or [".csv", ".xlsx"],
        "expected_columns": ec,
        "required_fields": required,
        "optional_fields": optional,
        "pipeline_ready": t.pipeline_handler not in ("stub_noop",),
    }


@router.get("/templates")
async def list_import_templates(
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """First-class import types (product master, distributor inventory, …)."""
    admin = user["role"] == Role.ADMIN
    stmt = select(ImportTemplate).where(ImportTemplate.enabled.is_(True)).order_by(ImportTemplate.slug)
    if not admin:
        stmt = stmt.where(_template_visible_to_non_admin())
    res = await db.execute(stmt)
    rows = res.scalars().all()
    return [_template_to_api(t) for t in rows]


@router.get("/templates/{slug}")
async def get_import_template(
    slug: str,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    admin = user["role"] == Role.ADMIN
    t = await db.scalar(select(ImportTemplate).where(ImportTemplate.slug == slug))
    if not t or not t.enabled:
        raise HTTPException(status_code=404, detail="Template not found")
    if (t.hidden or t.admin_only) and not admin and t.slug not in IMPORT_CENTRE_CPOR_TEMPLATES:
        raise HTTPException(status_code=404, detail="Template not found")
    return _template_to_api(t)


@router.get("/templates/{slug}/sample")
async def download_sample_template(slug: str):
    if slug != "product_master":
        raise HTTPException(status_code=404, detail="Sample not available for this template yet")
    body = product_master_sample_csv()
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{slug}_sample.csv"'},
    )


@router.get("/sources")
async def list_sources(
    db: AsyncSession = Depends(get_db),
    template_slug: str | None = Query(default=None, description="Filter feeds for this import template"),
    user: dict = Depends(get_current_user),
):
    """Provider / feed instances (dim on `import_template`)."""
    admin = user["role"] == Role.ADMIN
    stmt = (
        select(SourceDefinition)
        .options(joinedload(SourceDefinition.import_template))
        .join(ImportTemplate, SourceDefinition.import_template_id == ImportTemplate.id)
        .where(
            SourceDefinition.is_active.is_(True),
            SourceDefinition.is_hidden.is_(False),
            ImportTemplate.enabled.is_(True),
        )
    )
    if not admin:
        stmt = stmt.where(_template_visible_to_non_admin())
    # Admins: may still filter by template_slug; otherwise see feeds for hidden/admin templates too
    if template_slug:
        stmt = stmt.where(ImportTemplate.slug == template_slug.strip())
    res = await db.execute(stmt.order_by(SourceDefinition.code))
    rows = res.unique().scalars().all()
    return [
        {
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "source_kind": s.source_kind,
            "parser_module": s.parser_module,
            "is_active": s.is_active,
            "import_template_slug": s.import_template.slug if s.import_template else None,
        }
        for s in rows
    ]


@router.get("/jobs")
async def list_jobs(
    db: AsyncSession = Depends(get_db),
    include_archived: bool = Query(default=False, description="When true, include jobs with archived_at set."),
    limit: int = Query(default=50, ge=1, le=200, description="Max jobs returned (newest first)."),
    offset: int = Query(default=0, ge=0, description="Pagination offset."),
    user: dict | None = Depends(get_optional_current_user),
):
    """Lightweight job list — omits large JSONB blobs (inferred_schema, field_mapping, staged_metadata)."""
    filters = [] if include_archived else [ImportJob.archived_at.is_(None)]
    filters.append(where_tenant(ImportJob.tenant_id, user))

    count_stmt = select(func.count()).select_from(ImportJob)
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    list_cols = (
        ImportJob.id,
        ImportJob.source_id,
        ImportJob.template_slug,
        ImportJob.import_mode,
        ImportJob.status,
        ImportJob.stage,
        ImportJob.file_name,
        ImportJob.error_summary,
        ImportJob.archived_at,
        ImportJob.created_at,
    )
    stmt = select(*list_cols).order_by(ImportJob.id.desc()).limit(limit).offset(offset)
    if filters:
        stmt = stmt.where(*filters)

    rows = (await db.execute(stmt)).all()
    # N-0111 repair (D-0108): a sell-through or distributor job with rows not loaded says so.
    from app.services.imports.import_load_report import display_status, load_reports_async

    reports = await load_reports_async(db, [(r.id, r.template_slug) for r in rows])
    items = []
    for r in rows:
        rep = reports.get(int(r.id))
        items.append(
            {
                "id": r.id,
                "source_id": r.source_id,
                "template_slug": r.template_slug,
                "import_mode": r.import_mode,
                "status": r.status,
                "display_status": display_status(r.status, rep),
                "rows_read": rep["rows_read"] if rep else None,
                "rows_loaded": rep["rows_loaded"] if rep else None,
                "rows_not_loaded": (rep["rows_not_loaded"] + rep["rows_partly_loaded"]) if rep else None,
                "stage": r.stage,
                "file_name": r.file_name,
                "error_summary": r.error_summary,
                "archived_at": r.archived_at,
                "created_at": r.created_at,
            }
        )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


@router.get("/stewardship-summary")
async def get_stewardship_summary(
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
):
    """Headline grains for Data & Stewardship. Read-only; prints database identity in the payload."""
    return await stewardship_summary(db, user)


@router.get("/steward-queue")
async def get_steward_failure_queue(
    entity_type: str | None = None,
    limit: int = DEFAULT_ITEM_LIMIT,
    include_remembered: bool = False,
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
):
    """Cross-job needs_review candidates grouped by entity_type. Read-only; no resolver."""
    if limit < 1 or limit > MAX_ITEM_LIMIT:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_limit", "message": f"limit must be 1..{MAX_ITEM_LIMIT}"},
        )
    return await steward_failure_queue(
        db,
        user,
        entity_type=entity_type,
        limit=limit,
        include_remembered=include_remembered,
    )


@router.post("/jobs/bulk-delete-preview")
async def post_import_jobs_bulk_delete_preview(
    body: ImportJobBulkIdsBody,
    _user: dict = Depends(require_roles(Role.ADMIN)),
):
    """What deleting these jobs removes, restores and recomputes, per job (admin; writes nothing).

    N-0112: the preview runs the delete and rolls it back, so its counts are the delete's counts.
    Up to 200 job ids per call, from the grid selection or typed in by id.
    """
    if not normalize_job_ids(body.job_ids):
        raise HTTPException(
            status_code=400,
            detail={"error": "no_valid_job_ids", "message": "Provide at least one valid import job id."},
        )
    if len({j for j in body.job_ids if isinstance(j, int) and j > 0}) > MAX_JOBS:
        raise HTTPException(
            status_code=400,
            detail={"error": "too_many_job_ids", "message": f"Preview up to {MAX_JOBS} jobs at a time."},
        )
    with SessionLocal() as db:
        try:
            return preview_import_job_bulk_delete(db, body.job_ids)
        finally:
            db.rollback()


@router.post("/jobs/bulk-delete-confirm")
async def post_import_jobs_bulk_delete_confirm(
    body: ImportJobBulkDeleteConfirmBody,
    _user: dict = Depends(require_roles(Role.ADMIN)),
):
    """Delete import jobs, the data they loaded and their linked artifacts, all or nothing (admin only).

    N-0112: figures the jobs replaced come back; learned aliases stay unless
    ``delete_semantic_artifacts``; a ``platform_audit_event`` records the counts.
    """
    if not normalize_job_ids(body.job_ids):
        raise HTTPException(
            status_code=400,
            detail={"error": "no_valid_job_ids", "message": "Provide at least one valid import job id."},
        )
    if len({j for j in body.job_ids if isinstance(j, int) and j > 0}) > MAX_JOBS:
        raise HTTPException(
            status_code=400,
            detail={"error": "too_many_job_ids", "message": f"Delete up to {MAX_JOBS} jobs at a time."},
        )
    with SessionLocal() as db:
        try:
            out = bulk_delete_import_jobs(
                db,
                body.job_ids,
                delete_semantic_artifacts=body.delete_semantic_artifacts,
                user=_user,
            )
            out.pop("data", None)
            db.commit()
        except OperationalError as exc:
            db.rollback()
            if is_readonly_db_error(exc):
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "database_read_only",
                        "message": (
                            "Supabase rejected the delete (database is read-only). "
                            "In the Supabase dashboard open Disk settings, expand storage or "
                            "override read-only mode, then retry."
                        ),
                    },
                ) from exc
            raise
        except ValueError as exc:
            db.rollback()
            code = str(exc)
            if code == "not_all_jobs_found":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": code,
                        "message": "One or more job ids no longer exist; refresh the list and try again.",
                    },
                )
            raise HTTPException(status_code=400, detail={"error": code}) from exc
        except Exception:
            db.rollback()
            raise
    return out


def _check_archive_ids(job_ids: list[int]) -> None:
    if not normalize_job_ids(job_ids):
        raise HTTPException(
            status_code=400,
            detail={"error": "no_valid_job_ids", "message": "Provide at least one valid import job id."},
        )
    if len({j for j in job_ids if isinstance(j, int) and j > 0}) > MAX_JOBS:
        raise HTTPException(
            status_code=400,
            detail={"error": "too_many_job_ids", "message": f"Up to {MAX_JOBS} jobs at a time."},
        )


@router.post("/jobs/bulk-archive-preview")
async def post_import_jobs_bulk_archive_preview(
    body: ImportJobBulkArchiveBody,
    _user: dict = Depends(require_roles(Role.ADMIN)),
):
    """Each job with its status and whether archiving (or unarchiving) changes it (admin; writes nothing)."""
    _check_archive_ids(body.job_ids)
    with SessionLocal() as db:
        try:
            return preview_import_job_archive(db, body.job_ids, archive=body.archive)
        finally:
            db.rollback()


@router.post("/jobs/bulk-archive-confirm")
async def post_import_jobs_bulk_archive_confirm(
    body: ImportJobBulkArchiveBody,
    _user: dict = Depends(require_roles(Role.ADMIN)),
):
    """Archive (``archive: true``) or unarchive import jobs by id (admin only). Only ``archived_at``
    changes; a ``platform_audit_event`` records the ids (N-0113)."""
    _check_archive_ids(body.job_ids)
    with SessionLocal() as db:
        try:
            out = set_import_jobs_archived(db, body.job_ids, archive=body.archive, user=_user)
            db.commit()
        except ValueError as exc:
            db.rollback()
            code = str(exc)
            if code == "not_all_jobs_found":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": code,
                        "message": "One or more job ids do not exist; remove them and preview again.",
                    },
                )
            raise HTTPException(status_code=400, detail={"error": code}) from exc
        except Exception:
            db.rollback()
            raise
    return out


def _truthy_form(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _confirmed_year_form(value: str | None) -> int | None:
    """N-0111: the year the uploader confirmed for week numbers without a year (2000-2099)."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        year = int(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="cst_confirmed_year must be a year such as 2024") from exc
    if not 2000 <= year <= 2099:
        raise HTTPException(status_code=400, detail="cst_confirmed_year must be between 2000 and 2099")
    return year


@router.post("/jobs", dependencies=_IMPORT_RUNNER)
async def create_job(
    source_id: int = Form(...),
    file: UploadFile = File(...),
    run_sync: str = Form(default="true"),
    import_mode: str = Form(default=""),
    confirm_destructive: str = Form(default=""),
    mapping_override: str = Form(default=""),
    dsi_workflow_mode: str = Form(default="auto"),
    db: AsyncSession = Depends(get_db),
    user: dict | None = Depends(get_optional_current_user),
):
    run_inline = _wants_inline_import_processing(run_sync)
    source = await db.scalar(
        select(SourceDefinition)
        .options(joinedload(SourceDefinition.import_template))
        .where(SourceDefinition.id == source_id)
    )
    if not source or not source.is_active:
        raise HTTPException(status_code=400, detail="Unknown or inactive source_id")

    tpl = source.import_template
    if not tpl or not tpl.enabled:
        raise HTTPException(status_code=400, detail="Source has no active import template")
    redirect = STUB_IMPORT_REDIRECTS.get(tpl.slug)
    if redirect is not None:
        raise HTTPException(status_code=409, detail=redirect)
    if tpl.slug == CST_TEMPLATE_SLUG:
        # N-0111 (Warren 2026-10-16): a sell-through upload picks a reporting customer, not a source.
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Customer sell-through is uploaded for a reporting customer, not a source. "
                "Use Upload sell-through files on Import Center (POST /api/v1/imports/cst/batch-jobs).",
                "href": "/admin/imports?template=customer_sell_through",
            },
        )
    require_import_template_role(user, tpl.slug, PLANNER_UPLOAD_TEMPLATES)

    mode = (import_mode or "").strip().lower()
    if not mode:
        mode = "validate" if tpl.slug in (
            "product_master",
            "distributor_inventory",
            "inbound_shipments",
            "cpor_historical_cases",
            "cpor_payment_evidence",
        ) else "apply"
    if mode not in ("validate", "apply"):
        raise HTTPException(status_code=400, detail="import_mode must be validate or apply")

    if tpl.destructive_apply_requires_confirm and mode == "apply":
        ok = str(confirm_destructive).strip().lower() in ("1", "true", "yes", "on", "confirm")
        if not ok:
            raise HTTPException(
                status_code=400,
                detail="This import can overwrite catalog fields; pass confirm_destructive=true with import_mode=apply.",
            )

    raw_bytes = await file.read()
    storage = get_storage_backend()
    key = f"imports/{uuid.uuid4().hex}/{file.filename}"
    storage.save(key, raw_bytes, file.content_type)

    job = ImportJob(
        source_id=source_id,
        template_slug=tpl.slug,
        import_mode=mode,
        status="pending",
        stage="uploaded",
        file_name=file.filename or "upload",
        content_type=file.content_type,
        tenant_id=tenant_id_from_user(user),
    )
    db.add(job)
    await db.flush()

    if tpl.slug == "distributor_inventory":
        mode_explicit = (dsi_workflow_mode or "auto").strip().lower()
        if mode_explicit not in ("auto", "historical", "weekly"):
            mode_explicit = "auto"
        sm = dict(job.staged_metadata or {})
        sm["dsi_workflow_mode_explicit"] = mode_explicit
        job.staged_metadata = to_jsonable(sm)
        db.add(job)

    # Store column mapping override for historical_lineup before sync processing.
    # The service reads job.mapping_decisions and applies overrides during parsing.
    if mapping_override.strip() and tpl.slug == "historical_lineup":
        try:
            _override = json.loads(mapping_override)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="mapping_override must be valid JSON")
        if not isinstance(_override, dict):
            raise HTTPException(status_code=400, detail="mapping_override must be a JSON object")
        job.mapping_decisions = _override

    meta = RawFileMetadata(job_id=job.id, storage_key=key, byte_size=len(raw_bytes), checksum=None)
    db.add(meta)
    await db.commit()
    await db.refresh(job)

    # Product Master and DSI use constrained mapping workflows; never run legacy sync on create.
    effective_run_sync = run_inline and tpl.slug not in ("product_master", "distributor_inventory", "inbound_shipments")
    if effective_run_sync:
        with SessionLocal() as sync_db:
            process_import_job_sync(sync_db, job.id)
        await db.refresh(job)
    elif tpl.slug == "distributor_inventory":
        # Always infer inline — DSI infer is fast and the frontend has no polling for this step.
        # Celery dispatch for DSI infer was removed because the worker path was unreliable and
        # left jobs stuck at 'uploaded' with column mapping never loading.
        with SessionLocal() as sync_db:
            infer_dsi_job_sync(sync_db, job.id)
        await db.refresh(job)
    elif tpl.slug == "inbound_shipments":
        with SessionLocal() as sync_db:
            infer_shipment_import_job_sync(sync_db, job.id)
        await db.refresh(job)
        _maybe_autostart_shipment_validate(job)
        await db.refresh(job)

    return {"id": job.id, "status": job.status, "stage": job.stage, "template_slug": job.template_slug, "import_mode": job.import_mode}


@router.post("/jobs/{job_id}/dsi-file-exclusions", dependencies=_STEWARD_WRITE)
async def set_dsi_file_exclusions(
    job_id: int,
    body: dict[str, Any] = Body(...),
):
    """Exclude files from a multi-file DSI batch before re-validate (clears staging)."""
    from app.services.imports.dsi_batch import set_dsi_file_exclusions_sync

    excluded = body.get("excluded_filenames")
    if not isinstance(excluded, list):
        raise HTTPException(status_code=400, detail="excluded_filenames must be a list of filenames")
    excluded_keys = body.get("excluded_mapping_keys")
    with SessionLocal() as sync_db:
        try:
            job = set_dsi_file_exclusions_sync(
                sync_db,
                job_id,
                excluded_filenames=[str(x) for x in excluded],
                excluded_mapping_keys=(
                    [str(x) for x in excluded_keys] if isinstance(excluded_keys, list) else None
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sm = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
        return {
            "id": job.id,
            "stage": job.stage,
            "status": job.status,
            "dsi_excluded_files": sm.get("dsi_excluded_files") or [],
            "dsi_excluded_mapping_keys": sm.get("dsi_excluded_mapping_keys") or [],
        }


@router.post("/jobs/{job_id}/dsi-file-distributors", dependencies=_STEWARD_WRITE)
async def post_dsi_file_distributors(
    job_id: int,
    body: dict[str, Any] = Body(...),
):
    """Confirm or assign per-file distributor identity (banner/company stamp)."""
    from app.services.imports.dsi_file_distributor import (
        DSI_FILE_DISTRIBUTORS_KEY,
        confirm_dsi_file_distributor,
        file_distributors_all_confirmed,
    )

    filename = body.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        raise HTTPException(status_code=400, detail="filename is required")
    distributor_id = body.get("distributor_id")
    if distributor_id is not None:
        try:
            distributor_id = int(distributor_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="distributor_id must be an integer") from exc
    confirm = bool(body.get("confirm", True))
    clear = bool(body.get("clear", False))

    with SessionLocal() as sync_db:
        job = sync_db.get(ImportJob, job_id)
        if not job or job.template_slug != "distributor_inventory":
            raise HTTPException(status_code=404, detail="Job not found")
        try:
            stamps = confirm_dsi_file_distributor(
                sync_db,
                job,
                filename=filename.strip(),
                distributor_id=distributor_id,
                confirm=confirm,
                clear=clear,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sync_db.refresh(job)
        return {
            "id": job.id,
            DSI_FILE_DISTRIBUTORS_KEY: stamps,
            "dsi_file_distributors_all_confirmed": file_distributors_all_confirmed(job),
            **dsi_mapping_state_dict(job),
        }


@router.post("/jobs/{job_id}/dsi-file-snapshot-periods", dependencies=_STEWARD_WRITE)
async def post_dsi_file_snapshot_periods(
    job_id: int,
    body: dict[str, Any] = Body(...),
):
    """Confirm or override per-file inventory snapshot period (Application Date banner)."""
    from app.services.imports.dsi_file_snapshot import (
        DSI_FILE_SNAPSHOT_PERIODS_KEY,
        confirm_dsi_file_snapshot_period,
        file_snapshot_periods_all_confirmed,
    )

    confirm_all = bool(body.get("confirm_all_sniffed", False))
    filename = body.get("filename")
    if not confirm_all and (not isinstance(filename, str) or not filename.strip()):
        raise HTTPException(status_code=400, detail="filename is required (or confirm_all_sniffed)")
    confirm = bool(body.get("confirm", True))
    clear = bool(body.get("clear", False))
    resolved_date = body.get("resolved_date")

    with SessionLocal() as sync_db:
        job = sync_db.get(ImportJob, job_id)
        if not job or job.template_slug != "distributor_inventory":
            raise HTTPException(status_code=404, detail="Job not found")
        try:
            stamps = confirm_dsi_file_snapshot_period(
                sync_db,
                job,
                filename=(filename or "").strip(),
                confirm=confirm,
                clear=clear,
                resolved_date=resolved_date,
                confirm_all_sniffed=confirm_all,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sync_db.refresh(job)
        return {
            "id": job.id,
            DSI_FILE_SNAPSHOT_PERIODS_KEY: stamps,
            "dsi_file_snapshot_periods_all_confirmed": file_snapshot_periods_all_confirmed(job),
            **dsi_mapping_state_dict(job),
        }


@router.post("/jobs/{job_id}/dsi-header-row", dependencies=_STEWARD_WRITE)
async def post_dsi_header_row(
    job_id: int,
    body: dict[str, Any] = Body(...),
):
    """Say which row holds the column names (1-based, as shown in the sheet); re-read that file."""
    from app.services.imports.dsi_mapping_workflow import set_dsi_header_row_sync

    try:
        header_row = int(body.get("header_row"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="header_row must be a row number (1 or more)") from exc
    filename = body.get("filename")
    sheet_key = body.get("sheet_key")
    with SessionLocal() as sync_db:
        try:
            job = set_dsi_header_row_sync(
                sync_db,
                job_id,
                filename=filename if isinstance(filename, str) else None,
                sheet_key=sheet_key if isinstance(sheet_key, str) else None,
                header_row_number=header_row,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sync_db.refresh(job)
        return dsi_mapping_state_dict(job)


@router.get("/dsi/coverage")
async def get_dsi_coverage(
    source_id: int | None = Query(None),
    weeks: int = Query(12, ge=4, le=26),
):
    """Read-only DSI weekly coverage — missed sell-out / SOH weeks (FLAG only)."""
    from app.services.imports.dsi_coverage import compute_dsi_coverage

    with SessionLocal() as sync_db:
        return compute_dsi_coverage(sync_db, source_id=source_id, weeks=weeks)


@router.post("/dsi/batch-propose", dependencies=_STEWARD_WRITE)
async def dsi_batch_propose(
    files: list[UploadFile] = File(...),
):
    """Preview DSI batch groups (no DB writes).

    All DSI-capable files form one ``dsi_capable`` group (exact header equality not required).
    Unmappable files are listed separately and will not become jobs.
    """
    from app.services.imports.dsi_batch import (
        DSI_CAPABLE_GROUP_SIGNATURE,
        batch_groups_preview_to_dict,
        propose_dsi_batch_groups,
    )

    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    payload: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        payload.append((f.filename or "upload", raw))
    groups = propose_dsi_batch_groups(payload)
    job_groups = [g for g in groups if g.signature == DSI_CAPABLE_GROUP_SIGNATURE]
    return {
        "group_count": len(job_groups),
        "file_count": len(payload),
        "groups": batch_groups_preview_to_dict(groups),
    }


@router.post("/dsi/batch-jobs", dependencies=_STEWARD_WRITE)
async def dsi_batch_create_jobs(
    source_id: int = Form(...),
    dsi_workflow_mode: str = Form(default="auto"),
    files: list[UploadFile] = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Create DSI import jobs from a multi-file upload.

    All DSI-capable files become **one** job (nested per-file mapping + distributor stamps).
    Unmappable files return an error outcome and are not attached to a job.
    """
    from app.services.imports.dsi_batch import (
        DSI_CAPABLE_GROUP_SIGNATURE,
        batch_groups_preview_to_dict,
        create_dsi_batch_job_sync,
        propose_dsi_batch_groups,
    )

    source = await db.scalar(
        select(SourceDefinition)
        .options(joinedload(SourceDefinition.import_template))
        .where(SourceDefinition.id == source_id)
    )
    if not source or not source.is_active:
        raise HTTPException(status_code=400, detail="Unknown or inactive source_id")
    tpl = source.import_template
    if not tpl or tpl.slug != "distributor_inventory":
        raise HTTPException(status_code=400, detail="DSI batch upload requires a distributor_inventory source")

    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")

    payload: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        payload.append((f.filename or "upload", raw))

    groups = propose_dsi_batch_groups(payload)
    name_to_bytes = dict(payload)
    created: list[dict[str, Any]] = []
    with SessionLocal() as sync_db:
        for group in groups:
            group_payload = [
                (p.filename, name_to_bytes[p.filename])
                for p in group.files
                if p.filename in name_to_bytes
            ]
            if not group_payload:
                continue
            if group.signature != DSI_CAPABLE_GROUP_SIGNATURE or any(p.unmappable for p in group.files):
                created.append(
                    {
                        "signature": group.signature,
                        "outcome": "error",
                        "error": "One or more files could not be mapped (no DSI-like columns)",
                        "filenames": [p.filename for p in group.files],
                    }
                )
                continue
            try:
                job = create_dsi_batch_job_sync(
                    sync_db,
                    source_id=source_id,
                    filenames_and_bytes=group_payload,
                    import_mode="validate",
                    dsi_workflow_mode=dsi_workflow_mode,
                )
                created.append(
                    {
                        "signature": group.signature,
                        "outcome": "created",
                        "import_job_id": job.id,
                        "stage": job.stage,
                        "filenames": [p.filename for p in group.files],
                        "file_count": len(group_payload),
                    }
                )
            except Exception as exc:
                created.append(
                    {
                        "signature": group.signature,
                        "outcome": "error",
                        "error": str(exc),
                        "filenames": [p.filename for p in group.files],
                    }
                )

    job_groups = [g for g in groups if g.signature == DSI_CAPABLE_GROUP_SIGNATURE]
    return {
        "group_count": len(job_groups),
        "groups_preview": batch_groups_preview_to_dict(groups),
        "jobs": created,
    }


@router.get("/cst/reporting-customers")
def cst_reporting_customers(user: dict = Depends(get_current_user)):
    """Customers with regular reports expected."""
    from app.services.imports.cst_layouts import list_reporting_customers

    with SessionLocal() as sync_db:
        return list_reporting_customers(sync_db)


@router.get("/cst/upload-customers")
def cst_upload_customers(q: str = Query("", max_length=200), user: dict = Depends(get_current_user)):
    from app.models.dimensions import DimCustomer
    from app.services.imports.cst_layouts import upload_customer_query

    with SessionLocal() as sync_db:
        query = upload_customer_query(tenant_id_from_user(user)).with_only_columns(
            DimCustomer.id, DimCustomer.name, DimCustomer.code,
        ).order_by(DimCustomer.name, DimCustomer.id)
        if q.strip():
            needle = q.strip()
            query = query.where(
                DimCustomer.name.icontains(needle, autoescape=True)
                | DimCustomer.code.icontains(needle, autoescape=True)
            ).limit(30)
        return [dict(row) for row in sync_db.execute(query).mappings()]


def _cst_feeds_query(tenant_id: str):
    from app.services.imports.cst_feed_customers import cst_feed_clause

    return select(SourceDefinition).join(ImportTemplate).where(
        SourceDefinition.tenant_id == tenant_id,
        ImportTemplate.slug == CST_TEMPLATE_SLUG,
        SourceDefinition.is_active.is_(True),
        cst_feed_clause(),
    )


def _selected_cst_feed(db: Session, source_id: int, tenant_id: str) -> SourceDefinition:
    feed = db.scalar(_cst_feeds_query(tenant_id).where(SourceDefinition.id == source_id))
    if feed is None:
        raise HTTPException(status_code=404, detail="Sell-through feed not found")
    return feed


def _feed_record(feed: SourceDefinition) -> dict:
    return {"id": feed.id, "name": feed.name, "fixed_customer_id": feed.cst_fixed_customer_id,
            "shared_article_numbers": feed.cst_shared_article_numbers}


@router.get("/cst/feeds")
def cst_feeds(user: dict = Depends(get_current_user)):
    with SessionLocal() as db:
        feeds = db.scalars(_cst_feeds_query(tenant_id_from_user(user)).order_by(
            func.lower(SourceDefinition.name), SourceDefinition.id,
        ))
        return {"feeds": [_feed_record(feed) for feed in feeds]}


class CstFeedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    fixed_customer_id: int | None = Field(default=None, ge=1)
    shared_article_numbers: bool = False


@router.post("/cst/feeds", dependencies=_STEWARD_WRITE)
def cst_create_feed(body: CstFeedCreate, user: dict = Depends(get_current_user)):
    from app.services.imports.cst_layouts import fixed_customer_feed, upload_customer

    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(status_code=400, detail="Enter a feed name.")
    tenant = tenant_id_from_user(user)
    with SessionLocal() as db:
        # Concurrent creates for the same tenant see the same feed list.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": f"cst-feeds:{tenant}"})
        feeds = list(db.scalars(_cst_feeds_query(tenant)))
        for feed in feeds:
            if " ".join(feed.name.split()).casefold() == name.casefold():
                # The same name is the same feed only for the same kind and customer (D5).
                if feed.cst_fixed_customer_id != body.fixed_customer_id:
                    raise HTTPException(
                        status_code=409,
                        detail=f'A feed named "{feed.name}" already exists for a different customer setup. '
                               "Choose it from the list or use another name.",
                    )
                return _feed_record(feed)
        if body.fixed_customer_id is not None:
            try:
                customer = upload_customer(db, body.fixed_customer_id, tenant)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            existing = next((f for f in feeds if f.cst_fixed_customer_id == customer.id), None)
            if existing:
                return _feed_record(existing)
            feed = fixed_customer_feed(db, customer.id)
            feed.name = name
        else:
            feed = _new_variable_feed(db, tenant, name, shared_article_numbers=body.shared_article_numbers)
        db.flush()
        result = _feed_record(feed)
        db.commit()
        return result


def _new_variable_feed(db: Session, tenant: str, name: str, *, shared_article_numbers: bool = False) -> SourceDefinition:
    """A feed whose files carry the customer in a column (D1). Caller holds the feeds lock."""
    from app.services.imports.cst_feed_customers import VARIABLE_FEED_CODE_PREFIX

    template_id = db.scalar(select(ImportTemplate.id).where(ImportTemplate.slug == CST_TEMPLATE_SLUG))
    if template_id is None:
        raise HTTPException(status_code=409, detail="The sell-through import template is missing.")
    key = hashlib.sha256(name.casefold().encode()).hexdigest()[:32]
    feed = SourceDefinition(
        tenant_id=tenant, import_template_id=template_id, code=f"{VARIABLE_FEED_CODE_PREFIX}{key}",
        name=name, source_kind="file", is_active=True, is_hidden=False,
        cst_shared_article_numbers=shared_article_numbers,
    )
    db.add(feed)
    return feed


def _variable_feed_named(db: Session, tenant: str, name: str) -> SourceDefinition:
    """The active variable-customer feed with this name, created when none matches (D5)."""
    name = " ".join(name.split())
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": f"cst-feeds:{tenant}"})
    for feed in db.scalars(_cst_feeds_query(tenant).where(SourceDefinition.cst_fixed_customer_id.is_(None))):
        if " ".join(feed.name.split()).casefold() == name.casefold():
            return feed
    feed = _new_variable_feed(db, tenant, name)
    db.flush()
    return feed


class CstFeedSettings(BaseModel):
    shared_article_numbers: bool


@router.patch("/cst/feeds/{source_id}", dependencies=_STEWARD_WRITE)
def cst_feed_settings(source_id: int, body: CstFeedSettings, user: dict = Depends(get_current_user)):
    with SessionLocal() as db:
        feed = _selected_cst_feed(db, source_id, tenant_id_from_user(user))
        if feed.cst_fixed_customer_id is not None:
            raise HTTPException(status_code=400, detail="Article sharing requires a feed with customer values in the file.")
        feed.cst_shared_article_numbers = body.shared_article_numbers
        result = _feed_record(feed)
        db.commit()
        return result


@router.post("/cst/worksheets", dependencies=_STEWARD_WRITE)
async def cst_worksheets(files: list[UploadFile] = File(...), db: AsyncSession = Depends(get_db)):
    from app.services.imports.cst_file_preview import read_in_child, worksheet_names

    if len(files) != 1:
        raise HTTPException(status_code=400, detail="Choose one workbook.")
    # Authentication uses this request session. Release its snapshot before any file I/O.
    await db.rollback()
    file = files[0]
    data = [(file.filename or "upload", await file.read())]
    result, = await read_in_child(worksheet_names, data, {})
    if not result or not result.get("sheets"):
        raise HTTPException(status_code=400, detail="Could not list worksheets. Choose a CSV or Excel workbook.")
    return result


@router.get("/cst/layouts")
def cst_list_layouts(
    customer_id: int | None = Query(default=None),
    source_id: int | None = Query(default=None),
    include_hidden: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    from app.services.imports.cst_layouts import customer_vat_basis, layout_to_dict, list_layouts, upload_customer

    tenant = tenant_id_from_user(user)
    with SessionLocal() as db:
        if source_id is not None:
            customer_id = _selected_cst_feed(db, source_id, tenant).cst_fixed_customer_id
        elif customer_id is not None:
            try:
                customer_id = upload_customer(db, customer_id, tenant).id
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        else:
            raise HTTPException(status_code=400, detail="Choose a sell-through feed.")
        basis = customer_vat_basis(db, customer_id)
        return [layout_to_dict(lay, basis) for lay in
                list_layouts(db, customer_id, source_id=source_id, include_hidden=include_hidden)]


@router.get("/cst/layouts/money-review")
def cst_layout_money_review(
    include_hidden: bool = Query(default=False),
    user: dict = Depends(get_current_user),
):
    """Every saved layout's money columns, carried over to the customer's VAT basis (read only)."""
    from app.services.imports.cst_layouts import money_review

    with SessionLocal() as sync_db:
        return money_review(sync_db, include_hidden=include_hidden)


class CstLayoutPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    is_hidden: bool | None = None
    # {file column: money target with its VAT basis, or null to unmap}; see update_layout_money_mapping.
    money_mapping: dict[str, str | None] | None = None


@router.patch("/cst/layouts/{layout_id}", dependencies=_STEWARD_WRITE)
def cst_patch_layout(layout_id: int, body: CstLayoutPatch, user: dict = Depends(get_current_user)):
    """Rename a saved layout, hide / bring back it (soft; nothing is deleted), or set its money columns."""
    from app.models.customer_sellthrough_layout import CustomerSellthroughLayout
    from app.services.imports.cst_layouts import customer_vat_basis, layout_to_dict, update_layout_money_mapping

    with SessionLocal() as sync_db:
        lay = sync_db.get(CustomerSellthroughLayout, int(layout_id))
        if lay is None:
            raise HTTPException(status_code=404, detail="Layout not found")
        _selected_cst_feed(sync_db, lay.source_id, tenant_id_from_user(user))
        if body.name is not None:
            clash = sync_db.scalar(
                select(CustomerSellthroughLayout.id).where(
                    CustomerSellthroughLayout.source_id == lay.source_id,
                    CustomerSellthroughLayout.id != lay.id,
                    func.lower(CustomerSellthroughLayout.name) == body.name.strip().lower(),
                )
            )
            if clash is not None:
                raise HTTPException(status_code=409, detail="This feed already has a layout with that name")
            lay.name = body.name.strip()
        if body.is_hidden is not None:
            lay.is_hidden = bool(body.is_hidden)
        if body.money_mapping is not None:
            try:
                update_layout_money_mapping(sync_db, lay, body.money_mapping)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        sync_db.add(lay)
        sync_db.commit()
        sync_db.refresh(lay)
        return layout_to_dict(lay, customer_vat_basis(sync_db, lay.fixed_customer_id))


@router.post("/cst/batch-propose", dependencies=_STEWARD_WRITE)
async def cst_batch_propose(
    files: list[UploadFile] = File(...),
    customer_id: int | None = Form(default=None),
    source_id: int | None = Form(default=None),
    sheet: str | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Preview a CST upload (no DB writes).

    With ``customer_id``: ``files`` lists, for each file, its
    columns and either the customer's saved layout that matches them or the mapping the parser would
    detect, for the column-mapping step. Without it: the former capability grouping.
    """
    from app.services.imports.cst_batch import (
        CST_CAPABLE_GROUP_SIGNATURE,
        batch_groups_preview_to_dict,
        propose_cst_batch_groups,
    )
    from app.services.imports.cst_file_preview import preview_file, read_in_child
    from app.services.imports.cst_layouts import (
        inspect_files_for_customer,
        mapping_targets,
        upload_customer,
    )

    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    if source_id is not None and (customer_id is not None or not sheet):
        raise HTTPException(status_code=400, detail="Choose one feed and its worksheet.")
    await db.rollback()
    payload: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        filename = (f.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1] or "upload"
        payload.append((filename, raw))

    tenant_id = tenant_id_from_user(user)
    def _selected_customer() -> int | None:
        with SessionLocal() as sync_db:
            if source_id is not None:
                return _selected_cst_feed(sync_db, source_id, tenant_id).cst_fixed_customer_id
            if customer_id is not None:
                return int(upload_customer(sync_db, customer_id, tenant_id).id)
            return None

    try:
        cid = await asyncio.to_thread(_selected_customer)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # The files are read in a child process: parsing in this process, even in a thread, holds the
    # API's GIL and stalled /health (6 Dec 2026, job 1702). Only headers and examples come back.
    expected = await asyncio.to_thread(_cst_expected_columns)
    read = await read_in_child(preview_file, payload, expected, sheet)
    # One entry per uploaded file, by position: two files may share a name. A file whose read
    # failed is reported unreadable on its own; the others are previewed.
    signatures = [_preview_signature(r) for r in read]
    sniffed = [_preview_sniff(r) for r in read]

    def _propose() -> dict[str, Any]:
        groups = propose_cst_batch_groups(payload, signatures=signatures)
        job_groups = [g for g in groups if g.signature == CST_CAPABLE_GROUP_SIGNATURE]
        out: dict[str, Any] = {
            "group_count": len(job_groups),
            "file_count": len(payload),
            "groups": batch_groups_preview_to_dict(groups),
        }
        if source_id is not None or cid is not None:
            with SessionLocal() as sync_db:
                out["customer_id"] = cid
                out["source_id"] = source_id
                out["files"] = inspect_files_for_customer(sync_db, cid, payload, source_id=source_id, sniffed=sniffed)
            out["targets"] = mapping_targets(variable_customer=cid is None)
        return out

    return await asyncio.to_thread(_propose)


def _cst_expected_columns() -> dict[str, Any]:
    from app.services.imports.cst_layouts import cst_template_expected_columns

    with SessionLocal() as sync_db:
        return cst_template_expected_columns(sync_db)


def _preview_signature(read: dict[str, Any] | None) -> tuple[str, int, int, bool, str | None]:
    """A file's grouping signature from its child read; a failed read groups as unmappable."""
    if not read or "error" in read:
        return ("unmappable", 0, 0, True, "parse_error")
    sig, col_count, sheet_count, unmappable, reason = read["signature"]
    return (str(sig), int(col_count), int(sheet_count), bool(unmappable), reason)


def _preview_sniff(read: dict[str, Any] | None) -> dict[str, Any] | None:
    """A file's columns and examples from its child read; ``{"error": ...}`` if the read failed."""
    if not read:
        return None
    if "error" in read:
        return {"error": read["error"]}
    return read["sniff"]


class CstConfirmYearBody(BaseModel):
    year: int = Field(ge=2000, le=2099)


@router.post("/jobs/{job_id}/cst-confirm-year", dependencies=_STEWARD_WRITE)
def cst_confirm_year(job_id: int, body: CstConfirmYearBody):
    """N-0111: confirm the year of week numbers that carry none, then parse the job again.

    The job's files load with that year; until it is confirmed nothing from them applies.
    """
    from app.services.imports.cst_batch import CST_TEMPLATE_SLUG

    with SessionLocal() as sync_db:
        job = sync_db.get(ImportJob, int(job_id))
        if job is None:
            raise HTTPException(status_code=404, detail="Import job not found")
        if job.template_slug != CST_TEMPLATE_SLUG:
            raise HTTPException(status_code=400, detail="Only customer sell-through jobs take a confirmed year")
        sm = dict(job.staged_metadata or {}) if isinstance(job.staged_metadata, dict) else {}
        sm["cst_confirmed_year"] = int(body.year)
        job.staged_metadata = to_jsonable(sm)
        sync_db.add(job)
        sync_db.commit()
        process_import_job_sync(sync_db, int(job_id))
        sync_db.commit()
        job = sync_db.get(ImportJob, int(job_id))
        meta = job.staged_metadata if job is not None and isinstance(job.staged_metadata, dict) else {}
        return {
            "id": int(job_id),
            "status": job.status if job else None,
            "stage": job.stage if job else None,
            "cst_confirmed_year": meta.get("cst_confirmed_year"),
            "cst_file_periods": meta.get("cst_file_periods"),
        }


def _dispatch_cst_upload_job(job_id: int, *, claimed: bool = False) -> dict[str, Any]:
    """Hand a stored CST upload job to the worker (``imports.process_job``).

    Sync: call it off the event loop. Same claim, enqueue and task slot as ``/jobs/{id}/retry``.
    When the broker is down the shared helper runs the pipeline inline (in the calling thread), so
    the upload still completes. A dispatch that fails after the claim marks the job failed, so it
    is never left ``running`` with no task.
    """
    from datetime import datetime, timezone

    from app.ingestion.pipeline import STAGE_FAILED
    from app.services.imports.import_job_background_metadata import (
        clear_background_task_metadata_on_job,
        job_db_indicates_pipeline_finished,
    )

    task_id: str | None = None
    try:
        if not claimed:
            claim_import_pipeline_dispatch(job_id)
        _dispatched, task_id = _enqueue_import_pipeline_job(
            job_id, log_label="CST upload", in_process_thread_name=f"cst-upload-{job_id}"
        )
        _persist_pipeline_celery_task_id(job_id, task_id)
    except Exception as exc:  # noqa: BLE001 - reported on the outcome, the other jobs still go
        logger.exception("CST upload: could not start the load job_id=%s", job_id)
        reason = getattr(exc, "detail", exc)
        message = f"The file was stored but its load could not be started: {reason}"[:500]
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            if job is not None and not job_db_indicates_pipeline_finished(job):
                clear_background_task_metadata_on_job(job)
                job.status = "failed"
                job.stage = STAGE_FAILED
                job.error_summary = message
                job.completed_at = datetime.now(timezone.utc)
                db.add(job)
                db.commit()
        return {"outcome": "error", "error": message, "status": "failed", "stage": STAGE_FAILED}
    with SessionLocal() as db:
        job = db.get(ImportJob, job_id)
        return {
            "status": job.status if job is not None else None,
            "stage": job.stage if job is not None else None,
            "task_id": task_id,
        }


@router.post("/cst/batch-jobs", dependencies=_STEWARD_WRITE)
async def cst_batch_create_jobs(
    customer_id: int | None = Form(default=None),
    files: list[UploadFile] = File(...),
    layouts: str = Form(default=""),
    cst_sales_only: str = Form(default=""),
    cst_stock_only: str = Form(default=""),
    cst_confirmed_year: str = Form(default=""),
    import_mode: str = Form(default="validate"),
    source_id: int | None = Form(default=None),
    sheet: str | None = Form(default=None),
    report_week: date | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Store one job per file and dispatch its validation through the shared CST worker."""
    if source_id is not None and (customer_id is not None or not sheet):
        raise HTTPException(status_code=400, detail="Choose one feed and its worksheet.")
    if source_id is None and customer_id is None:
        raise HTTPException(status_code=400, detail="Choose a sell-through feed.")
    if report_week is not None and report_week.weekday() != 0:
        raise HTTPException(status_code=400, detail="Choose a Monday for the report week.")
    await db.rollback()
    confirmed_year = _confirmed_year_form(cst_confirmed_year)
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    new_layouts: list[dict[str, Any]] = []
    if layouts.strip():
        try:
            parsed = json.loads(layouts)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="layouts must be valid JSON")
        if not isinstance(parsed, list):
            raise HTTPException(status_code=400, detail="layouts must be a JSON list")
        new_layouts = [x for x in parsed if isinstance(x, dict)]

    payload: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        filename = (f.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1] or "upload"
        payload.append((filename, raw))

    tenant_id = tenant_id_from_user(user)
    mode = "apply" if (import_mode or "").strip().lower() == "apply" else "validate"
    # Headers are read in a child process (see cst_batch_propose); only the columns come back.
    from app.services.imports.cst_file_preview import read_in_child, upload_columns

    expected = await asyncio.to_thread(_cst_expected_columns)
    sniffed = await read_in_child(upload_columns, payload, expected, sheet)

    def _create_and_dispatch() -> list[dict[str, Any]]:
        return _create_and_dispatch_cst_jobs(
            tenant_id=tenant_id, customer_id=customer_id, source_id=source_id, sheet=sheet,
            report_week=report_week, payload=payload, new_layouts=new_layouts,
            sales_only=_truthy_form(cst_sales_only), stock_only=_truthy_form(cst_stock_only),
            confirmed_year=confirmed_year,
            # The import mode picked in the wizard: apply loads matched rows as the file is read.
            import_mode="validate" if source_id is not None else mode,
            sniffed=sniffed,
        )

    try:
        outcomes = await asyncio.to_thread(_create_and_dispatch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "group_count": sum(1 for o in outcomes if o.get("outcome") == "created"),
        "jobs": outcomes,
    }


def _create_and_dispatch_cst_jobs(
    *, tenant_id: str, payload: list[tuple[str, bytes]], sniffed: list, customer_id: int | None = None,
    source_id: int | None = None, sheet: str | None = None, report_week: date | None = None,
    new_layouts: list[dict[str, Any]] | None = None, sales_only: bool = False, stock_only: bool = False,
    confirmed_year: int | None = None, import_mode: str = "validate", extra_metadata: dict | None = None,
) -> list[dict[str, Any]]:
    """Store one job per file (D2), then hand each to the worker. Sync: call off the event loop."""
    from app.services.imports.cst_layouts import create_customer_upload_jobs

    with SessionLocal() as sync_db:
        if source_id is not None:
            _selected_cst_feed(sync_db, source_id, tenant_id)
        created = create_customer_upload_jobs(
            sync_db,
            customer_id=customer_id, source_id=source_id, sheet_name=sheet, report_week=report_week,
            tenant_id=tenant_id, filenames_and_bytes=payload, new_layouts=new_layouts or [],
            sales_only=sales_only, stock_only=stock_only, confirmed_year=confirmed_year,
            import_mode=import_mode, process=False, sniffed=sniffed,
        )
        if extra_metadata:
            for outcome in created:
                if outcome.get("outcome") == "created":
                    job = sync_db.get(ImportJob, int(outcome["import_job_id"]))
                    job.staged_metadata = {**(job.staged_metadata or {}), **extra_metadata}
            sync_db.commit()
    for outcome in created:
        if outcome.get("outcome") == "created":
            outcome.update(_dispatch_cst_upload_job(int(outcome["import_job_id"])))
    return created


@router.post("/jobs/{job_id}/cst-retry-archive", dependencies=_STEWARD_WRITE)
async def cst_retry_archived_workbook(
    job_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(get_current_user),
):
    """Retry a former group intake job's stored workbook through its feed (D1-D3).

    Jobs made by the former group upload keep the original workbook, its worksheet, its customer
    column and its mapping in ``staged_metadata.cst_group_intake``. This makes one new job from that
    stored file through the feed path, without a new upload. The former job is not changed; the new
    job records ``cst_retry_of``. A second call while that retry exists returns it.
    """
    from app.services.imports.cst_file_preview import read_in_child, upload_columns
    from app.services.imports.cst_layouts import layout_signature

    await db.rollback()
    tenant = tenant_id_from_user(user)

    def _plan() -> dict[str, Any]:
        with SessionLocal() as sync_db:
            job = _get_cst_job_sync(sync_db, job_id, user)
            state = (job.staged_metadata or {}).get("cst_group_intake") or {}
            override = state.get("layout_override") or {}
            key, sheet, column = state.get("original_key"), override.get("sheet"), override.get("customer_column")
            mapping = {h: t for h, t in (state.get("field_mapping") or {}).items() if t != "raw_customer_token"}
            if not key:
                raise HTTPException(status_code=409, detail="This job has no stored group workbook to retry.")
            if not (sheet and column and mapping):
                raise HTTPException(
                    status_code=409,
                    detail="This workbook was never mapped. Upload it again from the sell-through upload dialog.",
                )
            existing = sync_db.scalar(
                select(ImportJob.id).where(
                    ImportJob.tenant_id == tenant,
                    ImportJob.template_slug == CST_TEMPLATE_SLUG,
                    ImportJob.staged_metadata["cst_retry_of"].as_integer() == job_id,
                    ImportJob.status != "failed",
                ).order_by(ImportJob.id.desc())
            )
            if existing is not None:
                return {"existing": int(existing)}
            feed = _variable_feed_named(sync_db, tenant, state.get("feed_name") or job.file_name or "Group report")
            sync_db.commit()
            return {
                "key": key, "filename": job.file_name or "group-workbook.xlsx", "sheet": sheet,
                "mapping": {**mapping, column: "raw_customer_token"}, "feed_id": int(feed.id),
                "sales_only": bool(state.get("sales_only")), "stock_only": bool(state.get("stock_only")),
                "confirmed_year": state.get("confirmed_year"),
                "report_week": date.fromisoformat(str(state["report_week"])[:10]) if state.get("report_week") else None,
            }

    async def _retry() -> dict[str, Any]:
        plan = await asyncio.to_thread(_plan)
        if "existing" in plan:
            return {"group_count": 0, "jobs": [{"outcome": "existing", "import_job_id": plan["existing"]}]}
        # No transaction is open while the stored workbook is read.
        data = await asyncio.to_thread(get_storage_backend().read, plan["key"])
        payload = [(plan["filename"], data)]
        expected = await asyncio.to_thread(_cst_expected_columns)
        sniffed = await read_in_child(upload_columns, payload, expected, plan["sheet"])
        info = sniffed[0] if sniffed else None
        if not info or "error" in info:
            raise HTTPException(status_code=400, detail="The stored workbook could not be read on its worksheet.")
        layouts = [{
            "signature": layout_signature(info["columns"]), "name": f"{plan['sheet']} layout",
            "field_mapping": plan["mapping"],
        }]

        def _create() -> list[dict[str, Any]]:
            return _create_and_dispatch_cst_jobs(
                tenant_id=tenant, source_id=plan["feed_id"], sheet=plan["sheet"], payload=payload,
                sniffed=sniffed, new_layouts=layouts, sales_only=plan["sales_only"],
                stock_only=plan["stock_only"], confirmed_year=plan["confirmed_year"],
                report_week=plan["report_week"], extra_metadata={"cst_retry_of": job_id},
            )

        try:
            outcomes = await asyncio.to_thread(_create)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"group_count": sum(1 for o in outcomes if o.get("outcome") == "created"), "jobs": outcomes}

    # One retry of a former job at a time: a session-level lock held on an idle connection, so no
    # transaction stays open while the workbook is read. A concurrent click gets 409, then the new job.
    # One dedicated autocommit connection holds the lock and releases it (a Session would hand its
    # connection back to the pool on commit and could unlock on another one).
    from app.db.session_sync import sync_engine

    lock_db = sync_engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    lock_key = {"k": f"cst-retry:{job_id}"}

    def _claim() -> bool:
        return bool(lock_db.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"), lock_key).scalar())

    def _release() -> None:
        try:
            lock_db.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), lock_key)
        finally:
            lock_db.close()

    if not await asyncio.to_thread(_claim):
        await asyncio.to_thread(lock_db.close)
        raise HTTPException(status_code=409, detail="This workbook is already being retried. Refresh in a moment.")
    try:
        return await _retry()
    finally:
        await asyncio.to_thread(_release)


@router.get("/jobs/{job_id}/rows")
async def list_job_rows(job_id: int, db: AsyncSession = Depends(get_db)):
    res = await db.execute(
        select(ImportRowResult).where(ImportRowResult.job_id == job_id).order_by(ImportRowResult.row_number)
    )
    rows = res.scalars().all()
    return [
        {
            "id": r.id,
            "row_number": r.row_number,
            "severity": r.severity,
            "code": r.code,
            "message": r.message,
            "raw_payload": r.raw_payload,
        }
        for r in rows
    ]


@router.get("/jobs/{job_id}/lineup-lines")
async def list_lineup_lines(job_id: int, db: AsyncSession = Depends(get_db)):
    """Return persisted HistoricalLineupImportLine records for a historical_lineup apply job.

    Returns an empty list for validate-only jobs that produced no applied header/lines.
    Multiple headers are supported (one per parsed sheet) but in practice there is
    usually one.  Line fields are denormalized with the parent header's period_label,
    customer_id, and sheet_name for frontend convenience.
    """
    headers_res = await db.execute(
        select(HistoricalLineupImportHeader)
        .where(HistoricalLineupImportHeader.import_job_id == job_id)
        .order_by(HistoricalLineupImportHeader.id)
    )
    headers = headers_res.scalars().all()
    if not headers:
        return []

    result: list[dict] = []
    for header in headers:
        lines_res = await db.execute(
            select(HistoricalLineupImportLine)
            .where(HistoricalLineupImportLine.header_id == header.id)
            .order_by(HistoricalLineupImportLine.source_row_number)
        )
        lines = lines_res.scalars().all()
        for ln in lines:
            result.append(
                {
                    "id": ln.id,
                    "header_id": ln.header_id,
                    "source_row_number": ln.source_row_number,
                    "product_id": ln.product_id,
                    "sku_raw": ln.sku_raw,
                    "part_number_raw": ln.part_number_raw,
                    "model_raw": ln.model_raw,
                    "base_unit_raw": ln.base_unit_raw,
                    "quantity_units": float(ln.quantity_units) if ln.quantity_units is not None else None,
                    "msrp_local": float(ln.msrp_local) if ln.msrp_local is not None else None,
                    "promo_price_local": float(ln.promo_price_local) if ln.promo_price_local is not None else None,
                    "dap_local": float(ln.dap_local) if ln.dap_local is not None else None,
                    "disti_margin_pct": float(ln.disti_margin_pct) if ln.disti_margin_pct is not None else None,
                    # Header-level fields denormalized for frontend convenience.
                    "period_label": header.period_label,
                    "header_customer_id": header.customer_id,
                    "sheet_name": header.sheet_name,
                    # Resolution status fields — read-only audit surface.
                    "diagnostic_codes": ln.diagnostic_codes or [],
                    "customer_token": (ln.raw_row_payload or {}).get("customer_token"),
                }
            )
    return result


@router.get("/jobs/{job_id}/load-report")
async def get_job_load_report(job_id: int, db: AsyncSession = Depends(get_db)):
    """Rows read, loaded and not loaded, with the reason per category (N-0111 repair, D-0108)."""
    from app.services.imports.import_load_report import display_status, load_reports_async

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    report = (await load_reports_async(db, [(job.id, job.template_slug)])).get(int(job.id))
    return {"job_id": job.id, "status": job.status, "display_status": display_status(job.status, report),
            "report": report}


async def _open_book_notice(db, job):
    """Import Center flag when a complete open book did not close earlier orders."""
    if (job.template_slug or "") != "inbound_shipments":
        return None

    def _read(sync_db):
        from app.models.ingestion import ImportJob as SyncImportJob
        from app.services.imports.shipment_open_book import open_book_close_notice

        sync_job = sync_db.get(SyncImportJob, int(job.id))
        if sync_job is None:
            return None
        return open_book_close_notice(sync_db, sync_job)

    return await db.run_sync(_read)


@router.get("/jobs/{job_id}")
async def get_job(job_id: int, db: AsyncSession = Depends(get_db)):
    from app.services.imports.import_load_report import display_status, load_reports_async

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    report = (await load_reports_async(db, [(job.id, job.template_slug)])).get(int(job.id))
    return {
        "id": job.id,
        "status": job.status,
        "display_status": display_status(job.status, report),
        "load_report": report,
        "stage": job.stage,
        "file_name": job.file_name,
        "error_summary": job.error_summary,
        "inferred_schema": job.inferred_schema,
        "field_mapping": job.field_mapping,
        "file_headers": job.file_headers,
        "template_slug": job.template_slug,
        "import_mode": job.import_mode,
        "archived_at": job.archived_at,
        "staged_metadata": job.staged_metadata,
        "open_book_notice": await _open_book_notice(db, job),
    }


def _dsi_terminal_progress_label(job: ImportJob) -> str:
    """Terminal progress label from job stage/mode (validate vs apply)."""
    stage = (job.stage or "").strip().lower()
    if stage == "loaded":
        return "Apply complete"
    if stage == "validated" or (job.import_mode or "").strip().lower() == "validate":
        return "Validation complete"
    return "Complete"


def _parse_iso_timestamp_ms(raw: Any) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        from datetime import datetime

        normalized = text.replace("Z", "+00:00")
        return int(datetime.fromisoformat(normalized).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def _dsi_validate_progress_label_from_metadata(meta: dict[str, Any]) -> str | None:
    from app.services.imports.distributor_sales_inventory import dsi_validate_sub_phase_label

    phase = str(meta.get("dsi_validate_phase") or "").strip()
    if not phase:
        return None
    sub = dsi_validate_sub_phase_label(meta.get("dsi_validate_sub_phase"))
    if phase == "loading_caches" and sub:
        return sub
    if phase == "processing_rows":
        return "Processing rows"
    if phase == "building_candidates":
        return "Building candidates"
    if phase == "complete":
        return "Validation complete"
    return phase.replace("_", " ").title()


def _dsi_validate_progress_from_metadata(meta: dict[str, Any]) -> dict[str, Any] | None:
    phase = str(meta.get("dsi_validate_phase") or "").strip()
    if not phase:
        return None
    total_rows = int(meta.get("dsi_validate_total_rows") or 0)
    current_row = int(meta.get("dsi_validate_rows_committed") or 0)
    pct = round(current_row / total_rows * 100) if total_rows else 0
    label = _dsi_validate_progress_label_from_metadata(meta) or "Processing rows"
    out: dict[str, Any] = {
        "phase": phase,
        "phase_label": label,
        "current_row": current_row,
        "total_rows": total_rows,
        "pct": pct,
        "progress_at": meta.get("dsi_validate_checkpoint_at"),
    }
    sub_phase = meta.get("dsi_validate_sub_phase")
    if isinstance(sub_phase, str) and sub_phase.strip():
        out["sub_phase"] = sub_phase.strip()
    return out


def _merge_dsi_validate_progress(
    progress: dict[str, Any],
    meta: dict[str, Any],
    celery_info: dict[str, Any] | None,
) -> None:
    """Prefer durable DB checkpoint metadata when fresher than Celery PROGRESS."""
    db_progress = _dsi_validate_progress_from_metadata(meta)
    if not db_progress:
        return
    db_at = _parse_iso_timestamp_ms(db_progress.get("progress_at"))
    celery_at = _parse_iso_timestamp_ms(
        celery_info.get("progress_at") if isinstance(celery_info, dict) else None
    )
    use_db = db_at is not None and (celery_at is None or db_at >= celery_at)
    if not use_db and celery_at is None:
        # Running validate with no Celery heartbeat — DB is authoritative.
        use_db = True
    if not use_db:
        return
    progress.update(db_progress)
    if not progress.get("total_rows"):
        progress["total_rows"] = int(meta.get("dsi_validate_total_rows") or 0)


@router.get("/jobs/{job_id}/dsi-progress")
async def get_dsi_job_progress(job_id: int, db: AsyncSession = Depends(get_db)):
    """Return real-time import pipeline progress from Celery task state (Redis).

    Reads the Celery task ID stored in ``staged_metadata.celery_task_id`` (written at
    dispatch time) and queries the Celery result backend for the current PROGRESS meta.
    Falls back to stage/status from the job record when no task state is available.
    """
    import asyncio

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    stage = (job.stage or "").strip()
    status = (job.status or "").strip()
    stage_l = stage.lower()
    status_l = status.lower()
    meta = dict(job.staged_metadata or {})
    task_id: str | None = meta.get("celery_task_id")
    total_rows_from_meta: int = int(meta.get("dsi_validate_total_rows") or 0)

    progress: dict[str, Any] = {
        "job_id": job_id,
        "stage": stage,
        "status": status,
        "phase": "idle",
        "phase_label": "Idle",
        "current_row": 0,
        "total_rows": total_rows_from_meta,
        "pct": 0,
        "task_state": None,
        "pipeline_queued_at": meta.get("pipeline_queued_at"),
        "pipeline_started_at": meta.get("pipeline_started_at"),
    }

    from app.services.imports.background_tasks import read_celery_with_timeout
    from app.services.imports.import_job_background_metadata import (
        ACTIVE_CELERY_STATES,
        job_db_indicates_pipeline_finished,
    )

    # Trust DB when pipeline finished — do not read Celery (stale PROGRESS after completion).
    if job_db_indicates_pipeline_finished(job):
        progress["phase"] = "complete"
        progress["status"] = "complete"
        progress["phase_label"] = _dsi_terminal_progress_label(job)
        progress["pct"] = 100
        progress["current_row"] = total_rows_from_meta
        return progress

    if task_id:
        try:

            def _read_celery_state() -> tuple[str, Any]:
                return read_celery_with_timeout(task_id, timeout_s=3.0)

            task_state, info = await asyncio.to_thread(_read_celery_state)
            progress["task_state"] = task_state
            state_u = (str(task_state or "PENDING")).strip().upper()
            if isinstance(info, dict) and state_u in ACTIVE_CELERY_STATES:
                progress["phase"] = info.get("phase", "processing_rows")
                progress["phase_label"] = info.get("phase_label", "Processing rows")
                progress["current_row"] = info.get("current_row", 0)
                total_from_celery = info.get("total_rows", 0)
                progress["total_rows"] = total_from_celery or total_rows_from_meta
                progress["pct"] = info.get("pct", 0)
                progress["progress_at"] = info.get("progress_at")
                if state_u in ("PENDING", "STARTED") and not info:
                    progress["phase"] = "queued"
                    progress["phase_label"] = "Queued"
                _merge_dsi_validate_progress(progress, meta, info if isinstance(info, dict) else None)
                return progress
        except Exception as exc:
            logger.debug("get_dsi_job_progress: Celery read failed job_id=%s: %s", job_id, exc)

    if status_l == "running" or stage_l not in ("validated", "loaded", "failed", "stage_failed"):
        _merge_dsi_validate_progress(progress, meta, None)

    if stage_l in ("failed", "stage_failed") or status_l in ("failed", "interrupted"):
        progress["phase"] = "failed"
        progress["phase_label"] = "Interrupted" if status_l == "interrupted" else "Failed"
    elif status_l == "running" or progress["phase"] == "idle":
        progress["phase"] = "processing_rows"
        progress["phase_label"] = "Processing rows"

    return progress


@router.get("/background-tasks")
async def list_background_tasks(
    limit: int = Query(default=40, ge=1, le=80),
):
    """Active Celery-backed import work for global nav progress (DSI validate, shipment import, bulk steward, etc.)."""
    from app.services.imports.background_tasks import list_import_background_tasks_for_ui

    return await list_import_background_tasks_for_ui(limit=limit)


@router.post("/jobs/{job_id}/cancel", dependencies=_IMPORT_RUNNER)
async def post_cancel_import_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Revoke Celery work, clear task metadata, mark job failed (works for stale queued refs too)."""
    import asyncio

    from app.services.imports.import_job_task_control import cancel_import_job_sync

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    require_import_template_role(user, job.template_slug, PLANNER_RUN_TEMPLATES)

    def _cancel() -> dict[str, Any]:
        with SessionLocal() as session:
            return cancel_import_job_sync(session, job_id)

    try:
        return await asyncio.to_thread(_cancel)
    except ValueError as exc:
        if str(exc) == "job_not_found":
            raise HTTPException(status_code=404, detail="Job not found") from exc
        raise


@router.post("/jobs/{job_id}/retry", dependencies=_IMPORT_RUNNER)
async def post_retry_import_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Re-enqueue the canonical worker for a failed job.

    Shipment apply retries ``imports.shipment_apply`` when that attempt committed
    no facts. Shipment validation and every other importer still use
    ``imports.process_job``.
    """
    import asyncio

    from app.services.imports.import_job_background_metadata import pipeline_dispatch_conflict_message
    from app.services.imports.import_job_task_control import (
        ShipmentApplyRetryBlocked,
        prepare_failed_shipment_apply_retry_sync,
        prepare_import_job_retry_sync,
    )
    from app.services.imports.import_pipeline_dispatch_claim import PipelineDispatchBusyError

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    require_import_template_role(user, job.template_slug, PLANNER_RUN_TEMPLATES)
    if str(job.status or "").strip() != "failed":
        raise HTTPException(
            status_code=409,
            detail={"error": "job_not_failed", "message": "Retry is only available when job status is failed."},
        )

    slug = (job.template_slug or "").strip()
    mode = (job.import_mode or "").strip().lower()

    def _store_slot(task_id: str | None) -> None:
        if not task_id:
            return
        with SessionLocal() as meta_db:
            j_meta = meta_db.get(ImportJob, job_id)
            if j_meta is not None:
                set_task_slot_on_job(j_meta, SLOT_MAIN, task_id=task_id)
                meta_db.commit()

    def _work() -> dict[str, Any]:
        if slug == "inbound_shipments" and mode == "apply":
            with _open_import_job_session() as session:
                prepare_failed_shipment_apply_retry_sync(session, job_id)
            from app.api.v1.endpoints.shipment_evidence import _dispatch_shipment_apply

            dispatched, task_id = _dispatch_shipment_apply(job_id)
            if dispatched and task_id:
                _store_slot(task_id)
            if not dispatched:
                with _open_import_job_session() as session:
                    fresh = session.get(ImportJob, job_id)
                return {
                    "queued": False,
                    "async": False,
                    "job_id": job_id,
                    "kind": "shipment_import",
                    "status": fresh.status if fresh is not None else None,
                    "stage": fresh.stage if fresh is not None else None,
                }
            return {"queued": True, "job_id": job_id, "task_id": task_id, "kind": "shipment_import"}

        with SessionLocal() as session:
            prepare_import_job_retry_sync(session, job_id)
            session.commit()
        claim_import_pipeline_dispatch(job_id)
        dispatched, task_id = _enqueue_import_pipeline_job(
            job_id,
            log_label="Import job retry",
            in_process_thread_name=f"import-retry-{job_id}",
        )
        if dispatched and task_id:
            _store_slot(task_id)
        if not dispatched:
            raise RuntimeError("Failed to enqueue import job retry")
        kind = "shipment_import" if slug == "inbound_shipments" else "dsi_pipeline"
        return {"queued": True, "job_id": job_id, "task_id": task_id, "kind": kind}

    try:
        return await asyncio.to_thread(_work)
    except ShipmentApplyRetryBlocked as exc:
        raise HTTPException(status_code=409, detail={"error": exc.code, "message": str(exc)}) from exc
    except PipelineDispatchBusyError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "pipeline_busy",
                "message": pipeline_dispatch_conflict_message(job_id),
            },
        ) from exc
    except ValueError as exc:
        if str(exc) == "job_not_found":
            raise HTTPException(status_code=404, detail="Job not found") from exc
        if str(exc) == "job_not_failed":
            raise HTTPException(status_code=409, detail="Job is not in failed status") from exc
        if str(exc) == "not_apply_failure":
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "not_apply_failure",
                    "message": "This failure is not a shipment apply. Retry validation from the job.",
                },
            ) from exc
        raise
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/jobs/{job_id}/shipment-mapping-state")
async def get_shipment_mapping_state(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "inbound_shipments":
        raise HTTPException(status_code=404, detail="Shipment mapping state not found for this job")
    headers = list(job.file_headers or [])
    raw = dict(job.field_mapping or {})
    clean, _ = sanitize_shipment_field_mapping(headers, raw)
    if clean != raw:
        job.field_mapping = clean
        await db.commit()
        await db.refresh(job)
    return shipment_mapping_state_dict(job)


@router.post("/jobs/{job_id}/shipment-sheets", dependencies=_STEWARD_WRITE)
async def post_shipment_sheets(job_id: int, body: dict[str, Any] = Body(...), db: AsyncSession = Depends(get_db)):
    """Operator picks workbook sheets. Mapping is rebuilt from that set only."""
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "inbound_shipments":
        raise HTTPException(status_code=404, detail="Job not found")
    sheets = body.get("sheets")
    if not isinstance(sheets, list) or not all(isinstance(name, str) and name.strip() for name in sheets):
        raise HTTPException(status_code=400, detail="sheets must be a non-empty list of sheet names")
    meta = dict(job.staged_metadata or {})
    available = [str(name) for name in meta.get("available_sheets") or []]
    chosen = [name.strip() for name in sheets]
    if available:
        unknown = [name for name in chosen if name not in available]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown sheet: {unknown[0]}")
    meta["selected_sheets"] = chosen
    meta["sheet_selection_confirmed"] = True
    job.staged_metadata = meta
    await db.commit()
    if job.source_id is not None:
        with SessionLocal() as sync_db:
            remember_selected_sheets(
                sync_db,
                source_id=int(job.source_id),
                tenant_id=str(job.tenant_id),
                sheet_names=chosen,
                available_sheets=available or None,
            )
            sync_db.commit()
    with SessionLocal() as sync_db:
        infer_shipment_import_job_sync(sync_db, job_id)
        sync_db.commit()
    await db.refresh(job)
    _maybe_autostart_shipment_validate(job)
    await db.refresh(job)
    return shipment_mapping_state_dict(job)


@router.put("/jobs/{job_id}/shipment-field-mapping", dependencies=_STEWARD_WRITE)
async def put_shipment_field_mapping(job_id: int, body: dict[str, Any] = Body(...), db: AsyncSession = Depends(get_db)):
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "inbound_shipments":
        raise HTTPException(status_code=404, detail="Job not found")
    fm = body.get("field_mapping")
    if not isinstance(fm, dict):
        raise HTTPException(status_code=400, detail="field_mapping must be an object")
    headers = list(job.file_headers or [])
    cleaned_input: dict[str, str] = {}
    for k, v in fm.items():
        if isinstance(k, str) and isinstance(v, str) and v.strip():
            cleaned_input[k] = v.strip()
    cleaned, _ = sanitize_shipment_field_mapping(headers, cleaned_input)
    job.field_mapping = cleaned
    await db.commit()
    await db.refresh(job)
    if job.source_id is not None:
        with SessionLocal() as sync_db:
            merge_shipment_mapping_memory(
                sync_db,
                source_id=int(job.source_id),
                tenant_id=str(job.tenant_id),
                field_mapping=cleaned,
            )
            sync_db.commit()
    return shipment_mapping_state_dict(job)


@router.post("/jobs/{job_id}/shipment-validate", dependencies=_STEWARD_WRITE)
async def post_shipment_validate(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "inbound_shipments":
        raise HTTPException(status_code=404, detail="Job not found")
    headers = list(job.file_headers or [])
    clean, _ = sanitize_shipment_field_mapping(headers, dict(job.field_mapping or {}))
    job.field_mapping = clean
    await db.commit()
    gate = shipment_mapping_gate_errors(clean)
    if gate:
        raise HTTPException(status_code=422, detail={"blocking_mapping_errors": gate})

    claim_import_pipeline_dispatch(job_id, import_mode="validate")

    dispatched, shipment_task_id = _enqueue_import_pipeline_job(
        job_id,
        log_label="Shipment validate",
        in_process_thread_name=f"shipment-validate-{job_id}",
    )

    if dispatched and shipment_task_id:
        with SessionLocal() as meta_db:
            j_meta = meta_db.get(ImportJob, job_id)
            if j_meta is not None:
                set_task_slot_on_job(j_meta, SLOT_MAIN, task_id=shipment_task_id)
                meta_db.commit()

    job2 = await db.get(ImportJob, job_id)
    if job2 is not None:
        await db.refresh(job2)

    if dispatched:
        return {
            "async": True,
            "id": job_id,
            "task_id": shipment_task_id,
            "status": job2.status if job2 else None,
            "stage": job2.stage if job2 else None,
            "message": "Validation started in the background worker.",
        }

    if job2 and job2.status == "failed":
        raise HTTPException(
            status_code=422,
            detail=job2.error_summary or "Import job failed during validation.",
        )
    return shipment_mapping_state_dict(job2) if job2 else {}


@router.get("/jobs/{job_id}/dsi-mapping-state")
async def get_dsi_mapping_state(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await _async_import_job_with_source(db, job_id)
    if not job or job.template_slug != "distributor_inventory":
        raise HTTPException(status_code=404, detail="DSI mapping state not found for this job")
    from app.services.imports.dsi_workbook import is_nested_dsi_field_mapping

    raw = dict(job.field_mapping or {})
    # Nested multi-file/sheet maps use file::sheet keys — never flatten-sanitize them as headers
    # (that previously wiped automap to {} and committed it).
    if is_nested_dsi_field_mapping(raw):
        return dsi_mapping_state_dict(job)

    # Recovery: multi-file job whose nested mapping was wiped by the old GET path.
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    wb = meta.get("dsi_workbook") if isinstance(meta.get("dsi_workbook"), dict) else {}
    if meta.get("dsi_multi_file") and not raw and (wb.get("sheets") or meta.get("dsi_batch_filenames")):

        def _reinfer() -> None:
            with SessionLocal() as sync_db:
                infer_dsi_job_sync(sync_db, job_id)

        await asyncio.to_thread(_reinfer)
        job = await _async_import_job_with_source(db, job_id)
        if not job or job.template_slug != "distributor_inventory":
            raise HTTPException(status_code=404, detail="DSI mapping state not found for this job")
        if is_nested_dsi_field_mapping(job.field_mapping):
            return dsi_mapping_state_dict(job)

    headers = list(job.file_headers or [])
    clean, _ = sanitize_dsi_field_mapping(headers, raw)
    if clean != raw:
        job.field_mapping = clean
        await db.commit()
        job = await _async_import_job_with_source(db, job_id)
        if not job or job.template_slug != "distributor_inventory":
            raise HTTPException(status_code=404, detail="DSI mapping state not found for this job")
    return dsi_mapping_state_dict(job)


@router.put("/jobs/{job_id}/dsi-field-mapping", dependencies=_STEWARD_WRITE)
async def put_dsi_field_mapping(job_id: int, body: dict[str, Any] = Body(...), db: AsyncSession = Depends(get_db)):
    job = await _async_import_job_with_source(db, job_id)
    if not job or job.template_slug != "distributor_inventory":
        raise HTTPException(status_code=404, detail="Job not found")
    fm = body.get("field_mapping")
    if not isinstance(fm, dict):
        raise HTTPException(status_code=400, detail="field_mapping must be an object")
    from app.services.imports.dsi_workbook import is_nested_dsi_field_mapping

    if is_nested_dsi_field_mapping(fm):
        nested_clean: dict[str, dict[str, str]] = {}
        for sheet_key, sheet_map in fm.items():
            if not isinstance(sheet_key, str) or not isinstance(sheet_map, dict):
                continue
            headers = list(job.file_headers or [])
            cleaned_input: dict[str, str] = {}
            for k, v in sheet_map.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    cleaned_input[k] = v.strip()
            cleaned, _ = sanitize_dsi_field_mapping(headers, cleaned_input)
            if cleaned:
                nested_clean[sheet_key] = cleaned
        job.field_mapping = nested_clean
        if job.source_id is not None and nested_clean:
            with SessionLocal() as sync_db:
                first = next(iter(nested_clean.values()))
                merge_dsi_mapping_memory(
                    sync_db,
                    source_id=job.source_id,
                    tenant_id=str(job.tenant_id),
                    field_mapping=first,
                )
                sync_db.commit()
    else:
        headers = list(job.file_headers or [])
        cleaned_input: dict[str, str] = {}
        for k, v in fm.items():
            if not isinstance(k, str) or not isinstance(v, str):
                continue
            if not v.strip():
                continue
            cleaned_input[k] = v.strip()
        cleaned, _ = sanitize_dsi_field_mapping(headers, cleaned_input)
        job.field_mapping = cleaned
        if job.source_id is not None:
            with SessionLocal() as sync_db:
                merge_dsi_mapping_memory(
                    sync_db,
                    source_id=job.source_id,
                    tenant_id=str(job.tenant_id),
                    field_mapping=cleaned,
                )
                sync_db.commit()
    await db.commit()
    job = await _async_import_job_with_source(db, job_id)
    if not job or job.template_slug != "distributor_inventory":
        raise HTTPException(status_code=404, detail="Job not found")
    return dsi_mapping_state_dict(job)


@router.post("/jobs/{job_id}/dsi-validate", dependencies=_STEWARD_WRITE)
async def post_dsi_validate(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "distributor_inventory":
        raise HTTPException(status_code=404, detail="Job not found")
    from app.services.imports.dsi_file_distributor import distributor_identity_satisfied
    from app.services.imports.dsi_file_snapshot import snapshot_identity_satisfied
    from app.services.imports.dsi_workbook import is_nested_dsi_field_mapping

    if is_nested_dsi_field_mapping(job.field_mapping):
        gate: list[dict[str, str]] = []
        for sheet_key, sheet_map in (job.field_mapping or {}).items():
            if isinstance(sheet_map, dict):
                ok = distributor_identity_satisfied(job, sheet_map, mapping_key=str(sheet_key))
                snap_ok = snapshot_identity_satisfied(job, sheet_map, mapping_key=str(sheet_key))
                gate.extend(
                    dsi_mapping_gate_errors(
                        sheet_map,
                        file_distributor_satisfied=ok,
                        file_snapshot_satisfied=snap_ok,
                    )
                )
    else:
        headers = list(job.file_headers or [])
        clean, _ = sanitize_dsi_field_mapping(headers, dict(job.field_mapping or {}))
        job.field_mapping = clean
        await db.commit()
        await db.refresh(job)
        ok = distributor_identity_satisfied(job, job.field_mapping or {})
        snap_ok = snapshot_identity_satisfied(job, job.field_mapping or {})
        gate = dsi_mapping_gate_errors(
            job.field_mapping or {},
            file_distributor_satisfied=ok,
            file_snapshot_satisfied=snap_ok,
        )
    if gate:
        raise HTTPException(status_code=422, detail={"blocking_mapping_errors": gate})

    _prepare_dsi_pipeline_dispatch(job_id)

    dispatched, dsi_task_id = _enqueue_import_pipeline_job(
        job_id,
        log_label="DSI validate",
        in_process_thread_name=f"dsi-validate-{job_id}",
    )

    if dispatched and dsi_task_id:
        _persist_pipeline_celery_task_id(job_id, dsi_task_id)

    job2 = await _async_import_job_with_source(db, job_id)
    if job2 is not None:
        await db.refresh(job2)

    if dispatched:
        return {
            "async": True,
            "job_id": job_id,
            "id": job_id,
            "task_id": dsi_task_id,
            "status": job2.status if job2 else "running",
            "stage": job2.stage if job2 else None,
            "message": "Validation started in the background worker.",
        }

    if job2 and job2.status == "failed":
        raise HTTPException(
            status_code=422,
            detail=job2.error_summary or "Import job failed during validation.",
        )
    return dsi_mapping_state_dict(job2) if job2 else {}


@router.post("/jobs/{job_id}/dsi-apply", dependencies=_STEWARD_WRITE)
async def post_dsi_apply(
    job_id: int,
    confirm_destructive: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
):
    job = await db.get(ImportJob, job_id)
    if not job or job.template_slug != "distributor_inventory":
        raise HTTPException(status_code=404, detail="Job not found")
    tpl = await db.scalar(select(ImportTemplate).where(ImportTemplate.slug == job.template_slug))
    if tpl and tpl.destructive_apply_requires_confirm:
        ok = str(confirm_destructive).strip().lower() in ("1", "true", "yes", "on", "confirm")
        if not ok:
            raise HTTPException(
                status_code=400,
                detail="This import can change canonical facts; pass confirm_destructive=true.",
            )
    from app.services.imports.dsi_file_distributor import distributor_identity_satisfied
    from app.services.imports.dsi_file_snapshot import snapshot_identity_satisfied
    from app.services.imports.dsi_workbook import is_nested_dsi_field_mapping

    if is_nested_dsi_field_mapping(job.field_mapping):
        gate = []
        for sheet_key, sheet_map in (job.field_mapping or {}).items():
            if isinstance(sheet_map, dict):
                ok = distributor_identity_satisfied(job, sheet_map, mapping_key=str(sheet_key))
                snap_ok = snapshot_identity_satisfied(job, sheet_map, mapping_key=str(sheet_key))
                gate.extend(
                    dsi_mapping_gate_errors(
                        sheet_map,
                        file_distributor_satisfied=ok,
                        file_snapshot_satisfied=snap_ok,
                    )
                )
    else:
        headers = list(job.file_headers or [])
        clean, _ = sanitize_dsi_field_mapping(headers, dict(job.field_mapping or {}))
        job.field_mapping = clean
        await db.commit()
        await db.refresh(job)
        ok = distributor_identity_satisfied(job, job.field_mapping or {})
        snap_ok = snapshot_identity_satisfied(job, job.field_mapping or {})
        gate = dsi_mapping_gate_errors(
            job.field_mapping or {},
            file_distributor_satisfied=ok,
            file_snapshot_satisfied=snap_ok,
        )
    if gate:
        raise HTTPException(status_code=422, detail={"blocking_mapping_errors": gate})
    # Mark running + record dispatch time + import_mode=apply in a sync session before handing off,
    # so progress/background UI are accurate the instant the request returns (mirrors validate +
    # the shipment apply dispatch). Reject a second apply while Celery work is still active.
    with SessionLocal() as sync_db:
        from app.services.imports.import_job_background_metadata import persist_pipeline_queued_at

        j = sync_db.get(ImportJob, job_id)
        if j is None:
            raise HTTPException(status_code=404, detail="Job not found")
        _raise_if_import_pipeline_busy(j)
        j.import_mode = "apply"
        j.status = "running"
        persist_pipeline_queued_at(sync_db, j)
        sync_db.commit()

    dispatched, task_id = _dispatch_dsi_apply(job_id)
    if dispatched and task_id:
        _persist_pipeline_celery_task_id(job_id, task_id)

    job2 = await _async_import_job_with_source(db, job_id)
    if dispatched:
        # Async: work runs in the worker (or dev thread). Poll
        # ``GET /api/v1/imports/jobs/{job_id}/dsi-progress`` + the job stage; no proxy-timeout risk.
        return {
            "async": True,
            "id": job_id,
            "status": job2.status if job2 else "running",
            "stage": job2.stage if job2 else None,
            "template_slug": "distributor_inventory",
            "import_mode": "apply",
            "task_id": task_id,
            "message": "DSI apply started in the background worker.",
        }

    # Broker unavailable and no dev thread: apply ran inline. Surface failures the way it used to.
    if job2 and job2.status == "failed":
        raise HTTPException(
            status_code=422,
            detail=job2.error_summary or "Import job failed during apply.",
        )
    return dsi_mapping_state_dict(job2) if job2 else {}


@router.post("/jobs/{job_id}/process", dependencies=_IMPORT_RUNNER)
async def process_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    import asyncio

    job = await db.get(ImportJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    require_import_template_role(user, job.template_slug, PLANNER_UPLOAD_TEMPLATES)

    def _work() -> tuple[bool, str | None]:
        claim_import_pipeline_dispatch(job_id)
        return _enqueue_import_pipeline_job(
            job_id,
            log_label="process_job",
            in_process_thread_name=f"import-process-{job_id}",
        )

    dispatched, task_id = await asyncio.to_thread(_work)
    if dispatched and task_id:
        _persist_pipeline_celery_task_id(job_id, task_id)
    return {"async": dispatched, "task_id": task_id, "job_id": job_id}


@router.get("/jobs/{job_id}/cst-mapping-state")
async def get_cst_mapping_state(
    job_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(get_current_user),
):
    job = await _async_import_job_with_source(db, job_id)
    if not job or job.tenant_id != tenant_id_from_user(user):
        raise HTTPException(status_code=404, detail="Import job not found")
    return cst_mapping_state_dict(job)


@router.get("/jobs/{job_id}/cst-candidates")
def list_cst_candidates(
    job_id: int,
    skip: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    entity: str = Query("all"),
    status: str = Query("all"),
    search: str = Query("", max_length=512),
    user: dict = Depends(get_current_user),
):
    with SessionLocal() as sync_db:
        job = _get_cst_job_sync(sync_db, job_id)
        if job.tenant_id != tenant_id_from_user(user):
            raise HTTPException(status_code=404, detail="Import job not found")
        result = list_cst_mapping_candidates_sync(
            sync_db, job_id, skip=skip, limit=limit, entity=entity, status=status, search=search
        )
    return result


@router.get("/jobs/{job_id}/cst-file-weeks")
def list_cst_file_weeks(job_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """The weeks the file holds, with rows, units and stock per week."""
    from app.services.imports.import_load_report import cst_file_weeks

    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        return {"import_job_id": job_id, "weeks": cst_file_weeks(sync_db, job_id)}


@router.get("/jobs/{job_id}/cst-candidates/{candidate_id}/evidence")
def cst_candidate_evidence(
    job_id: int, candidate_id: int, user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Map drawer evidence (read only): the match and leftover, and per candidate product its
    identifiers, lifecycle, this customer's shipments by month and whether it was current."""
    from app.services.imports.cst_mapping_candidates import cst_candidate_evidence_sync

    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        try:
            return cst_candidate_evidence_sync(sync_db, job_id, candidate_id)
        except CstCandidateOpError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


class CstResolveCandidateBody(BaseModel):
    entity_id: int = Field(..., ge=1)


@router.post("/jobs/{job_id}/cst-candidates/{candidate_id}/resolve", status_code=200, dependencies=_STEWARD_WRITE)
def resolve_cst_candidate(
    job_id: int,
    candidate_id: int,
    body: CstResolveCandidateBody,
    user: dict = Depends(get_current_user),
):
    with SessionLocal() as sync_db:
        job = _get_cst_job_sync(sync_db, job_id)
        if job.tenant_id != tenant_id_from_user(user):
            raise HTTPException(status_code=404, detail="Import job not found")
        try:
            result = resolve_cst_candidate_sync(
                sync_db, job_id, candidate_id, body.entity_id, actor=actor_label_for(user)
            )
            sync_db.commit()
        except CstCandidateOpError as exc:
            sync_db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    record_steward_audit_sync(
        user,
        action="resolve",
        importer="cst",
        import_job_id=job_id,
        candidate_id=candidate_id,
        target_id=body.entity_id,
        payload=result if isinstance(result, dict) else None,
    )
    return result


@router.get("/jobs/{job_id}/cst-recheck-preview")
def cst_recheck_preview(job_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.imports.cst_residual_recheck import CstRecheckError, build_cst_residual_preview

    with SessionLocal() as db:
        # The session's after_begin listener runs a query to bind product-line permissions.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
        job = _get_cst_job_sync(db, job_id)
        if job.tenant_id != tenant_id_from_user(user):
            raise HTTPException(status_code=404, detail="Import job not found")
        if job.status == "running":
            raise HTTPException(status_code=409, detail="This import is already running.")
        try:
            return build_cst_residual_preview(db, job).preview
        except CstRecheckError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


class CstLoadBody(BaseModel):
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/jobs/{job_id}/cst-revalidate", status_code=200, dependencies=_STEWARD_WRITE)
def cst_revalidate_assigned_rows(job_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Validate assigned rows: run the job's Validate again in the worker after customer decisions.

    Validate resolves each row through the feed's aliases and this job's decisions, with that
    customer's article aliases, locations, VAT and listing seeds. Steward product and location
    mappings are kept. Only a validated (not yet loaded) job: its staging lines are rebuilt.
    """
    with SessionLocal() as sync_db:
        job = sync_db.scalar(
            select(ImportJob).where(ImportJob.id == job_id, where_tenant(ImportJob.tenant_id, user)).with_for_update()
        )
        if job is None or job.template_slug != CST_TEMPLATE_SLUG:
            raise HTTPException(status_code=404, detail="Import job not found")
        if (job.status or "").strip().lower() == "running":
            raise HTTPException(status_code=409, detail="This import is already running. Wait for it to finish.")
        if "raw_customer_token" not in (job.field_mapping or {}).values():
            raise HTTPException(status_code=409, detail="This job's feed has a fixed customer.")
        if (job.stage or "").strip() != "validated":
            raise HTTPException(
                status_code=409,
                detail="Only a validated job can be validated again. Customer decisions apply to the feed's next file.",
            )
        # Claim the run under the same row lock (review N2/N3): a second click gets 409 instead of
        # failing the job, and the job is running from here, so candidate edits are refused until
        # Validate finishes and no decision is made during the run and lost when it clears the flag.
        from app.services.imports.import_pipeline_dispatch_claim import (
            PipelineDispatchBusyError,
            claim_import_pipeline_dispatch_sync,
            pipeline_dispatch_conflict_message,
        )

        try:
            claim_import_pipeline_dispatch_sync(sync_db, job_id)
        except PipelineDispatchBusyError:
            sync_db.rollback()
            raise HTTPException(status_code=409, detail=pipeline_dispatch_conflict_message(job_id)) from None
        sync_db.commit()
    return _dispatch_cst_upload_job(job_id, claimed=True)


@router.post("/jobs/{job_id}/cst-load", status_code=200, dependencies=_STEWARD_WRITE)
def cst_load_matched_rows(
    job_id: int, body: CstLoadBody | None = None, user: dict = Depends(get_current_user)
) -> dict[str, Any]:
    """The sell-through wizard's Apply step (N-0111), dispatched as shipment / DSI apply are.

    Marks the job running, hands ``imports.cst_apply`` to the worker and returns ``{async, task_id}``
    at once (no long write in the request). The worker loads every matched row not loaded yet
    (steward-mapped rows included) and moves the job to ``loaded``. A job already loaded can be
    applied again: only rows matched since are written.
    """
    from app.services.imports.cst_apply_sync import run_cst_apply_sync
    from app.services.imports.import_job_background_metadata import persist_pipeline_queued_at

    preview_token = body.preview_token if body else None
    recheck_task_id = str(uuid.uuid4()) if preview_token else None
    with SessionLocal() as sync_db:
        job = sync_db.scalar(
            select(ImportJob).where(ImportJob.id == job_id, where_tenant(ImportJob.tenant_id, user))
            .with_for_update()
        )
        if job is None or job.template_slug != CST_TEMPLATE_SLUG:
            raise HTTPException(status_code=404, detail="Import job not found")
        if (job.status or "").strip().lower() == "running":
            raise HTTPException(
                status_code=409,
                detail={"error": "job_running", "message": "This import is already running. Wait for it to finish."},
            )
        if (job.stage or "").strip() not in ("validated", "loaded"):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "invalid_job_stage",
                    "message": f"Job must be validated to apply; current stage is {job.stage!r}.",
                },
            )
        if preview_token and job.stage != "loaded":
            raise HTTPException(status_code=409, detail="Re-check is available for a loaded sell-through job.")
        if (job.staged_metadata or {}).get("cst_group_intake"):
            raise HTTPException(status_code=409, detail="This job used the former group upload. Use Retry workbook on the job.")
        if (job.staged_metadata or {}).get("cst_customer_decisions_pending") and job.stage == "validated":
            raise HTTPException(status_code=409, detail="Customer assignments changed. Use Validate assigned rows first.")
        job.status = "running"
        persist_pipeline_queued_at(sync_db, job)
        if recheck_task_id:
            set_task_slot_on_job(job, SLOT_MAIN, task_id=recheck_task_id)
        sync_db.commit()

    dispatch_options = {}
    if recheck_task_id:
        dispatch_options = {"task_args": (preview_token, recheck_task_id), "task_id": recheck_task_id}

    def run_apply(db: Session, jid: int) -> dict[str, Any]:
        if recheck_task_id:
            return run_cst_apply_sync(db, jid, preview_token=preview_token, preview_task_id=recheck_task_id)
        return run_cst_apply_sync(db, jid)

    dispatched, task_id = enqueue_import_worker_task(
        job_id,
        task_name="imports.cst_apply",
        log_label="CST apply",
        in_process_thread_name=f"cst-apply-{job_id}",
        sync_work=run_apply if recheck_task_id else run_cst_apply_sync,
        **dispatch_options,
    )
    if dispatched and task_id and not recheck_task_id:
        with SessionLocal() as meta_db:
            j_meta = meta_db.get(ImportJob, job_id)
            if j_meta is not None:
                set_task_slot_on_job(j_meta, SLOT_MAIN, task_id=task_id)
                meta_db.commit()
    record_steward_audit_sync(
        user, action="cst_recheck_apply" if recheck_task_id else "cst_apply",
        importer="cst", import_job_id=job_id, payload={"task_id": task_id}
    )
    with SessionLocal() as sync_db:
        j = sync_db.get(ImportJob, job_id)
        return {
            "async": bool(dispatched),
            "task_id": task_id,
            "import_job_id": job_id,
            "status": j.status if j else None,
            "stage": j.stage if j else None,
        }


@router.post("/jobs/{job_id}/cst-candidates/{candidate_id}/ignore", status_code=200, dependencies=_STEWARD_WRITE)
def ignore_cst_candidate(
    job_id: int,
    candidate_id: int,
    user: dict = Depends(get_current_user),
):
    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        try:
            result = ignore_cst_candidate_sync(sync_db, job_id, candidate_id)
            sync_db.commit()
        except CstCandidateOpError as exc:
            sync_db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    record_steward_audit_sync(
        user,
        action="ignore",
        importer="cst",
        import_job_id=job_id,
        candidate_id=candidate_id,
    )
    return result


@router.post("/jobs/{job_id}/cst-candidates/{candidate_id}/restore", status_code=200, dependencies=_STEWARD_WRITE)
def restore_cst_candidate(
    job_id: int,
    candidate_id: int,
    user: dict = Depends(get_current_user),
):
    """Bring an ignored code back: it needs a match again. Nothing is matched or loaded."""
    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        try:
            result = restore_cst_candidate_sync(sync_db, job_id, candidate_id, actor=actor_label_for(user))
            record_steward_audit_sync(
                user, action="restore", importer="cst", import_job_id=job_id, candidate_id=candidate_id, db=sync_db,
            )
            sync_db.commit()
        except CstCandidateOpError as exc:
            sync_db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return result


class CstStewardBulkBody(BaseModel):
    action: str = Field(..., min_length=1)
    candidate_ids: list[int] = Field(..., min_length=1)
    product_id: int | None = Field(default=None, ge=1)
    notes: str | None = None
    raw_token: str | None = None
    confirm_ineligible_product: bool | None = None
    audit_note: str | None = None


@router.post("/jobs/{job_id}/cst-steward-bulk-preview", status_code=200, dependencies=_STEWARD_WRITE)
def cst_steward_bulk_preview(
    job_id: int, body: CstStewardBulkBody, user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.imports.cst_steward_bulk import preview_cst_steward_bulk

    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        try:
            return preview_cst_steward_bulk(
                sync_db,
                job_id,
                action=body.action,
                candidate_ids=body.candidate_ids,
                product_id=body.product_id,
            )
        except CstCandidateOpError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/jobs/{job_id}/cst-steward-bulk-apply", status_code=200, dependencies=_STEWARD_WRITE)
def cst_steward_bulk_apply(
    job_id: int,
    body: CstStewardBulkBody,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.imports.cst_steward_bulk import apply_cst_steward_bulk

    if body.action == "ignore":
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Use async bulk ignore for CST ignore action",
                "code": "use_async_bulk_ignore",
            },
        )
    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id, user)
        try:
            result = apply_cst_steward_bulk(
                sync_db,
                job_id,
                action=body.action,
                candidate_ids=body.candidate_ids,
                product_id=body.product_id,
                actor=actor_label_for(user),
            )
            sync_db.commit()
        except CstCandidateOpError as exc:
            sync_db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    record_steward_audit_sync(
        user,
        action="bulk_apply",
        importer="cst",
        import_job_id=job_id,
        target_id=body.product_id,
        payload={"action": body.action, "result": result},
    )
    return result


@router.post("/jobs/{job_id}/cst-steward-bulk-ignore/apply-async", status_code=202, dependencies=_STEWARD_WRITE)
def cst_steward_bulk_ignore_apply_async(
    job_id: int,
    body: CstStewardBulkBody,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.imports.cst_steward_bulk_enqueue import (
        TASK_CST_BULK_IGNORE,
        enqueue_cst_bulk_task,
        run_cst_bulk_ignore_sync,
    )
    from app.services.imports.import_background_slots import SLOT_CST_BULK

    with SessionLocal() as sync_db:
        job = _get_cst_job_sync(sync_db, job_id, user)
    payload = {"candidate_ids": body.candidate_ids, "notes": body.notes}
    task_id, async_poll = enqueue_cst_bulk_task(
        task_name=TASK_CST_BULK_IGNORE,
        job_id=job_id,
        payload=payload,
        run_sync=lambda: run_cst_bulk_ignore_sync(job_id, payload),
        dev_prefix="cst-bulk-ignore",
    )
    with SessionLocal() as sync_db:
        job = _get_cst_job_sync(sync_db, job_id)
        set_task_slot_on_job(
            job,
            SLOT_CST_BULK,
            task_id=task_id,
            async_poll=async_poll,
            label=f"Ignoring CST candidates (job {job_id})",
        )
        sync_db.commit()
    record_steward_audit_sync(
        user,
        action="bulk_ignore_enqueue",
        importer="cst",
        import_job_id=job_id,
        payload={"candidate_count": len(body.candidate_ids), "task_id": task_id},
    )
    return {"import_job_id": job_id, "task_id": task_id, "async_poll": async_poll, "async": True}


@router.get("/jobs/{job_id}/cst-steward-bulk-task/{task_id}", status_code=200)
def cst_steward_bulk_task_status(job_id: int, task_id: str) -> dict[str, Any]:
    from app.services.imports.cst_steward_bulk_enqueue import dev_cst_bulk_task_results
    from app.services.imports.import_background_slots import SLOT_CST_BULK

    with SessionLocal() as sync_db:
        _get_cst_job_sync(sync_db, job_id)

    dev_store = dev_cst_bulk_task_results()
    if task_id in dev_store:
        entry = dev_store[task_id]
        state = str(entry.get("state") or "PENDING").upper()
        if state in ("SUCCESS", "FAILURE"):
            with SessionLocal() as sync_db:
                job = _get_cst_job_sync(sync_db, job_id)
                clear_task_slot_on_job(job, SLOT_CST_BULK)
                sync_db.commit()
        out: dict[str, Any] = {
            "import_job_id": job_id,
            "task_id": task_id,
            "state": state,
        }
        if state == "FAILURE":
            out["error"] = entry.get("error") or "CST bulk task failed"
        else:
            out["result"] = entry.get("result")
        return out

    async_result = celery_app.AsyncResult(task_id)
    state = str(async_result.state or "PENDING").upper()
    out = {"import_job_id": job_id, "task_id": task_id, "state": state}
    if state == "SUCCESS":
        out["result"] = async_result.result
        with SessionLocal() as sync_db:
            job = _get_cst_job_sync(sync_db, job_id)
            clear_task_slot_on_job(job, SLOT_CST_BULK)
            sync_db.commit()
    elif state == "FAILURE":
        out["error"] = str(async_result.result)[:800] if async_result.result else "CST bulk task failed"
        with SessionLocal() as sync_db:
            job = _get_cst_job_sync(sync_db, job_id)
            clear_task_slot_on_job(job, SLOT_CST_BULK)
            sync_db.commit()
    elif state == "PROGRESS" and isinstance(async_result.info, dict):
        out.update(async_result.info)
    return out


CST_TEMPLATE_SLUG = "customer_sell_through"


def _get_cst_job_sync(db: Session, job_id: int, user: dict | None = None) -> ImportJob:
    job = db.get(ImportJob, job_id)
    if (
        job is None or (job.template_slug or "") != CST_TEMPLATE_SLUG
        or (user is not None and job.tenant_id != tenant_id_from_user(user))
    ):
        raise HTTPException(status_code=404, detail="Import job not found")
    return job


def _cst_resolution_plan_task_id(job: ImportJob) -> str | None:
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    slot = meta.get("cst_resolution_plan_task")
    if not isinstance(slot, dict):
        return None
    tid = slot.get("task_id")
    return tid.strip() if isinstance(tid, str) and tid.strip() else None


def _assert_cst_resolution_plan_dispatch_allowed(job: ImportJob) -> None:
    """409 guard — block plan compute/apply while pipeline (SLOT_MAIN) or another plan task runs."""
    if (job.status or "").strip().lower() == "running":
        state = read_main_celery_state(job)
        if state is not None and state in ACTIVE_CELERY_STATES:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "cst_pipeline_busy",
                    "message": f"CST import process is already running for job {job.id}.",
                },
            )

    tid = _cst_resolution_plan_task_id(job)
    if tid:
        from app.services.imports.background_tasks import read_celery_with_timeout

        try:
            state, _info = read_celery_with_timeout(tid, timeout_s=2.0)
        except Exception:
            state = None
        if state in ACTIVE_CELERY_STATES:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "cst_resolution_plan_busy",
                    "message": f"A CST resolution plan task is already in flight for job {job.id}.",
                },
            )


def _write_cst_resolution_plan_slot(job_id: int, task_id: str, *, async_poll: bool, label: str) -> None:
    with SessionLocal() as meta_db:
        job = meta_db.get(ImportJob, job_id)
        if job is not None:
            set_task_slot_on_job(
                job, SLOT_CST_RESOLUTION_PLAN, task_id=task_id, async_poll=async_poll, label=label
            )
            meta_db.commit()


def _clear_cst_resolution_plan_slot(job_id: int) -> None:
    with SessionLocal() as sess:
        job = sess.get(ImportJob, job_id)
        if job is not None:
            clear_task_slot_on_job(job, SLOT_CST_RESOLUTION_PLAN)
            sess.commit()


class CstResolutionPlanGenerateBody(BaseModel):
    candidate_ids: list[int] | None = None


class CstResolutionPlanApplyBody(BaseModel):
    candidate_ids: list[int] = Field(min_length=1)


@router.post("/jobs/{job_id}/cst-resolution-plan", status_code=200, dependencies=_STEWARD_WRITE)
def cst_resolution_plan_generate(
    job_id: int, body: CstResolutionPlanGenerateBody, user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Synchronous CST resolution-plan generation — small jobs / tests."""
    from app.services.imports.cst_resolution_plan import build_cst_resolution_plan_sync

    with SessionLocal() as db:
        try:
            _get_cst_job_sync(db, job_id, user)
            return build_cst_resolution_plan_sync(db, job_id, candidate_ids=body.candidate_ids)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/cst-resolution-plan/compute-async", status_code=202, dependencies=_STEWARD_WRITE)
def cst_resolution_plan_compute_async(
    job_id: int,
    body: CstResolutionPlanGenerateBody,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    with SessionLocal() as s:
        job = _get_cst_job_sync(s, job_id, user)
        _assert_cst_resolution_plan_dispatch_allowed(job)

    payload = {"candidate_ids": list(body.candidate_ids) if body.candidate_ids else None}
    from app.services.imports.cst_resolution_plan_enqueue import (
        TASK_CST_RESOLUTION_PLAN_COMPUTE,
        enqueue_cst_resolution_plan_task,
        run_cst_resolution_plan_compute_sync,
    )

    task_id, async_poll = enqueue_cst_resolution_plan_task(
        task_name=TASK_CST_RESOLUTION_PLAN_COMPUTE,
        job_id=job_id,
        payload=payload,
        run_sync=lambda: run_cst_resolution_plan_compute_sync(job_id, payload),
        dev_prefix="cst-plan-compute",
    )
    _write_cst_resolution_plan_slot(
        job_id, task_id, async_poll=async_poll, label="Computing CST resolution plan…"
    )
    return {"import_job_id": job_id, "task_id": task_id, "async_poll": async_poll, "async": True}


@router.post("/jobs/{job_id}/cst-resolution-plan/apply-async", status_code=202, dependencies=_STEWARD_WRITE)
def cst_resolution_plan_apply_async(
    job_id: int,
    body: CstResolutionPlanApplyBody,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Apply ready CST resolution-plan rows — per-candidate own target (never bulk single-target)."""
    with SessionLocal() as s:
        job = _get_cst_job_sync(s, job_id, user)
        _assert_cst_resolution_plan_dispatch_allowed(job)

    payload = {
        "candidate_ids": [int(x) for x in body.candidate_ids],
        "actor": actor_label_for(user),
    }
    from app.services.imports.cst_resolution_plan_enqueue import (
        TASK_CST_RESOLUTION_PLAN_APPLY,
        enqueue_cst_resolution_plan_task,
        run_cst_resolution_plan_apply_sync,
    )

    task_id, async_poll = enqueue_cst_resolution_plan_task(
        task_name=TASK_CST_RESOLUTION_PLAN_APPLY,
        job_id=job_id,
        payload=payload,
        run_sync=lambda: run_cst_resolution_plan_apply_sync(job_id, payload),
        dev_prefix="cst-plan-apply",
    )
    _write_cst_resolution_plan_slot(
        job_id, task_id, async_poll=async_poll, label="Applying CST resolution plan…"
    )
    return {"import_job_id": job_id, "task_id": task_id, "async_poll": async_poll, "async": True}


@router.get("/jobs/{job_id}/cst-resolution-plan-task/{task_id}", status_code=200)
def cst_resolution_plan_task_status(job_id: int, task_id: str) -> dict[str, Any]:
    """Poll a CST resolution-plan Celery task (or dev in-process / sync fallback) state + result."""
    from app.services.imports.cst_resolution_plan_enqueue import dev_cst_resolution_plan_task_results

    dev_store = dev_cst_resolution_plan_task_results()
    dev_hit = dev_store.get(task_id)
    if dev_hit is not None:
        state = dev_hit.get("state", "SUCCESS")
        if state in ("SUCCESS", "FAILURE"):
            dev_store.pop(task_id, None)
        out: dict[str, Any] = {"import_job_id": job_id, "task_id": task_id, "state": state}
        if state == "SUCCESS":
            out["result"] = dev_hit.get("result")
        else:
            out["error"] = dev_hit.get("error")
        if state in ("SUCCESS", "FAILURE"):
            _clear_cst_resolution_plan_slot(job_id)
        return out

    from celery.result import AsyncResult

    result = AsyncResult(task_id, app=celery_app)
    task_state = result.state
    info = result.info
    progress: dict[str, Any] = {"import_job_id": job_id, "task_id": task_id, "state": task_state}
    if task_state == "PROGRESS" and isinstance(info, dict):
        progress["phase"] = info.get("phase")
        progress["phase_label"] = info.get("phase_label")
        progress["current_row"] = info.get("current_row", 0)
        progress["total_rows"] = info.get("total_rows", 0)
        progress["pct"] = info.get("pct", 0)
    elif task_state == "SUCCESS":
        progress["result"] = result.result if isinstance(result.result, dict) else None
    elif task_state == "FAILURE":
        progress["error"] = str(info)[:800] if info is not None else "Task failed"

    if task_state in ("SUCCESS", "FAILURE", "REVOKED"):
        _clear_cst_resolution_plan_slot(job_id)

    return progress
