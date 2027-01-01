"""Product Master gap worklist + BACKLOG-072 scan/preview/confirm-apply."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.security import Role, get_current_user, require_roles
from app.db.session_sync import SessionLocal
from app.services.imports.product_master_gap_resolve import (
    apply_gap_resolve,
    preview_gap_resolve,
    scan_open_gaps_for_matches,
)
from app.services.imports.product_master_gap_worklist import product_master_gap_worklist
from app.services.imports.stored_row_fill import base as stored_rows

router = APIRouter()

# N-0086: steward writes need steward or admin (admin always passes require_roles); reads stay sign-in only.
_STEWARD_WRITE = [Depends(require_roles(Role.ADMIN, Role.STEWARD))]


class GapSelection(BaseModel):
    """Tokens for shipment and CPOR. Candidate ids for one sell-through or DSI row.

    Apply re-reads those rows. The preview body is not sent back.
    """

    tokens: list[str] = Field(default_factory=list, max_length=500)
    candidate_ids: list[int] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _has_target(self) -> "GapSelection":
        if not self.tokens and not self.candidate_ids:
            raise ValueError("Provide tokens or candidate_ids")
        return self


class ApplyBody(GapSelection):
    confirm: bool = False
    write_alias: bool = True


def _actor(x_user_id: str | None) -> str:
    return (x_user_id or "demo-user").strip() or "demo-user"


@router.get("/worklist")
async def get_product_master_gap_worklist(
    db: AsyncSession = Depends(get_db),
    source: Literal["shipment", "dsi", "cpor_claim", "cst", "pricing"] | None = Query(default=None),
    status: Literal["unresolved", "ignored"] | None = Query(default=None),
    search: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=2000, ge=1, le=5000),
):
    """Derived-on-read aggregation of product tokens that failed PM resolution."""
    return await product_master_gap_worklist(
        db,
        source=source,
        status=status,
        search=search,
        limit=limit,
    )


@router.post("/scan", dependencies=_STEWARD_WRITE)
def post_gap_scan(
    limit: int = Query(default=500, ge=1, le=2000),
    after_token: str | None = Query(default=None, max_length=512),
):
    """On-demand: find open gap tokens that now exact-match Product Master.

    Pass the previous response's next_cursor as after_token to continue. One page per call.
    """
    cursor = after_token.strip() if after_token else None
    with SessionLocal() as session:
        try:
            return scan_open_gaps_for_matches(session, limit=limit, after_token=cursor or None)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={"message": "gap scan unavailable", "data_unavailable": True, "error": str(exc)},
            ) from exc


@router.post("/preview", dependencies=_STEWARD_WRITE)
def post_gap_preview(body: GapSelection):
    """Read-only preview: match + counts by source. No writes."""
    with SessionLocal() as session:
        try:
            if body.candidate_ids and not body.tokens:
                return preview_gap_resolve(session, [], candidate_ids=body.candidate_ids)
            preview = preview_gap_resolve(session, body.tokens)
            if body.candidate_ids:
                extra = preview_gap_resolve(session, [], candidate_ids=body.candidate_ids)
                preview = {
                    **preview,
                    "items": [*preview["items"], *extra["items"]],
                    "matched_count": preview["matched_count"] + extra["matched_count"],
                    "unmatched_count": preview["unmatched_count"] + extra["unmatched_count"],
                }
            return preview
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={"message": "gap preview unavailable", "data_unavailable": True, "error": str(exc)},
            ) from exc


@router.post("/apply", dependencies=_STEWARD_WRITE)
def post_gap_apply(
    body: ApplyBody,
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
):
    """Steward-confirmed set-based repoint. Requires confirm=true."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm=true to apply")
    with SessionLocal() as session:
        try:
            result = apply_gap_resolve(
                session,
                tokens=body.tokens,
                confirm=True,
                write_alias=body.write_alias,
                actor=_actor(x_user_id),
                candidate_ids=body.candidate_ids or None,
            )
            session.commit()
            return result
        except Exception as exc:
            session.rollback()
            raise HTTPException(
                status_code=503,
                detail={"message": "gap apply unavailable", "error": str(exc)},
            ) from exc


# ---------------------------------------------------------------- stored rows that would get a product now (BACKLOG-347)


class StoredRowPick(BaseModel):
    """A code from the list, with the stamp that says what the person saw."""

    key: str = Field(max_length=1024)
    stamp: str = Field(max_length=64)


class StoredRowFillBody(BaseModel):
    picks: list[StoredRowPick] = Field(min_length=1, max_length=5000)
    confirm: bool = False


_Importer = Path(pattern="^(customer_sell_through|shipments|distributor_sales|line_ups)$")


def _tenant_of(user: dict) -> str:
    return (user.get("tenant_id") or "default").strip() or "default"


@router.get("/stored-rows/{importer}")
def get_stored_rows(importer: str = _Importer, user: dict = Depends(get_current_user)):
    """Stored rows without a product that would get one now, per code. Writes nothing."""
    with SessionLocal() as session:
        return stored_rows.preview(session, importer, _tenant_of(user))


@router.get("/stored-rows/{importer}/other-products")
def get_stored_rows_other_products(importer: str = _Importer, user: dict = Depends(get_current_user)):
    """Stored rows that have a product and would get another one now. A list only; nothing changes them."""
    with SessionLocal() as session:
        return stored_rows.other_products(session, importer, _tenant_of(user))


@router.get("/stored-rows/{importer}/steps")
def get_stored_row_steps(importer: str = _Importer, user: dict = Depends(get_current_user)):
    """Earlier filling steps, newest first, with who undid them."""
    with SessionLocal() as session:
        return {"steps": stored_rows.steps(session, importer, _tenant_of(user))}


def _recompute(out: dict, tenant_id: str) -> None:
    """Distributor sales changed: work out again what is derived from them, in the worker."""
    distributor_ids = out.pop("distributor_ids", None)
    if distributor_ids:
        from app.services.imports.dsi_follow_up import recompute_after_change

        recompute_after_change(distributor_ids, tenant_id=tenant_id)


@router.post("/stored-rows/{importer}/fill", dependencies=_STEWARD_WRITE)
def post_stored_rows_fill(body: StoredRowFillBody, importer: str = _Importer, user: dict = Depends(get_current_user)):
    """Fill the picked codes in one step: all of them or none."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Set confirm=true to fill these rows")
    with SessionLocal() as session:
        try:
            out = stored_rows.fill(
                session, importer, [p.model_dump() for p in body.picks], tenant_id=_tenant_of(user), user=user
            )
            session.commit()
            _recompute(out, _tenant_of(user))
            return out
        except stored_rows.FillError as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/stored-rows/steps/{fill_id}/undo", dependencies=_STEWARD_WRITE)
def post_stored_rows_undo(fill_id: int, user: dict = Depends(get_current_user)):
    """Put every row of one filling step back as it was: all of them or none."""
    with SessionLocal() as session:
        try:
            out = stored_rows.undo(session, fill_id, tenant_id=_tenant_of(user), user=user)
            session.commit()
            _recompute(out, _tenant_of(user))
            return out
        except stored_rows.FillError as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
