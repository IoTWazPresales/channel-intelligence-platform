"""Product Master gap worklist + BACKLOG-072 scan/preview/confirm-apply."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.core.security import Role, require_roles
from app.db.session_sync import SessionLocal
from app.services.imports.product_master_gap_resolve import (
    apply_gap_resolve,
    preview_gap_resolve,
    scan_open_gaps_for_matches,
)
from app.services.imports.product_master_gap_worklist import product_master_gap_worklist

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
