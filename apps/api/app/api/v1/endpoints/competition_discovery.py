"""Competition preview apply. Same shape as discovery apply: load the plan, then one writer.

Mounted at ``/listing-capture/competition``. The plan store is the competition
store. There is no second writer and no advisory lock.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.security import Role, require_roles
from app.core.tenant_scope import tenant_id_from_user
from app.db.session_sync import SessionLocal
from app.services.listing_capture.web_discovery.competition_apply import (
    apply_competition_plan,
    confirm_competition_rows,
    undo_auto_mappings,
)
from app.services.listing_capture.web_discovery.competition_preview import (
    StoreUnavailable,
    default_plan_store,
)

router = APIRouter()


class ConfirmBody(BaseModel):
    ids: list[str] = Field(default_factory=list)


class UndoBody(BaseModel):
    mapping_ids: list[int] = Field(default_factory=list)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "message": message})


def _load(preview_id: str, user: dict) -> tuple[Any, dict[str, Any], str] | JSONResponse:
    tenant_id = tenant_id_from_user(user)
    try:
        store = default_plan_store()
    except StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    plan = store.load(tenant_id, preview_id)
    if not isinstance(plan, dict):
        return _error(404, "preview_expired", "This preview expired. Start a new preview.")
    return store, plan, tenant_id


@router.post("/previews/{preview_id}/apply")
def post_apply(preview_id: str, user: dict = Depends(require_roles(Role.STEWARD))):
    loaded = _load(preview_id, user)
    if isinstance(loaded, JSONResponse):
        return loaded
    store, plan, tenant_id = loaded
    with SessionLocal() as session:
        result = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        session.commit()
    previous = list((plan.get("applied") or {}).get("mapping_ids") or [])
    result = dict(result)
    result["mapping_ids"] = list(dict.fromkeys([*previous, *(result.get("mapping_ids") or [])]))
    plan["applied"] = result
    store.save(tenant_id, preview_id, plan)
    return result


@router.post("/previews/{preview_id}/confirm")
def post_confirm(
    preview_id: str,
    body: ConfirmBody,
    user: dict = Depends(require_roles(Role.STEWARD)),
):
    loaded = _load(preview_id, user)
    if isinstance(loaded, JSONResponse):
        return loaded
    store, plan, tenant_id = loaded
    with SessionLocal() as session:
        result = confirm_competition_rows(
            session,
            plan,
            tenant_id=tenant_id,
            user=user,
            candidate_ids=set(body.ids),
        )
        session.commit()
    plan["confirmed"] = result
    store.save(tenant_id, preview_id, plan)
    return result


@router.post("/previews/{preview_id}/undo")
def post_undo(
    preview_id: str,
    body: UndoBody | None = None,
    user: dict = Depends(require_roles(Role.STEWARD)),
):
    loaded = _load(preview_id, user)
    if isinstance(loaded, JSONResponse):
        return loaded
    store, plan, tenant_id = loaded
    ids = list(body.mapping_ids) if body and body.mapping_ids else list((plan.get("applied") or {}).get("mapping_ids") or [])
    with SessionLocal() as session:
        result = undo_auto_mappings(session, tenant_id=tenant_id, mapping_ids=ids, user=user)
        session.commit()
    plan["undone"] = result
    store.save(tenant_id, preview_id, plan)
    return result
