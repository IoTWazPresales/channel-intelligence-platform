"""CPOR payment / CN evidence import API — validate, steward resolve, apply."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.case_accounts import case_accounts
from app.api.v1.endpoints import cpor_historical_import as shared
from app.api.v1.endpoints.cpor_cases import _actor
from app.core.security import Role, get_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user
from app.db.session_sync import SessionLocal
from app.models.cpor_payment import CporPaymentEvidence, CporPaymentMappingProfile
from app.models.dimensions import DimCustomer
from app.models.ingestion import ImportJob
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.case_customers import case_visible, cases_with_hidden_lines, payment_visible
from app.services.cpor.historical_import.bulk_steward import (
    CREATE_ACTIONS,
    CporBulkStewardBody,
    apply_bulk,
    preview_bulk,
)
from app.services.cpor.historical_import.job_view import LIST_CHANGED
from app.services.cpor.historical_import.matched_names import (
    UndoMatchesBody,
    matched_names,
    preview_undo,
    undo_matches,
)
from app.services.cpor.historical_import.resolve import plan_class_counts
from app.services.cpor.payment_evidence import names_view
from app.services.cpor.payment_evidence.overlay_read import (
    build_payment_evidence_overlay,
    cn_closed_date_from_raw,
    cn_status_from_raw,
    deduction_no_from_raw,
    exact_case_code,
    latest_comment_from_raw,
    lookup_payment_evidence_by_exact_code,
)
from app.services.cpor.payment_evidence.account import account_for_payments
from app.services.cpor.payment_evidence.case_link import parties_of_cases
from app.services.cpor.payment_evidence.link_existing import link_payments, preview_links
from app.services.cpor.payment_evidence.pipeline import (
    ALREADY_RUNNING,
    ensure_default_payment_profile,
    run_cpor_payment_apply_job,
)
from app.services.cpor.promotion_type_vocab import channels
from app.services.cpor.payment_evidence.resolve import payment_job_summary, resolve_payment_staging
from app.services.cpor.payment_evidence.same_payment import decide, open_checks
from app.services.steward_audit import record_steward_audit_sync
from app.services.imports.import_background_slots import SLOT_MAIN, set_task_slot_on_job
from app.services.imports.import_pipeline_dispatch_claim import (
    PipelineDispatchBusyError,
    claim_import_pipeline_dispatch_sync,
)

router = APIRouter()
# N-0038 (BACKLOG-136): payment-evidence steward resolve / apply is data-steward work —
# steward, planner or admin. GETs remain authentication-only (reads).
_require_cpor_steward = require_roles(Role.STEWARD, Role.PLANNER, Role.ADMIN)
TEMPLATE_SLUG = "cpor_payment_evidence"


def _sync_db() -> Session:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _job_or_404(db: Session, job_id: int) -> ImportJob:
    job = db.get(ImportJob, job_id)
    if job is None or (job.template_slug or "") != TEMPLATE_SLUG:
        raise HTTPException(status_code=404, detail="Payment evidence import job not found")
    return job


@router.get("/payment-evidence/profiles")
def list_profiles(
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    ensure_default_payment_profile(db)
    rows = list(db.scalars(select(CporPaymentMappingProfile).order_by(CporPaymentMappingProfile.id)).all())
    return {
        "profiles": [
            {
                "id": r.id,
                "profile_code": r.profile_code,
                "display_name": r.display_name,
                "column_map_json": r.column_map_json,
                "sheet_roles_json": r.sheet_roles_json,
                "is_default": r.is_default,
            }
            for r in rows
        ]
    }


@router.get("/payment-evidence/overlay", dependencies=[Depends(case_accounts)])
def payment_evidence_overlay(
    code: Annotated[str | None, Query(max_length=64)] = None,
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    """Applied-evidence overlay: exact Case ID match + pending Latest Comment. Read-only."""
    out = build_payment_evidence_overlay(db)
    exact = exact_case_code(code)
    if exact is not None:
        focus = lookup_payment_evidence_by_exact_code(db, exact)
        out["focus_code"] = focus["code"]
        out["focus_rows"] = focus["rows"]
        out["focus_match_count"] = focus["match_count"]
        out["focus_minted"] = False
    return out


class FieldMappingBody(BaseModel):
    """Header -> field for the job's file (Import Centre column-mapping step)."""

    mapping: dict[str, str]


def _payment_mapping_state(db: Session, job: ImportJob) -> dict[str, Any]:
    from app.services.cpor.import_column_choice import load_job_file_bytes, mapping_state_payload
    from app.services.cpor.payment_evidence.parser import read_payment_headers
    from app.services.cpor.payment_evidence.pipeline import _profile_for_job
    from app.services.cpor.payment_evidence.profile_defaults import FIELD_LABELS, normalize_header

    ensure_default_payment_profile(db)
    profile = _profile_for_job(db, job)
    data = load_job_file_bytes(db, int(job.id))
    if data is None:
        raise HTTPException(status_code=409, detail={"error": "no_file", "message": "This job has no stored file."})
    try:
        sheets = read_payment_headers(data, profile=profile)
    except Exception as exc:  # unreadable workbook: same failure validate would report
        raise HTTPException(
            status_code=422,
            detail={"error": "unreadable_workbook", "message": f"The workbook could not be read: {exc}"},
        ) from exc
    return mapping_state_payload(
        job, sheets=sheets, profile=profile, field_labels=FIELD_LABELS, normalize=normalize_header
    )


@router.get("/payment-evidence/jobs/{job_id}/mapping-state")
def payment_mapping_state(
    job_id: int,
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    """File headers, samples and the column each field reads (before validate)."""
    return _payment_mapping_state(db, _job_or_404(db, job_id))


@router.put("/payment-evidence/jobs/{job_id}/field-mapping")
def payment_field_mapping(
    job_id: int,
    body: FieldMappingBody,
    _user: Annotated[dict, Depends(_require_cpor_steward)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    """Save the job's header -> field choice; validate reads the profile with it."""
    from app.services.cpor.import_column_choice import (
        COLUMN_CHOICE_KEY,
        column_choice_editable,
        column_choice_errors,
    )

    job = _job_or_404(db, job_id)
    if not column_choice_editable(job):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "mapping_locked",
                "message": "This file was validated with its mapping. Upload the file again to change it.",
            },
        )
    state = _payment_mapping_state(db, job)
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
    job.staged_metadata = meta
    db.flush()
    return _payment_mapping_state(db, job)


def _store_job(db: Session, job_id: int, user: dict) -> ImportJob:
    job = _job_or_404(db, job_id)
    if job.tenant_id != tenant_id_from_user(user):
        raise HTTPException(status_code=404, detail="Payment evidence import job not found")
    return job


def _claim(db: Session, job_id: int, user: dict) -> ImportJob:
    """The job for this save alone: new records must not be made twice."""
    job = _store_job(db, job_id, user)
    db.refresh(job, with_for_update=True)
    return shared._share_job(db, job)


def _refuse_old_list(db: Session, job_id: int, revision: str | None) -> None:
    if not revision:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "list_revision_required",
                "message": "This page is from before an update. Reload it, check the list, then try again.",
            },
        )
    if names_view.current_revision(db, job_id) != revision:
        raise HTTPException(status_code=409, detail={"error": "list_changed", "message": LIST_CHANGED})


@router.get("/payment-evidence/jobs/{job_id}/summary")
def job_summary(
    job_id: int,
    user: Annotated[dict, Depends(get_current_user)] = None,
) -> dict[str, Any]:
    """The whole state of the job, worked out once, in the shape of the historical cases."""
    with SessionLocal() as db:
        job = _store_job(db, job_id, user)
        view = names_view.load_view(db, job)
        meta = dict(job.staged_metadata or {}).get("cpor_payment_evidence") or {}
        found = view.candidates
        return {
            "id": job_id,
            "job_id": job_id,
            "stage": job.stage,
            "status": job.status,
            "file_name": job.file_name,
            "staging_count": len(view.staged),
            "plan": view.plan,
            "revision": view.revision,
            # A short list is sent whole, so all of it can be reviewed at once. A long one is read by page.
            "candidate_snapshot": {k: v for k, v in found.items() if len(v) <= 500},
            "unresolved_counts": {k: len(v) for k, v in found.items()},
            "plan_class_counts": plan_class_counts(found),
            "ignored": {"names": view.ignored},
            # Payments whose numbers CIP or the file has with another amount: a person decides.
            "payment_checks": open_checks(view.staged),
            # Every row of the file, by where it goes when the payments are applied now.
            "file_account": account_for_payments(
                view.staged, view.groups, meta.get("left_out"), tenant_currency_code(job.tenant_id) or "?"
            ),
            "summary": payment_job_summary(db, job_id),
            # For a new case: with more than one, the person chooses.
            "case_channels": list(channels(job.tenant_id)),
            "apply": meta.get("apply"),
            "meta": meta,
        }


@router.get("/payment-evidence/jobs/{job_id}/candidates")
def candidates(
    job_id: int,
    entity: Literal["customer", "distributor", "case"] = Query(...),
    plan_class: Annotated[
        Literal["ready_to_map", "ambiguous_eligible", "needs_review", "no_match"] | None, Query()
    ] = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int | None, Query(ge=1, le=5000)] = None,
    revision: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
    user: Annotated[dict, Depends(get_current_user)] = None,
) -> dict[str, Any]:
    """The open names of one type, by page. ``revision``: read on in the result of that summary."""
    with SessionLocal() as db:
        job = _store_job(db, job_id, user)
        found = (names_view.shown_view(job_id, revision) or names_view.load_view(db, job)).candidates
        needle = (q or "").strip().lower()
        rows = [
            r for r in found[entity]
            if (plan_class is None or r["plan_class"] == plan_class) and (not needle or names_view.has_text(r, needle))
        ]
        size = limit if limit is not None else (len(rows) or 1)
        page = rows[skip : skip + size]
        return {
            "entity": entity,
            "candidates": page,
            "items": page,
            "total": len(rows),
            "skip": skip,
            "limit": size,
            "counts": {k: len(v) for k, v in found.items()},
            "plan_class_counts": plan_class_counts(found),
        }


@router.post("/payment-evidence/jobs/{job_id}/steward-bulk-preview")
def steward_bulk_preview(
    job_id: int, body: CporBulkStewardBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """What one matching action would do to each picked name. Reads only."""
    shared._may_do(body, user)
    with SessionLocal() as db:
        job = _store_job(db, job_id, user)
        return shared._run_bulk(lambda: preview_bulk(db, job, body))


@router.post("/payment-evidence/jobs/{job_id}/steward-bulk-apply")
def steward_bulk_apply(
    job_id: int, body: CporBulkStewardBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """One matching action for one or many names. A name that cannot be done is skipped with its reason."""
    shared._may_do(body, user)
    with SessionLocal() as db:
        job = (
            _claim(db, job_id, user) if body.action in CREATE_ACTIONS
            else shared._share_job(db, _store_job(db, job_id, user))
        )
        out = shared._run_bulk(
            lambda: apply_bulk(
                db, job, body, shared._version_user(user), may_remember=user.get("role") in shared._RECORD_ROLES
            )
        )
        db.commit()
        return out


@router.post("/payment-evidence/jobs/{job_id}/bulk-map-token")
def bulk_map_token(
    job_id: int, body: shared.ReviewedPartyBatch, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """Review suggestions: each confirmed name to its own record. All of them or none."""
    with SessionLocal() as db:
        out = shared.map_reviewed(db, _store_job(db, job_id, user), body, user)
        db.commit()
        return out


@router.get("/payment-evidence/jobs/{job_id}/matched-names")
def payment_matched_names(
    job_id: int, user: Annotated[dict, Depends(get_current_user)] = None
) -> dict[str, Any]:
    """What people matched in this job and can set back to open, newest first."""
    with SessionLocal() as db:
        return {"names": matched_names(db, _store_job(db, job_id, user))}


@router.post("/payment-evidence/jobs/{job_id}/matched-names/undo-preview")
def payment_undo_preview(
    job_id: int, body: UndoMatchesBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """What would go back to open, and how many payments stay because CIP has them already."""
    with SessionLocal() as db:
        return preview_undo(db, _store_job(db, job_id, user), body.keys)


@router.post("/payment-evidence/jobs/{job_id}/matched-names/undo")
def payment_undo(
    job_id: int, body: UndoMatchesBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    with SessionLocal() as db:
        job = shared._share_job(db, _store_job(db, job_id, user))
        out = shared._run_bulk(
            lambda: undo_matches(
                db, job, body, shared._version_user(user), may_forget=user.get("role") in shared._RECORD_ROLES
            )
        )
        db.commit()
        return out


@router.post("/payment-evidence/jobs/{job_id}/resolution-plan/apply-async", status_code=202)
def payment_plan_apply(
    job_id: int,
    body: shared.ResolutionPlanApplyBody,
    user: Annotated[dict, Depends(_require_cpor_steward)] = None,
) -> dict[str, Any]:
    """Apply all ready: every High suggestion, in the background."""
    with SessionLocal() as db:
        shared._assert_cpor_resolution_plan_dispatch_allowed(_store_job(db, job_id, user))
        _refuse_old_list(db, job_id, body.revision)
    return shared.dispatch_plan_apply(job_id, body, user)


@router.get("/payment-evidence/jobs/{job_id}/resolution-plan-task/{task_id}")
def payment_plan_task(
    job_id: int, task_id: str, user: Annotated[dict, Depends(get_current_user)] = None
) -> dict[str, Any]:
    with SessionLocal() as db:
        _store_job(db, job_id, user)
    return shared.plan_task_status(job_id, task_id)


class PaymentDecision(BaseModel):
    group: str = Field(max_length=512)
    #: One of the options of the summary.
    choice: str = Field(max_length=64)


class PaymentChecksBody(BaseModel):
    revision: str | None = None
    decisions: list[PaymentDecision] = Field(min_length=1, max_length=1000)


@router.post("/payment-evidence/jobs/{job_id}/payment-checks")
def decide_payment_checks(
    job_id: int, body: PaymentChecksBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """What a person says about payments with the same numbers and another amount. All of it or nothing."""
    with SessionLocal() as db:
        job = _claim(db, job_id, user)
        _refuse_old_list(db, job_id, body.revision)
        answers = {d.group: d.choice for d in body.decisions}
        who = str(user.get("display_name") or user.get("email") or user.get("id") or "") or None
        done = shared._run_bulk(lambda: {"decided": decide(db, job, answers, actor=who)})
        record_steward_audit_sync(
            {**user, "tenant_id": job.tenant_id}, db=db, action="cpor_payment_check", importer="cpor_payment",
            entity_type="import_job", import_job_id=job_id, payload={"answers": answers},
        )
        db.commit()
        return done


@router.post("/payment-evidence/jobs/{job_id}/re-resolve")
def re_resolve(
    job_id: int, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """Look again for exact names and cases, for example after a case was loaded."""
    with SessionLocal() as db:
        job = shared._share_job(db, _store_job(db, job_id, user))
        stats = resolve_payment_staging(db, int(job.id))
        db.commit()
        return {"resolve": stats, "summary": payment_job_summary(db, job_id)}


@router.post("/payment-evidence/jobs/{job_id}/apply")
def apply_job(
    job_id: int, body: shared.ApplyBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    """Load the payments in the background. Of two requests at once only one starts."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true required")
    with SessionLocal() as db:
        _store_job(db, job_id, user)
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
                    "message": ALREADY_RUNNING if applying
                    else "This job is still being validated. Apply it when validation has finished.",
                },
            ) from None
        if (job.stage or "") not in ("validated", "loaded"):
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail={"error": "not_validated", "message": "Validate the file before its payments are applied."},
            )
        _refuse_old_list(db, job_id, body.revision)
        job.import_mode = "apply"
        meta = dict(job.staged_metadata or {})
        meta["cpor_payment_evidence"] = {**(meta.get("cpor_payment_evidence") or {}), "apply_actor": _actor(user)}
        job.staged_metadata = meta
        db.commit()
    dispatched, task_id = shared.dispatch_cpor_apply(
        job_id, task_name="imports.cpor_payment_apply", run=run_cpor_payment_apply_job, label="CPOR payments"
    )
    if task_id:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            if job is not None:
                set_task_slot_on_job(job, SLOT_MAIN, task_id=task_id)
                db.commit()
    return {"id": job_id, "async": dispatched, "task_id": task_id}


@router.get("/payment-evidence/jobs/{job_id}/progress")
def payment_progress(job_id: int, user: Annotated[dict, Depends(get_current_user)] = None) -> dict[str, Any]:
    with SessionLocal() as db:
        return shared.job_progress(
            _store_job(db, job_id, user), meta_key="cpor_payment_evidence", what="CPOR payments"
        )


class LinkPaymentsBody(BaseModel):
    #: Of the preview the person saw. When payments or cases changed since, nothing is linked.
    token: str = Field(min_length=8, max_length=64)
    confirm: Literal[True]
    #: For a code that several cases fit: the case the person chose.
    choices: dict[str, int] = Field(default_factory=dict, max_length=500)


@router.get("/payment-evidence/links", dependencies=[Depends(case_accounts)])
def payment_links_preview(user: Annotated[dict, Depends(get_current_user)] = None) -> dict[str, Any]:
    """Payments in CIP without a case that a case fits now. Reads only."""
    with SessionLocal() as db:
        return preview_links(db, tenant_id_from_user(user))


@router.post("/payment-evidence/links/apply", dependencies=[Depends(case_accounts)])
def payment_links_apply(
    body: LinkPaymentsBody, user: Annotated[dict, Depends(_require_cpor_steward)] = None
) -> dict[str, Any]:
    with SessionLocal() as db:
        out = shared._run_bulk(
            lambda: link_payments(
                db, tenant_id_from_user(user), shared._version_user(user), token=body.token, choices=body.choices
            )
        )
        db.commit()
        return out


@router.get("/cases/{case_id}/payment-evidence", dependencies=[Depends(case_accounts)])
def list_case_payment_evidence(
    case_id: int,
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(CporPaymentEvidence)
            .where(CporPaymentEvidence.case_id == case_id)
            .order_by(CporPaymentEvidence.payment_date.desc().nullslast(), CporPaymentEvidence.id.desc())
        ).all()
    )
    # Also include unlinked rows matching case_code when case exists
    from app.models.cpor import CporCase

    case = db.get(CporCase, case_id)
    if case is not None:
        extras = list(
            db.scalars(
                select(CporPaymentEvidence).where(
                    CporPaymentEvidence.case_id.is_(None),
                    CporPaymentEvidence.external_case_code == case.case_code,
                )
            ).all()
        )
        seen = {r.id for r in rows}
        for e in extras:
            if e.id not in seen:
                rows.append(e)

    if case is not None and not case_visible(db, case):
        raise HTTPException(status_code=404, detail="CPOR case not found")
    shared_case = bool(cases_with_hidden_lines(db, [case_id]))
    rows = [r for r in rows if payment_visible(r, shared_case=shared_case)]

    on_case = parties_of_cases(db, {case_id}).get(case_id, (set(), set()))[0]
    ids = {r.customer_id for r in rows if r.customer_id is not None}
    names = dict(db.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(ids))).tuples().all())

    def _row(r: CporPaymentEvidence) -> dict[str, Any]:
        return {
            "id": r.id,
            "source_key": r.source_key,
            "external_case_code": r.external_case_code,
            "credit_note_id": r.credit_note_id,
            "case_status_raw": r.case_status_raw,
            "payment_status": r.payment_status,
            "payment_status_raw": r.payment_status_raw,
            "payment_date": r.payment_date.isoformat() if r.payment_date else None,
            "amount": float(r.amount) if r.amount is not None else None,
            "currency_code": r.currency_code,
            "customer_token": r.customer_token,
            "customer_id": r.customer_id,
            "customer_name": names.get(r.customer_id) if r.customer_id is not None else None,
            # For information: false when the case has no line of this customer.
            "customer_on_case": r.customer_id is None or r.customer_id in on_case,
            "distributor_token": r.distributor_token,
            "description": r.description,
            "case_id": r.case_id,
            "latest_comment": latest_comment_from_raw(r.raw_source_row),
            "deduction_no": deduction_no_from_raw(r.raw_source_row),
            "cn_status": cn_status_from_raw(r.raw_source_row),
            "cn_closed_date": cn_closed_date_from_raw(r.raw_source_row),
        }

    return {"case_id": case_id, "items": [_row(r) for r in rows], "total": len(rows)}
