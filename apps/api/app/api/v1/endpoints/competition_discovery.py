"""Competition preview apply. Same shape as discovery apply: load the plan, then one writer.

Mounted at ``/listing-capture/competition``. The plan store is the competition
store. There is no second writer and no advisory lock.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.security import Role, get_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user
from app.db.session_sync import SessionLocal
from app.services.listing_capture.observation import listing_live_fetch_enabled
from app.services.listing_capture.web_discovery.competition_apply import (
    apply_competition_plan,
    confirm_competition_rows,
    review_rows,
    store_confirm_result,
    undo_auto_mappings,
)
from app.services.listing_capture.web_discovery.competition_preview import (
    StoreUnavailable,
    default_plan_store,
    queued_plan,
)

logger = logging.getLogger(__name__)
TASK_NAME = "listing_capture.competition_preview"

router = APIRouter()


class ConfirmBody(BaseModel):
    ids: list[str] = Field(default_factory=list)


class UndoBody(BaseModel):
    mapping_ids: list[int] = Field(default_factory=list)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "message": message})


def dispatch_competition_preview(tenant_id: str, preview_id: str) -> None:
    """Queue the existing competition preview task. This does not insert mappings."""
    from app.worker.celery_app import celery_app

    celery_app.send_task(TASK_NAME, args=[tenant_id, preview_id], ignore_result=True)


@router.post("/previews")
def post_preview(user: dict = Depends(require_roles(Role.STEWARD))):
    """Start the scored preview. Apply is a later call to the same writer."""
    if not listing_live_fetch_enabled():
        return _error(
            409,
            "live_fetch_off",
            "Live page fetching is off. Set CIP_LISTING_LIVE_FETCH=1 in apps/api/.env or enable it on the worker.",
        )
    tenant_id = tenant_id_from_user(user)
    preview_id = str(uuid.uuid4())
    try:
        store = default_plan_store()
    except StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    plan = queued_plan(preview_id)
    try:
        store.save(tenant_id, preview_id, plan)
        store.remember(tenant_id, preview_id)
        dispatch_competition_preview(tenant_id, preview_id)
    except Exception:  # noqa: BLE001 - the response is a code, and the log has the traceback
        logger.exception("competition preview could not be queued")
        plan["status"] = "failed"
        plan["error"] = "dispatch_failed"
        try:
            store.save(tenant_id, preview_id, plan)
        except Exception:  # noqa: BLE001 - recording the failure must not hide the 503
            logger.warning("competition preview %s: could not record the dispatch failure", preview_id)
        return _error(503, "dispatch_failed", "The preview could not be queued. Try again shortly.")
    return JSONResponse(status_code=202, content={"preview_id": preview_id, "status": "queued"})


@router.get("/current")
def get_current(user: dict = Depends(get_current_user)):
    """The tenant's latest preview, and the rows still in review. Writes nothing."""
    tenant_id = tenant_id_from_user(user)
    try:
        store = default_plan_store()
    except StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    preview_id = store.latest(tenant_id)
    plan = store.load(tenant_id, preview_id) if preview_id else None
    status = plan.get("status") if isinstance(plan, dict) else None
    return {"preview_id": preview_id, "status": status, "review": review_rows(plan if isinstance(plan, dict) else None)}


@router.get("/previews/{preview_id}")
def get_preview(preview_id: str, user: dict = Depends(get_current_user)):
    loaded = _load(preview_id, user)
    if isinstance(loaded, JSONResponse):
        return loaded
    _store, plan, _tenant_id = loaded
    progress = plan.get("progress") if isinstance(plan.get("progress"), dict) else {}
    return {
        "preview_id": preview_id,
        "status": plan.get("status"),
        "error": plan.get("error"),
        "candidates": len(plan.get("candidates") or []),
        "started_at": plan.get("started_at"),
        "progress": {
            "done": int(progress.get("done") or 0),
            "total": int(progress.get("total") or 0),
            "phase": progress.get("phase") or plan.get("status"),
        },
    }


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
    store_confirm_result(plan, result)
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
