"""CPOR historical import API — validate, steward resolve, async apply (H2)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import get_settings
from app.core.dev_celery_logging import DEV_CELERY_LOGGER
from app.core.security import Role, get_current_user, require_roles
from app.db.session_sync import SessionLocal
from app.models.cpor_historical import CporHistoricalMappingProfile, ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.utils.json_safe import to_jsonable
from app.services.steward_audit import record_steward_audit_sync
from app.services.cpor.historical_import.apply_sync import ALREADY_RUNNING_MESSAGE, run_cpor_historical_apply_sync
from app.services.cpor.historical_import import product_versions
from app.services.cpor.historical_import.bulk_steward import (
    CREATE_ACTIONS,
    CporBulkStewardBody,
    apply_bulk,
    preview_bulk,
)
from app.services.cpor.historical_import.case_reasons import group_by_reason, sort_cases
from app.services.cpor.historical_import.case_state import account_for_file, ignored_cases
from app.services.cpor.historical_import.ignored_names import ignored_names, left_out_by_person, store_of
from app.services.cpor.historical_import.history_store import shared_history
from app.services.cpor.historical_import.job_view import (
    LIST_CHANGED,
    current_revision,
    load_job_view,
    shown_view,
)
from app.services.cpor.historical_import.matched_names import (
    UndoMatchesBody,
    matched_names,
    preview_undo,
    undo_matches,
)
from app.services.cpor.historical_import.pipeline import ensure_default_mapping_profile
from app.services.cpor.historical_import.provisional_parties import REMEMBER, _historical_source
from app.services.cpor.historical_import.resolution_plan import build_cpor_historical_resolution_plan_sync
from app.services.cpor.historical_import.resolve import (
    previous_product_reviews,
    map_staging_tokens,
    plan_class_counts,
)
from app.services.cpor.historical_import.token_surrogate import load_token_surrogate_ids
from app.services.imports.distributor_sales_inventory import _norm_key
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from app.services.imports.provisional_entity_identity import customer_source_token_alias_key
from app.services.imports.import_background_slots import (
    SLOT_CPOR_RESOLUTION_PLAN,
    SLOT_MAIN,
    clear_task_slot_on_job,
    set_task_slot_on_job,
)
from app.services.imports.import_dispatch import enqueue_import_worker_task
from app.services.imports.import_job_background_metadata import ACTIVE_CELERY_STATES, read_main_celery_state
from app.services.imports.import_pipeline_dispatch_claim import (
    PipelineDispatchBusyError,
    claim_import_pipeline_dispatch,
    claim_import_pipeline_dispatch_sync,
)
from app.ingestion.pipeline import process_import_job_sync
from app.services.task_run_ledger import (
    ENTITY_IMPORT_JOB,
    TRANSPORT_BROKER,
    TRANSPORT_INLINE_SYNC,
    TRANSPORT_IN_PROCESS_THREAD,
    create_queued_task_run,
    run_inline_with_ledger,
    spawn_in_process_thread_with_ledger,
)
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)
NOTHING_TO_LOAD = "Every case of this file that can load is loaded. Nothing was started."

router = APIRouter()

# N-0038 kept these writes ADMIN-only. Warren 11 Dec 2026: CPOR historical cases are an Import Centre
# type that planners keep (per-type permission), with stewards and admins as for every import.
# Viewers stay out. GETs remain authentication-only (reads).
_require_cpor_historical_writer = require_roles(Role.ADMIN, Role.STEWARD, Role.PLANNER)

TEMPLATE_SLUG = "cpor_historical_cases"


_REMEMBER = Field(default=False, validation_alias=AliasChoices("remember_name", "remember_customer"))


class PreviousProduct(BaseModel):
    product_id: int = Field(gt=0)
    row_count: int = Field(gt=0)


class MapTokenBody(BaseModel):
    previous_product: PreviousProduct | None = None
    #: ``remember_customer`` is what a page opened before this change still sends.
    remember_name: bool = _REMEMBER
    entity: Literal["product", "customer", "distributor"]
    token: str = Field(min_length=1, max_length=256)
    dim_id: int = Field(gt=0)


class ReviewedPartyTarget(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    dim_id: int = Field(gt=0)
    row_count: int = Field(gt=0)


class ReviewedPartyBatch(BaseModel):
    #: ``remember_customer`` is what a page opened before this change still sends.
    remember_name: bool = _REMEMBER
    entity: Literal["customer", "distributor"]
    reviewed: list[ReviewedPartyTarget] = Field(min_length=1, max_length=100)
    confirm: Literal[True]


class ApplyBody(BaseModel):
    confirm: bool = False
    #: ``revision`` of the summary the person saw. Without it the list may be old, so it is refused.
    revision: str | None = Field(default=None, max_length=64)


class ResolutionPlanGenerateBody(BaseModel):
    candidate_ids: list[int] | None = None


class ResolutionPlanApplyBody(BaseModel):
    expected_targets: dict[str, int] | None = None
    #: Rows shown per plan row, so a plan that changed meanwhile is refused, not half applied.
    expected_rows: dict[str, int] | None = None
    candidate_ids: list[int] = Field(min_length=1)
    #: As in :class:`ApplyBody`. Checked again by the worker just before it writes.
    revision: str | None = Field(default=None, max_length=64)


class VersionChoice(BaseModel):
    """One version for exactly the rows a person saw."""

    token: str = Field(min_length=1, max_length=256)
    product_id: int = Field(gt=0)
    line_ids: list[int] = Field(min_length=1, max_length=20000)
    #: How many of these rows have a suggestion for another version, as the person was shown.
    other_rows: int | None = Field(default=None, ge=0)


class VersionChoicesBody(BaseModel):
    choices: list[VersionChoice] = Field(min_length=1, max_length=500)
    confirm: Literal[True]
    #: Sent when the choices come from the list of suggestions, which must still be current.
    revision: str | None = Field(default=None, max_length=64)


class UndoVersionsBody(BaseModel):
    batch: str = Field(min_length=8, max_length=64)
    confirm: Literal[True]


def _get_job_sync(db: Session, job_id: int) -> ImportJob:
    job = db.get(ImportJob, job_id)
    if job is None or (job.template_slug or "") != TEMPLATE_SLUG:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    return job


def _actor(user: dict) -> str:
    email = user.get("email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    name = user.get("display_name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    raw = user.get("id")
    ident = str(raw).strip() if raw is not None else ""
    if not ident:
        raise HTTPException(status_code=500, detail="Authenticated user missing id")
    return ident


SLOT_CPOR_META_KEY = "cpor_resolution_plan_task"


def _cpor_resolution_plan_task_id(job: ImportJob) -> str | None:
    meta = job.staged_metadata if isinstance(job.staged_metadata, dict) else {}
    slot = meta.get(SLOT_CPOR_META_KEY)
    if not isinstance(slot, dict):
        return None
    tid = slot.get("task_id")
    return tid.strip() if isinstance(tid, str) and tid.strip() else None


PLAN_COMPUTE_LABEL = "Computing CPOR resolution plan…"
PLAN_APPLY_LABEL = "Applying CPOR resolution plan…"


def _refuse_old_list(db: Session, job_id: int, revision: str | None) -> None:
    """409 unless the staged rows are still the ones the person saw."""
    if not revision:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "list_revision_required",
                "message": "This page is from before an update. Reload it, check the list, then try again.",
            },
        )
    if current_revision(db, job_id) != revision:
        raise HTTPException(status_code=409, detail={"error": "list_changed", "message": LIST_CHANGED})


def _assert_cpor_resolution_plan_dispatch_allowed(job: ImportJob, *, saving: bool = False) -> None:
    """409 guard (Unit C, D-013 dispatch-claim) — block a new plan compute/apply while case
    validate/apply (SLOT_MAIN) or another resolution-plan task (SLOT_CPOR_RESOLUTION_PLAN) is
    already in flight for this job. Concurrent writers to the same staging rows would race.

    ``saving``: one person's save. A plan being worked out only reads, so it does not stand in the way.
    """
    if (job.status or "").strip().lower() == "running":
        state = read_main_celery_state(job)
        if state is not None and state in ACTIVE_CELERY_STATES:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "cpor_pipeline_busy",
                    "message": f"Historical CPOR validate/apply is already running for job {job.id}.",
                },
            )

    tid = _cpor_resolution_plan_task_id(job)
    if tid and saving and (job.staged_metadata or {})[SLOT_CPOR_META_KEY].get("label") == PLAN_COMPUTE_LABEL:
        return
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
                    "error": "cpor_resolution_plan_busy",
                    "message": f"A CPOR resolution plan task is already in flight for job {job.id}.",
                },
            )


def _write_cpor_resolution_plan_slot(job_id: int, task_id: str, *, async_poll: bool, label: str) -> None:
    """Record the CPOR resolution-plan Celery task on the job (own slot, never SLOT_MAIN)."""
    with SessionLocal() as meta_db:
        job = meta_db.get(ImportJob, job_id)
        if job is not None:
            set_task_slot_on_job(
                job, SLOT_CPOR_RESOLUTION_PLAN, task_id=task_id, async_poll=async_poll, label=label
            )
            meta_db.commit()


def _clear_cpor_resolution_plan_slot(job_id: int) -> None:
    with SessionLocal() as sess:
        job = sess.get(ImportJob, job_id)
        if job is not None:
            clear_task_slot_on_job(job, SLOT_CPOR_RESOLUTION_PLAN)
            sess.commit()


def dispatch_cpor_apply(
    job_id: int, *, task_name: str, run: Callable[[int], Any], label: str
) -> tuple[bool, str | None]:
    """Hand an apply to the worker. Without a broker: a thread in development, else in the request."""

    def queued(prefix: str | None, transport: str, task_id: str | None = None) -> str:
        run_id = task_id or f"{prefix}-{uuid.uuid4().hex}"
        create_queued_task_run(
            task_run_id=run_id, task_name=task_name, entity_type=ENTITY_IMPORT_JOB, entity_id=job_id,
            transport=transport,
        )
        return run_id

    try:
        result = celery_app.send_task(task_name, args=[job_id], ignore_result=True)
        queued(None, TRANSPORT_BROKER, str(result.id))
        return True, result.id
    except Exception:
        logger.exception("%s apply: Celery enqueue failed job_id=%s", label, job_id)
        if get_settings().cip_dev_celery_dispatch == "in_process_thread":
            DEV_CELERY_LOGGER.warning(
                "ENQUEUE: %s apply job_id=%s — in-process thread after broker failure.", label, job_id
            )
            spawn_in_process_thread_with_ledger(
                task_run_id=queued("thread", TRANSPORT_IN_PROCESS_THREAD),
                thread_name=f"{label.lower().replace(' ', '-')}-apply-{job_id}",
                target=lambda: run(job_id),
            )
            return True, None
        run_inline_with_ledger(queued("inline", TRANSPORT_INLINE_SYNC), lambda: run(job_id))
        return False, None


def _dispatch_cpor_historical_apply(job_id: int) -> tuple[bool, str | None]:
    return dispatch_cpor_apply(
        job_id, task_name="imports.cpor_historical_apply", run=run_cpor_historical_apply_sync, label="Historical CPOR"
    )


@router.get("/historical-import/profiles")
async def list_mapping_profiles(
    db: Annotated[AsyncSession, Depends(get_db)],
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    # Ensure default exists via sync (seed)
    with SessionLocal() as sdb:
        ensure_default_mapping_profile(sdb)
        sdb.commit()
    rows = (
        await db.scalars(select(CporHistoricalMappingProfile).order_by(CporHistoricalMappingProfile.id))
    ).all()
    return {
        "profiles": [
            {
                "id": r.id,
                "profile_code": r.profile_code,
                "display_name": r.display_name,
                "header_row_index": r.header_row_index,
                "sheet_roles_json": r.sheet_roles_json,
                "column_map_json": r.column_map_json,
                "value_maps_json": r.value_maps_json,
                "is_default": r.is_default,
            }
            for r in rows
        ]
    }


class FieldMappingBody(BaseModel):
    """Header -> field for the job's file (Import Centre column-mapping step)."""

    mapping: dict[str, str]


def _historical_mapping_state(db: Session, job: ImportJob) -> dict[str, Any]:
    from app.services.cpor.historical_import.parser import read_historical_headers
    from app.services.cpor.historical_import.pipeline import _profile_for_job
    from app.services.cpor.historical_import.profile_defaults import FIELD_LABELS, normalize_header
    from app.services.cpor.import_column_choice import load_job_file_bytes, mapping_state_payload

    ensure_default_mapping_profile(db)
    profile = _profile_for_job(db, job)
    data = load_job_file_bytes(db, int(job.id))
    if data is None:
        raise HTTPException(status_code=409, detail={"error": "no_file", "message": "This job has no stored file."})
    try:
        sheets = read_historical_headers(data, profile=profile)
    except Exception as exc:  # unreadable workbook: same failure validate would report
        raise HTTPException(
            status_code=422,
            detail={"error": "unreadable_workbook", "message": f"The workbook could not be read: {exc}"},
        ) from exc
    return mapping_state_payload(
        job, sheets=sheets, profile=profile, field_labels=FIELD_LABELS, normalize=normalize_header
    )


@router.get("/historical-import/jobs/{job_id}/mapping-state")
def historical_mapping_state(
    job_id: int,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """File headers, samples and the column each field reads (before validate)."""
    with SessionLocal() as db:
        job = _get_job_sync(db, job_id)
        out = _historical_mapping_state(db, job)
        db.commit()
        return out


@router.put("/historical-import/jobs/{job_id}/field-mapping")
def historical_field_mapping(
    job_id: int,
    body: FieldMappingBody,
    _user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """Save the job's header -> field choice; validate reads the profile with it."""
    from app.services.cpor.import_column_choice import (
        COLUMN_CHOICE_KEY,
        column_choice_editable,
        column_choice_errors,
    )

    with SessionLocal() as db:
        job = _get_job_sync(db, job_id)
        if not column_choice_editable(job):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "mapping_locked",
                    "message": "This file was validated with its mapping. Upload the file again to change it.",
                },
            )
        state = _historical_mapping_state(db, job)
        choice = {str(h): str(c) for h, c in body.mapping.items() if str(c).strip()}
        errors = column_choice_errors(
            choice,
            headers=state["file_headers"],
            fields=[t["value"] for t in state["targets"]],
            required=state["required_fields"],
        )
        if errors:
            raise HTTPException(status_code=400, detail={"error": "mapping_invalid", "blocking_errors": errors})
        # Lock the row (the validate dispatch claims it the same way) and re-check before writing.
        db.refresh(job, with_for_update=True)
        if not column_choice_editable(job):
            raise HTTPException(
                status_code=409,
                detail={"error": "mapping_locked", "message": "Validation has started on this file."},
            )
        meta = dict(job.staged_metadata or {})
        meta[COLUMN_CHOICE_KEY] = choice
        job.staged_metadata = to_jsonable(meta)
        db.flush()
        out = _historical_mapping_state(db, job)
        db.commit()
        return out


@router.get("/historical-import/jobs/{job_id}/summary")
def historical_job_summary(
    job_id: int,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    with SessionLocal() as db:
        job = _get_job_sync(db, job_id)
        view = load_job_view(db, job)
        # Copies: the shortened groups below must not reach the kept result.
        unresolved = {k: [dict(c) for c in found] for k, found in view.candidates.items()}
        checks = view.checks
        reasons: dict[str, list[str]] = {}
        for code, check in checks.items():
            for reason in check.blockers:
                reasons.setdefault(reason, []).append(code)
        version_levels = product_versions.level_totals(unresolved["product"])
        medium_versions, remaining_versions = product_versions.shorten_groups(unresolved["product"])
        hist = (job.staged_metadata or {}).get("cpor_historical") or {}
        applied = hist.get("apply") or {}
        stand = sort_cases(applied, checks)
        in_cip = stand["loaded"] + stand["update"]
        cases_left_out, cases_partly = ignored_cases(view.staged)
        ignored = ignored_names(
            view.staged,
            load_token_surrogate_ids(db, job_id=job_id) if any(map(left_out_by_person, view.staged)) else {},
        )
        return {
            "id": job.id,
            "stage": job.stage,
            "status": job.status,
            "file_name": job.file_name,
            "staging_count": len(view.staged),
            # The plan is made from the same candidates, so suggestions and totals always agree.
            "plan": view.plan,
            # Sent back when applying: a list that is no longer current is refused.
            "revision": view.revision,
            # Reuse the complete result already computed here for small worklists.
            # Larger jobs retain server-side pagination and classification filters.
            "candidate_snapshot": unresolved if sum(map(len, unresolved.values())) <= 500 else None,
            "unresolved_counts": {k: len(v) for k, v in unresolved.items()},
            "plan_class_counts": plan_class_counts(unresolved),
            "version_levels": version_levels,
            # Always sent: a large job has no candidate snapshot to find them in.
            "medium_versions": medium_versions,
            # Rows of shared names without a suggestion, one line per name.
            "remaining_versions": remaining_versions,
            "automatic_versions": product_versions.automatic_batches(job, view.rows),
            # Every case is in one: in CIP already, in CIP and apply settles it, would load now, cannot load.
            "cases_loaded": len(stand["loaded"]),
            "cases_to_update": len(stand["update"]),
            "cases_ready": len(stand["ready"]),
            "cases_blocked": len(stand["held"]),
            "case_blockers": reasons,
            "held_notes": {code: c.notes for code, c in checks.items() if c.blockers and c.notes},
            # Notes by reason, so nobody reads the cases one by one.
            "loaded_checks": group_by_reason(db, applied, checks, in_cip),
            "ready_checks": group_by_reason(db, applied, checks, stand["ready"]),
            # Names a person left out, to bring back, and what that does to the cases.
            "ignored": {"names": ignored, "cases_left_out": cases_left_out, "cases_partly": cases_partly},
            # Every row of the file, by what happens to it when the ready cases are applied.
            "file_account": account_for_file(view.staged, set(stand["ready"]), set(in_cip)),
            "previous_products": list(view.reviews.values()),
            "cpor_historical": hist,
        }


@router.get("/historical-import/jobs/{job_id}/candidates")
def historical_candidates(
    job_id: int,
    entity: Annotated[Literal["product", "customer", "distributor"], Query()] = "product",
    plan_class: Annotated[
        Literal["ready_to_map", "ambiguous_eligible", "needs_review", "no_match"] | None, Query()
    ] = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1, le=5000)] = None,
    revision: Annotated[str | None, Query(max_length=64)] = None,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Steward candidates for one entity tab (Unit C S12 server pagination, S9 plan_class filter).

    ``plan_class`` filters the returned page server-side (avoids the queue-chip collision from
    client-side filtering a truncated page). ``counts`` / ``plan_class_counts`` always reflect
    the *full* unfiltered/unpaginated set so queue chips stay correct regardless of the current
    page. When ``limit`` is omitted, all matching rows are returned (byte-compatible with the
    pre-Unit-C response) — pass ``skip``/``limit`` to opt into pagination.

    ``revision`` (from the summary) reads the pages of the result that summary came from, instead
    of working the candidates out again for each page.
    """
    with SessionLocal() as db:
        job = _get_job_sync(db, job_id)
        view = shown_view(job_id, revision) or load_job_view(db, job)
        all_c = view.candidates
        counts = {k: len(v) for k, v in all_c.items()}
        pcc = plan_class_counts(all_c)
        rows = all_c.get(entity) or []
        if plan_class is not None:
            rows = [r for r in rows if r.get("plan_class") == plan_class]
        total = len(rows)
        limit_val = limit if limit is not None else (total or 1)
        page_rows = rows[skip : skip + limit_val]
        return {
            "entity": entity,
            "candidates": page_rows,
            "items": page_rows,
            "total": total,
            "skip": skip,
            "limit": limit_val,
            "counts": counts,
            "plan_class_counts": pcc,
        }


#: A planner matches names; only a steward or admin makes new records and approves names for later.
_RECORD_ROLES = (Role.STEWARD, Role.ADMIN)


def _may_do(body: CporBulkStewardBody, user: dict) -> None:
    if body.action in CREATE_ACTIONS and user.get("role") not in _RECORD_ROLES:
        raise HTTPException(
            status_code=403, detail="Only a steward or admin can create customers and distributors."
        )


def _own_job(db: Session, job_id: int, user: dict) -> ImportJob:
    from app.core.tenant_scope import tenant_id_from_user

    job = _get_job_sync(db, job_id)
    if job.tenant_id != tenant_id_from_user(user):
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    return job


def _share_job(db: Session, job: ImportJob) -> ImportJob:
    """Shared with other saves, not with apply: apply waits for this save and then sees its rows, and a
    save that waited for apply to be claimed sees here that the job is running."""
    db.refresh(job, with_for_update={"read": True})
    if job.stage not in ("validated", "loaded") or job.status == "running":
        raise HTTPException(
            status_code=409, detail="Refresh the job and wait for validation to finish."
        )
    return job


def _version_user(user: dict) -> dict[str, Any]:
    return {k: user.get(k) for k in ("id", "email", "display_name")}


def _claim_for_versions(db: Session, job_id: int, user: dict) -> ImportJob:
    """The job, locked, when its names may be changed now."""
    from app.core.tenant_scope import tenant_id_from_user

    job = db.scalar(
        select(ImportJob)
        .where(
            ImportJob.id == job_id,
            ImportJob.template_slug == TEMPLATE_SLUG,
            ImportJob.tenant_id == tenant_id_from_user(user),
        )
        .with_for_update()
    )
    if job is None:
        raise HTTPException(status_code=404, detail={"error": "job_not_found"})
    if job.stage not in ("validated", "loaded") or job.status == "running":
        raise HTTPException(status_code=409, detail="Refresh the job and wait for validation to finish.")
    _assert_cpor_resolution_plan_dispatch_allowed(job, saving=True)
    return job


@router.get("/historical-import/jobs/{job_id}/product-versions")
def historical_product_versions(
    job_id: int,
    token: Annotated[str, Query(min_length=1, max_length=256)],
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """The products that share one name, and every open row of it with the version suggested and why."""
    with SessionLocal() as db:
        job = _get_job_sync(db, job_id)
        history = shared_history(db, job.tenant_id)
        rows, decisions, versions = product_versions.decisions_for_names(
            db, job, [token], history, history.known_catalogue()
        )
        products = product_versions.describe_products(
            db, versions.get(token.strip(), []), rows, decisions,
            product_versions.saved_versions(db, job, token),
        )
        return {
            "token": token.strip(),
            "products": products,
            "most_suggested": product_versions.most_suggested(products),
            "rows": product_versions.describe_rows(db, rows, decisions),
        }


@router.post("/historical-import/jobs/{job_id}/product-versions/choose")
def historical_choose_versions(
    job_id: int,
    body: VersionChoicesBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """A person confirms or picks versions for the rows they saw. All of it or nothing."""
    names = {c.token for c in body.choices}
    with SessionLocal() as db:
        # The history is the one the screen was made from, so this waits for nothing. The job is
        # shared with other saves: writing locks these rows, and only when they are still open.
        job = _own_job(db, job_id, user)
        history = shared_history(db, job.tenant_id)
        job = _share_job(db, job)
        if body.revision:
            _refuse_old_list(db, job_id, body.revision)
        _, decisions, versions = product_versions.decisions_for_names(
            db, job, names, history, history.known_catalogue()
        )
        batch, updated = product_versions.new_batch_id(), 0
        try:
            for choice in body.choices:
                token = choice.token.strip()
                if choice.product_id not in versions.get(token, []):
                    raise product_versions.VersionChoiceError(
                        "This product does not have that name. Use Map to choose any other product."
                    )
                # Without a count a person confirms what the rows suggest, so each must still suggest it.
                if choice.other_rows is None:
                    unchanged = product_versions.all_suggest(choice.line_ids, choice.product_id, decisions)
                else:
                    unchanged = choice.other_rows == product_versions.rows_of_another(
                        choice.line_ids, choice.product_id, decisions
                    )
                if not unchanged:
                    raise product_versions.VersionChoiceError(
                        "The suggestions changed since they were shown, so nothing was saved. Look at the name again."
                    )
                updated += product_versions.write_choice(
                    db, job, token=token, product_id=choice.product_id, line_ids=choice.line_ids,
                    decisions=decisions, by=product_versions.BY_PERSON, batch_id=batch, user=_version_user(user),
                )
        except product_versions.VersionChoiceError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        db.commit()
        return {"updated": updated}


@router.post("/historical-import/jobs/{job_id}/product-versions/undo")
def historical_undo_versions(
    job_id: int,
    body: UndoVersionsBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """Take back one automatic batch. A person's choices and loaded cases are not touched."""
    with SessionLocal() as db:
        job = _claim_for_versions(db, job_id, user)
        undone = product_versions.undo_batch(db, job, body.batch, _version_user(user))
        if not undone:
            raise HTTPException(status_code=409, detail="Nothing is left to undo here. Refresh the job.")
        db.commit()
        return {"undone": undone}


def _run_bulk(call: Any) -> dict[str, Any]:
    try:
        return call()
    except StewardOpError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/historical-import/jobs/{job_id}/steward-bulk-preview")
def historical_steward_bulk_preview(
    job_id: int,
    body: CporBulkStewardBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """What one matching action would do to each picked name. Reads only."""
    _may_do(body, user)
    with SessionLocal() as db:
        job = _own_job(db, job_id, user)
        history = shared_history(db, job.tenant_id) if body.action == "resolve_product" else None
        return _run_bulk(lambda: preview_bulk(db, job, body, history))


@router.post("/historical-import/jobs/{job_id}/steward-bulk-apply")
def historical_steward_bulk_apply(
    job_id: int,
    body: CporBulkStewardBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """One matching action for one or many names. A name that cannot be done is skipped with its reason."""
    _may_do(body, user)
    with SessionLocal() as db:
        history = (
            shared_history(db, _own_job(db, job_id, user).tenant_id)
            if body.action == "resolve_product" and body.expected_other_rows else None
        )
        # New records take the job for themselves; the rest shares it with other saves, as a map does.
        job = _claim_for_versions(db, job_id, user) if body.action in CREATE_ACTIONS else _share_job(
            db, _own_job(db, job_id, user)
        )
        out = _run_bulk(
            lambda: apply_bulk(
                db, job, body, _version_user(user), may_remember=user.get("role") in _RECORD_ROLES,
                history=history,
            )
        )
        db.commit()
        return out


@router.get("/historical-import/jobs/{job_id}/matched-names")
def historical_matched_names(job_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """What people matched in this job and can set back to open, newest first."""
    with SessionLocal() as db:
        return {"names": matched_names(db, _own_job(db, job_id, user))}


@router.post("/historical-import/jobs/{job_id}/matched-names/undo-preview")
def historical_undo_matches_preview(
    job_id: int, body: UndoMatchesBody, user: dict = Depends(_require_cpor_historical_writer)
) -> dict[str, Any]:
    """What would go back to open, what stays and which names are remembered. Reads only."""
    with SessionLocal() as db:
        return preview_undo(db, _own_job(db, job_id, user), body.keys)


@router.post("/historical-import/jobs/{job_id}/matched-names/undo")
def historical_undo_matches(
    job_id: int, body: UndoMatchesBody, user: dict = Depends(_require_cpor_historical_writer)
) -> dict[str, Any]:
    """Set matches back to open. Rows of loaded cases, and rows something else matched, stay."""
    with SessionLocal() as db:
        job = _share_job(db, _own_job(db, job_id, user))
        out = _run_bulk(
            lambda: undo_matches(db, job, body, _version_user(user), may_forget=user.get("role") in _RECORD_ROLES)
        )
        db.commit()
        return out


def _check_manual_target(
    db: Session, job: ImportJob, body: MapTokenBody | ReviewedPartyBatch
) -> ImportJob:
    from app.models.dimensions import DimCustomer, DimDistributor, DimProduct

    job = _share_job(db, job)
    model = {"customer": DimCustomer, "distributor": DimDistributor, "product": DimProduct}[
        body.entity
    ]
    ids = {r.dim_id for r in body.reviewed} if isinstance(body, ReviewedPartyBatch) else {body.dim_id}
    stmt = select(model.id).where(model.id.in_(ids), model.tenant_id == job.tenant_id)
    if isinstance(body, ReviewedPartyBatch):
        merged = (DimCustomer.merged_into_customer_id if body.entity == "customer"
                  else DimDistributor.merged_into_distributor_id)
        stmt = stmt.where(merged.is_(None)).with_for_update()
    if set(db.scalars(stmt)) != ids:
        raise HTTPException(status_code=404, detail="Mapping target unavailable.")
    return job


def _remember_names(
    db: Session, job: ImportJob, user: dict, entity: str, targets: dict[str, int]
) -> list[int]:
    if entity not in REMEMBER or user.get("role") not in _RECORD_ROLES:
        raise HTTPException(
            status_code=403, detail="Only a steward or admin can approve customer and distributor names."
        )
    # Case and punctuation variants may share one binding, never two different targets.
    key_of = customer_source_token_alias_key if entity == "customer" else _norm_key
    names: dict[str, tuple[str, int]] = {}
    for token, target in targets.items():
        key = key_of(token)
        if key in names and names[key][1] != target:
            raise HTTPException(status_code=409, detail=f"Conflicting targets for one {entity} alias.")
        names.setdefault(key, (token, target))
    try:
        source = _historical_source(db, job)
        return [
            REMEMBER[entity](db, job, token, target, source=source)
            for token, target in names.values()
        ]
    except StewardOpError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/historical-import/jobs/{job_id}/map-token")
def historical_map_token(
    job_id: int,
    body: MapTokenBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    with SessionLocal() as db:
        job = _check_manual_target(db, _get_job_sync(db, job_id), body)
        alias_id = None
        if body.remember_name:
            alias_id = _remember_names(
                db, job, user, body.entity, {body.token: body.dim_id}
            )[0]
        previous = body.previous_product
        written: list[int] = []
        if previous:
            if body.entity != "product":
                raise HTTPException(409, "Only a staged product can be reviewed.")
            line = ImportCporHistoricalStagingLine
            rows = list(db.scalars(select(line).where(
                line.import_job_id == job_id, line.skip_apply.is_(False),
                line.resolved_product_id == previous.product_id,
                func.trim(line.sales_model_token, " \t\n\r\f\v") == body.token.strip(),
            ).with_for_update()))
            if (body.token.strip(), previous.product_id) not in previous_product_reviews(db, job, rows):
                raise HTTPException(409, "This product was already reviewed. Refresh the job.")
            updated = map_staging_tokens(
                db, job_id=job_id, entity="product", tokens=[body.token], dim_id=body.dim_id,
                previous_product_id=previous.product_id, expected_counts={body.token.strip(): previous.row_count},
                line_ids=written,
            )
        else:
            updated = map_staging_tokens(
                db, job_id=job_id, entity=body.entity, tokens=[body.token], dim_id=body.dim_id, line_ids=written
            )
        if not updated:
            raise HTTPException(status_code=409, detail="This selection changed. Refresh the job.")
        record_steward_audit_sync(
            user,
            db=db,
            action="map",
            importer="cpor",
            entity_type=body.entity,
            entity_token=body.token,
            import_job_id=job_id,
            target_dim=body.entity,
            target_id=body.dim_id,
            payload={"updated": updated, "alias_id": alias_id, "line_ids": written,
                     "previous_product_id": previous.product_id if previous else None},
        )
        db.commit()
    return {"updated": updated, "entity": body.entity, "token": body.token, "dim_id": body.dim_id}


@router.post("/historical-import/jobs/{job_id}/bulk-map-token")
def historical_bulk_map_token(
    job_id: int,
    body: ReviewedPartyBatch,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    with SessionLocal() as db:
        out = map_reviewed(db, _get_job_sync(db, job_id), body, user)
        db.commit()
    return out


def map_reviewed(db: Session, job: ImportJob, body: ReviewedPartyBatch, user: dict) -> dict[str, Any]:
    """Review suggestions: each confirmed name to its own master. All of them or none. For cases and
    payments; the caller commits."""
    store, job_id = store_of(job), int(job.id)
    targets = {r.token.strip(): r.dim_id for r in body.reviewed}
    if "" in targets or len(targets) != len(body.reviewed):
        raise HTTPException(status_code=400, detail="Select each nonblank name once.")
    tokens = list(targets)
    job = _check_manual_target(db, job, body)
    aliases = _remember_names(db, job, user, body.entity, targets) if body.remember_name else []
    written: list[int] = []
    updated = map_staging_tokens(
        db, job_id=job_id, entity=body.entity, tokens=tokens, dim_id=targets,
        expected_counts={r.token.strip(): r.row_count for r in body.reviewed}, line_ids=written, store=store,
    )
    if not updated:
        raise HTTPException(status_code=409, detail="This selection changed. Refresh the job.")
    record_steward_audit_sync(
        user,
        action="bulk_map",
        importer=store.importer,
        entity_type=body.entity,
        import_job_id=job_id,
        target_dim=body.entity,
        target_id=None,
        payload={
            "updated": updated,
            "token_count": len(tokens),
            "tokens": tokens,
            "reviewed_targets": targets,
            "alias_ids": aliases,
            "line_ids": written,
        },
        db=db,
    )
    return {"updated": updated, "entity": body.entity, "token_count": len(tokens), "dim_id": None}


@router.post("/historical-import/jobs/{job_id}/validate")
def historical_validate(
    job_id: int,
    _user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """Async validate (parse → stage → deterministic resolve) — same bar as DSI validate."""
    with SessionLocal() as db:
        _get_job_sync(db, job_id)
    claim_import_pipeline_dispatch(job_id, import_mode="validate")

    dispatched, task_id = enqueue_import_worker_task(
        job_id,
        task_name="imports.process_job",
        log_label="CPOR historical validate",
        in_process_thread_name=f"cpor-hist-validate-{job_id}",
        sync_work=process_import_job_sync,
    )
    if task_id:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            if job is not None:
                set_task_slot_on_job(job, SLOT_MAIN, task_id=task_id)
                db.commit()
    return {
        "id": job_id,
        "async": dispatched,
        "task_id": task_id,
        "message": "Historical CPOR validate queued" if dispatched else "Historical CPOR validate completed inline",
    }


@router.post("/historical-import/jobs/{job_id}/apply")
def historical_apply(
    job_id: int,
    body: ApplyBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "confirm_required",
                "message": "Pass confirm=true to apply historical CPOR cases",
            },
        )
    actor = _actor(user)
    with SessionLocal() as db:
        _get_job_sync(db, job_id)
        # Locks the job row, so of two requests at once only one passes.
        try:
            job = claim_import_pipeline_dispatch_sync(db, job_id)
        except PipelineDispatchBusyError:
            running = db.get(ImportJob, job_id)
            applying = running is not None and running.import_mode == "apply"
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "apply_already_running" if applying else "job_busy",
                    "message": ALREADY_RUNNING_MESSAGE
                    if applying
                    else "This job is still being validated. Apply it when validation has finished.",
                },
            ) from None
        if (job.stage or "") not in ("validated", "loaded"):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "not_validated",
                    "message": f"Job stage must be validated before apply (got {job.stage})",
                },
            )
        _refuse_old_list(db, job_id, body.revision)
        if job.stage == "loaded":
            applied = ((job.staged_metadata or {}).get("cpor_historical") or {}).get("apply") or {}
            stand = sort_cases(applied, load_job_view(db, job).checks)
            if not stand["ready"] and not stand["update"]:
                db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail={"error": "nothing_to_load", "message": NOTHING_TO_LOAD},
                )
        job.import_mode = "apply"
        meta = dict(job.staged_metadata or {})
        hist = dict(meta.get("cpor_historical") or {})
        hist["apply_actor"] = actor
        if user.get("email"):
            hist["apply_actor_email"] = user.get("email")
        meta["cpor_historical"] = hist
        job.staged_metadata = meta
        db.commit()

    dispatched, task_id = _dispatch_cpor_historical_apply(job_id)
    if task_id:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            if job is not None:
                set_task_slot_on_job(job, SLOT_MAIN, task_id=task_id)
                db.commit()
    return {
        "id": job_id,
        "async": dispatched,
        "task_id": task_id,
        "message": "Historical CPOR apply queued" if dispatched else "Historical CPOR apply completed inline",
    }


@router.get("/historical-import/jobs/{job_id}/progress")
def historical_progress(
    job_id: int,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Celery PROGRESS + DB fallback — same shape as DSI ``dsi-progress``."""
    with SessionLocal() as db:
        return job_progress(_get_job_sync(db, job_id), meta_key="cpor_historical", what="historical CPOR import")


def job_progress(job: ImportJob, *, meta_key: str, what: str) -> dict[str, Any]:
    """How far validate or apply of this job is. For historical cases and for payments."""
    from app.services.imports.background_tasks import read_celery_with_timeout
    from app.services.imports.import_job_background_metadata import (
        ACTIVE_CELERY_STATES,
        job_db_indicates_pipeline_finished,
    )

    job_id = int(job.id)
    stage = (job.stage or "").strip()
    status = (job.status or "").strip()
    meta = dict(job.staged_metadata or {})
    hist = meta.get(meta_key) or {}
    task_id: str | None = meta.get("celery_task_id")
    if isinstance(task_id, dict):
        task_id = task_id.get("task_id")  # type: ignore[assignment]
    total_rows = int(hist.get("row_count") or hist.get("staging_upserted") or 0)

    progress: dict[str, Any] = {
        "job_id": job_id,
        "id": job_id,
        "stage": stage,
        "status": status,
        "phase": "idle",
        "phase_label": "Idle",
        "current_row": 0,
        "total_rows": total_rows,
        "pct": 0,
        "task_state": None,
        "pipeline_queued_at": meta.get("pipeline_queued_at"),
        "pipeline_started_at": meta.get("pipeline_started_at"),
        "error_summary": job.error_summary,
        "apply": hist.get("apply"),
        meta_key: hist,
    }

    if job_db_indicates_pipeline_finished(job) and (job.import_mode or "") != "apply":
        # Validate finished
        progress["phase"] = "complete"
        progress["phase_label"] = "Validated" if stage == "validated" else stage or "Complete"
        progress["pct"] = 100
        progress["current_row"] = total_rows
        if status in ("failed", "interrupted") or stage in ("failed", "stage_failed"):
            progress["phase"] = "failed"
            progress["phase_label"] = "Failed"
        return progress

    if stage == "loaded" and status in ("completed", "completed_with_errors"):
        progress["phase"] = "complete"
        progress["phase_label"] = "Apply complete"
        progress["pct"] = 100
        return progress

    if task_id:
        try:
            task_state, info = read_celery_with_timeout(str(task_id), timeout_s=3.0)
            progress["task_state"] = task_state
            state_u = (str(task_state or "PENDING")).strip().upper()
            if isinstance(info, dict) and state_u in ACTIVE_CELERY_STATES:
                progress["phase"] = info.get("phase", "processing_rows")
                progress["phase_label"] = info.get("phase_label", "Processing")
                progress["current_row"] = info.get("current_row", 0)
                progress["total_rows"] = info.get("total_rows", 0) or total_rows
                progress["pct"] = info.get("pct", 0)
                progress["progress_at"] = info.get("progress_at")
                if state_u in ("PENDING", "STARTED") and not info:
                    progress["phase"] = "queued"
                    progress["phase_label"] = "Queued"
                return progress
        except Exception as exc:
            logger.debug("historical_progress: Celery read failed job_id=%s: %s", job_id, exc)

    if status == "running":
        progress["phase"] = "processing_rows"
        progress["phase_label"] = f"Processing {what}"
    elif status in ("failed", "interrupted") or stage in ("failed", "stage_failed"):
        progress["phase"] = "failed"
        progress["phase_label"] = "Failed"
    return progress


# --- Resolution plan (Unit C, D-013) -------------------------------------------------------
#
# Transient steward resolution plan over the same unresolved token candidates as
# .../candidates (S9 plan engine). Own background-task slot (``SLOT_CPOR_RESOLUTION_PLAN``) —
# never ``SLOT_MAIN``, which stays reserved for validate/case-apply (``historical_validate`` /
# ``historical_apply`` above). Poll via .../resolution-plan-task/{task_id}, mirroring
# ``shipment_evidence.shipment_bulk_task_status`` — the shared .../progress endpoint above is
# scoped to SLOT_MAIN pipeline-stage tracking and does not read this slot.


@router.post("/historical-import/jobs/{job_id}/resolution-plan", status_code=200)
def historical_resolution_plan_generate(
    job_id: int,
    body: ResolutionPlanGenerateBody,
    _user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """Synchronous plan generation — small jobs / tests. Prefer compute-async for steward UI."""
    with SessionLocal() as db:
        try:
            out = build_cpor_historical_resolution_plan_sync(db, job_id, candidate_ids=body.candidate_ids)
            db.commit()  # persist any newly get-or-created token surrogate ids (D-014)
            return out
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/historical-import/jobs/{job_id}/resolution-plan/compute-async", status_code=202)
def historical_resolution_plan_compute_async(
    job_id: int,
    body: ResolutionPlanGenerateBody,
    _user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    with SessionLocal() as s:
        job = _get_job_sync(s, job_id)
        _assert_cpor_resolution_plan_dispatch_allowed(job)

    payload = {"candidate_ids": list(body.candidate_ids) if body.candidate_ids else None}
    from app.services.cpor.historical_import.resolution_plan_enqueue import (
        TASK_CPOR_RESOLUTION_PLAN_COMPUTE,
        capture_plan_scope,
        enqueue_cpor_resolution_plan_task,
        run_cpor_historical_resolution_plan_compute_sync,
    )

    payload["request_scope"] = capture_plan_scope()
    task_id, async_poll = enqueue_cpor_resolution_plan_task(
        task_name=TASK_CPOR_RESOLUTION_PLAN_COMPUTE,
        job_id=job_id,
        payload=payload,
        run_sync=lambda: run_cpor_historical_resolution_plan_compute_sync(job_id, payload),
        dev_prefix="cpor-plan-compute",
    )
    _write_cpor_resolution_plan_slot(
        job_id, task_id, async_poll=async_poll, label=PLAN_COMPUTE_LABEL
    )
    return {"import_job_id": job_id, "task_id": task_id, "async_poll": async_poll, "async": True}


@router.post("/historical-import/jobs/{job_id}/resolution-plan/apply-async", status_code=202)
def historical_resolution_plan_apply_async(
    job_id: int,
    body: ResolutionPlanApplyBody,
    user: dict = Depends(_require_cpor_historical_writer),
) -> dict[str, Any]:
    """Apply ready resolution-plan rows — per-token map_staging_token (D-013; never bulk single-target)."""
    with SessionLocal() as s:
        job = _get_job_sync(s, job_id)
        _assert_cpor_resolution_plan_dispatch_allowed(job)
        _refuse_old_list(s, job_id, body.revision)
    return dispatch_plan_apply(job_id, body, user)


def dispatch_plan_apply(job_id: int, body: ResolutionPlanApplyBody, user: dict) -> dict[str, Any]:
    payload = {**body.model_dump(exclude_none=True), "user": _version_user(user)}
    from app.services.cpor.historical_import.resolution_plan_enqueue import (
        TASK_CPOR_RESOLUTION_PLAN_APPLY,
        capture_plan_scope,
        enqueue_cpor_resolution_plan_task,
        run_cpor_historical_resolution_plan_apply_sync,
    )

    payload["request_scope"] = capture_plan_scope()
    task_id, async_poll = enqueue_cpor_resolution_plan_task(
        task_name=TASK_CPOR_RESOLUTION_PLAN_APPLY,
        job_id=job_id,
        payload=payload,
        run_sync=lambda: run_cpor_historical_resolution_plan_apply_sync(job_id, payload),
        dev_prefix="cpor-plan-apply",
    )
    _write_cpor_resolution_plan_slot(
        job_id, task_id, async_poll=async_poll, label=PLAN_APPLY_LABEL
    )
    return {"import_job_id": job_id, "task_id": task_id, "async_poll": async_poll, "async": True}


@router.get("/historical-import/jobs/{job_id}/resolution-plan-task/{task_id}", status_code=200)
def historical_resolution_plan_task_status(
    job_id: int,
    task_id: str,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Poll a CPOR resolution-plan Celery task (or dev in-process / sync fallback) state + result.

    Mirrors ``shipment_evidence.shipment_bulk_task_status``: clears the registered
    ``cpor_resolution_plan_task`` slot once the task is terminal.
    """
    return plan_task_status(job_id, task_id)


def plan_task_status(job_id: int, task_id: str) -> dict[str, Any]:
    from app.services.cpor.historical_import.resolution_plan_enqueue import (
        dev_cpor_resolution_plan_task_results,
    )

    dev_store = dev_cpor_resolution_plan_task_results()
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
            _clear_cpor_resolution_plan_slot(job_id)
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
        _clear_cpor_resolution_plan_slot(job_id)

    return progress
