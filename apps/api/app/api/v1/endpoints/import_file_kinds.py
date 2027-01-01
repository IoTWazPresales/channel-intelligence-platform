"""Distributor imports: what kind of file each distributor's rows come from, and rows that wait for a customer."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.product_line_scope import ALL_PRODUCT_LINES, request_editable_product_lines
from app.core.security import Role, get_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user
from app.db.session_sync import SessionLocal
from app.models.ingestion import ImportJob
from app.services.imports import dsi_follow_up as follow_up
from app.services.imports import dsi_own_file_rule as rule
from app.services.imports.import_pipeline_dispatch_claim import raise_if_import_pipeline_busy

router = APIRouter()

_STEWARD_WRITE = [Depends(require_roles(Role.ADMIN, Role.STEWARD))]


class FileKind(BaseModel):
    distributor_id: int
    kind: Literal["own", "combined", "own_without_customer_names"]


class FileKindsBody(BaseModel):
    kinds: list[FileKind] = Field(min_length=1, max_length=200)

    def by_distributor(self) -> dict[int, str]:
        return {k.distributor_id: k.kind for k in self.kinds}


class FileKindsPreviewBody(FileKindsBody):
    kinds: list[FileKind] = Field(default_factory=list, max_length=200)


def _job(db: Session, job_id: int, user: dict) -> ImportJob:
    job = db.get(ImportJob, job_id)
    if job is None or job.template_slug != rule.TEMPLATE or str(job.tenant_id or "default") != tenant_id_from_user(user):
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _needs_every_product_line() -> None:
    """Stored figures of one file change together. Someone who may edit only some product lines would change a part."""
    lines = request_editable_product_lines.get()
    if lines is not None and lines != ALL_PRODUCT_LINES:
        raise HTTPException(
            status_code=403, detail="This file is loaded. Only someone who may edit every product line can change its stored figures."
        )


def _name(user: dict) -> str:
    return str(user.get("display_name") or user.get("email") or user.get("id") or "user")


@router.get("/jobs/{job_id}/file-kinds")
def get_file_kinds(job_id: int, user: dict = Depends(get_current_user)):
    """Per distributor: the kind, what the content suggests, what stopped counting for which file, and what is open."""
    with SessionLocal() as db:
        return rule.job_file_kinds(db, _job(db, job_id, user))


@router.post("/jobs/{job_id}/file-kinds/preview", dependencies=_STEWARD_WRITE)
def post_file_kinds_preview(job_id: int, body: FileKindsPreviewBody, user: dict = Depends(get_current_user)):
    """What changes with these kinds. Writes nothing."""
    with SessionLocal() as db:
        try:
            return {"distributors": rule.preview_kinds(db, _job(db, job_id, user), body.by_distributor())}
        except rule.FileKindError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/jobs/{job_id}/file-kinds", dependencies=_STEWARD_WRITE)
def put_file_kinds(job_id: int, body: FileKindsBody, user: dict = Depends(get_current_user)):
    """Keep the chosen kinds. On a loaded file the stored figures follow at once."""
    with SessionLocal() as db:
        job = _job(db, job_id, user)
        raise_if_import_pipeline_busy(job)
        if rule.is_stored(job):
            _needs_every_product_line()
        try:
            changed = rule.set_kinds(db, job, body.by_distributor(), user=_name(user))
        except rule.FileKindError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        tenant = str(job.tenant_id or "default")
        db.commit()
        follow_up.enqueue_recompute(job_id, changed, tenant_id=tenant)
        return rule.job_file_kinds(db, job)


@router.post("/jobs/{job_id}/add-matched-rows", dependencies=_STEWARD_WRITE)
def post_add_matched_rows(job_id: int, user: dict = Depends(get_current_user)):
    """Add the rows of a loaded file whose customer is known by now. Runs in the worker."""
    with SessionLocal() as db:
        job = _job(db, job_id, user)
        raise_if_import_pipeline_busy(job)
        if job.stage != "loaded":
            raise HTTPException(status_code=409, detail="This file is not loaded yet. Apply it first.")
        _needs_every_product_line()
        tenant = str(job.tenant_id or "default")
    return {"task_id": follow_up.enqueue_open_rows(job_id, tenant_id=tenant, every_file=False)}
