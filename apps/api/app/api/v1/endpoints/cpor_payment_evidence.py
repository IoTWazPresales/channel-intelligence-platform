"""CPOR payment / CN evidence import API — validate, steward resolve, apply."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.case_accounts import case_accounts
from app.api.v1.endpoints.cpor_cases import _actor
from app.core.security import Role, get_current_user, require_roles
from app.db.session_sync import SessionLocal
from app.models.cpor_payment import CporPaymentEvidence, CporPaymentMappingProfile
from app.models.ingestion import ImportJob
from app.services.cpor.case_customers import case_visible, cases_with_hidden_lines, line_visible
from app.services.cpor.payment_evidence.overlay_read import (
    build_payment_evidence_overlay,
    cn_closed_date_from_raw,
    cn_status_from_raw,
    deduction_no_from_raw,
    exact_case_code,
    latest_comment_from_raw,
    lookup_payment_evidence_by_exact_code,
)
from app.services.cpor.payment_evidence.pipeline import (
    apply_cpor_payment_evidence_job,
    ensure_default_payment_profile,
)
from app.services.cpor.payment_evidence.resolve import (
    list_unresolved_payment_tokens,
    map_payment_token,
    mark_shell_case_for_code,
    payment_job_summary,
    resolve_payment_staging,
)
from app.services.steward_audit import record_steward_audit_sync

router = APIRouter()
# N-0038 (BACKLOG-136): payment-evidence steward resolve / apply is data-steward work —
# steward, planner or admin. GETs remain authentication-only (reads).
_require_cpor_steward = require_roles(Role.STEWARD, Role.PLANNER, Role.ADMIN)
TEMPLATE_SLUG = "cpor_payment_evidence"


class MapTokenBody(BaseModel):
    entity: Literal["customer", "distributor"]
    token: str = Field(min_length=1, max_length=256)
    dim_id: int = Field(gt=0)
    create_shell_case: bool | None = None


class ShellCaseBody(BaseModel):
    case_code: str = Field(min_length=1, max_length=64)
    enabled: bool = True


class ApplyBody(BaseModel):
    confirm: bool = False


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


@router.get("/payment-evidence/overlay")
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


@router.get("/payment-evidence/jobs/{job_id}/summary")
def job_summary(
    job_id: int,
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    job = _job_or_404(db, job_id)
    summary = payment_job_summary(db, job_id)
    meta = dict(job.staged_metadata or {}).get("cpor_payment_evidence") or {}
    return {
        "job_id": job_id,
        "status": job.status,
        "stage": job.stage,
        "summary": summary,
        "meta": meta,
    }


@router.get("/payment-evidence/jobs/{job_id}/candidates")
def candidates(
    job_id: int,
    entity: Literal["customer", "distributor", "case"] = Query(...),
    _user: Annotated[dict, Depends(get_current_user)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    from app.services.cpor.historical_import.resolve import add_party_suggestions_for_review

    job = _job_or_404(db, job_id)
    items = list_unresolved_payment_tokens(db, import_job_id=job_id, entity=entity)
    add_party_suggestions_for_review(db, job, entity, items)
    return {"entity": entity, "items": items, "total": len(items)}


@router.post("/payment-evidence/jobs/{job_id}/map-token")
def map_token(
    job_id: int,
    body: MapTokenBody,
    _user: Annotated[dict, Depends(_require_cpor_steward)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    from app.models.dimensions import DimCustomer, DimDistributor

    job = _job_or_404(db, job_id)
    model = DimCustomer if body.entity == "customer" else DimDistributor
    target = db.scalar(select(model.id).where(model.id == body.dim_id, model.tenant_id == job.tenant_id))
    if target is None:
        raise HTTPException(status_code=404, detail="Mapping target unavailable.")
    out = map_payment_token(
        db,
        import_job_id=job_id,
        entity=body.entity,
        token=body.token,
        entity_id=body.dim_id,
        create_shell_case=body.create_shell_case,
    )
    if not out["matched_rows"]:
        raise HTTPException(status_code=409, detail="Refresh the job before mapping this name.")
    record_steward_audit_sync(
        _user,
        action="cpor_payment_map_token",
        importer="cpor_payment_evidence",
        entity_type=body.entity,
        entity_token=body.token,
        import_job_id=job_id,
        target_id=body.dim_id,
        payload=out,
        db=db,
    )
    return out


@router.post("/payment-evidence/jobs/{job_id}/mark-shell-case")
def mark_shell(
    job_id: int,
    body: ShellCaseBody,
    _user: Annotated[dict, Depends(_require_cpor_steward)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    _job_or_404(db, job_id)
    n = mark_shell_case_for_code(
        db, import_job_id=job_id, case_code=body.case_code, enabled=body.enabled
    )
    record_steward_audit_sync(
        _user,
        action="cpor_payment_mark_shell_case",
        importer="cpor_payment_evidence",
        entity_type="cpor_case",
        entity_token=body.case_code,
        import_job_id=job_id,
        payload={"enabled": body.enabled, "rows": n},
        db=db,
    )
    return {"case_code": body.case_code, "rows_updated": n, "enabled": body.enabled}


@router.post("/payment-evidence/jobs/{job_id}/re-resolve")
def re_resolve(
    job_id: int,
    _user: Annotated[dict, Depends(_require_cpor_steward)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    _job_or_404(db, job_id)
    stats = resolve_payment_staging(db, job_id)
    return {"resolve": stats, "summary": payment_job_summary(db, job_id)}


@router.post("/payment-evidence/jobs/{job_id}/apply")
def apply_job(
    job_id: int,
    body: ApplyBody,
    _user: Annotated[dict, Depends(_require_cpor_steward)] = None,
    db: Session = Depends(_sync_db),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true required")
    job = _job_or_404(db, job_id)
    out = apply_cpor_payment_evidence_job(db, job, actor=_actor(_user))
    record_steward_audit_sync(
        _user,
        action="cpor_payment_apply",
        importer="cpor_payment_evidence",
        entity_type="import_job",
        import_job_id=job_id,
        payload=out,
        db=db,
    )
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
    if cases_with_hidden_lines(db, [case_id]):
        rows = [r for r in rows if line_visible(r)]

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
            "distributor_token": r.distributor_token,
            "description": r.description,
            "case_id": r.case_id,
            "latest_comment": latest_comment_from_raw(r.raw_source_row),
            "deduction_no": deduction_no_from_raw(r.raw_source_row),
            "cn_status": cn_status_from_raw(r.raw_source_row),
            "cn_closed_date": cn_closed_date_from_raw(r.raw_source_row),
        }

    return {"case_id": case_id, "items": [_row(r) for r in rows], "total": len(rows)}
