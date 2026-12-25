"""Discovery V2 API: preview, apply and the site-candidate review queue.

Mounted at ``/listing-capture/discovery``. Everything is tenant-scoped through the caller's tenant.
Writes (start a preview, apply, decide a candidate) need the steward role. Starting a preview writes
nothing to the database: the work runs on the worker in a read-only transaction.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.security import Role, get_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user
from app.db.session_sync import SessionLocal
from app.models.customer_web_site import WEB_SITE_CONFIRMED, WEB_SITE_PROPOSED, WEB_SITE_REJECTED
from app.models.dimensions import DimCustomer
from app.services.listing_capture.observation import listing_live_fetch_enabled
from app.services.listing_capture.web_discovery.crawl import browser_available
from app.services.listing_capture.web_discovery import apply as web_apply
from app.services.listing_capture.web_discovery import preview as web_preview
from app.services.listing_capture.web_discovery import visibility
from app.services.listing_capture.web_discovery.settings import (
    SCOPE_CUSTOMER,
    SCOPE_DOMAIN,
    SCOPE_UNLINKED,
    load_discovery_settings,
)

logger = logging.getLogger(__name__)
router = APIRouter()

PROVIDERS: list[dict[str, Any]] = [
    {"id": "ddg_html", "label": "DuckDuckGo (HTML)", "needs_url": False},
    {"id": "ddg_lite", "label": "DuckDuckGo (Lite)", "needs_url": False},
    {"id": "searxng", "label": "SearXNG (your own server)", "needs_url": True},
    {"id": "ddgs_auto", "label": "Free web search (several engines, no key)", "needs_url": False},
]
TASK_NAME = "listing_capture.discovery_preview"


def get_plan_store() -> web_preview.PlanStore:
    """The plan store (Redis). Tests replace this. There is no in-process fallback."""
    return web_preview.default_plan_store()


def dispatch_preview(tenant_id: str, preview_id: str, request: dict[str, Any]) -> None:
    from app.worker.celery_app import celery_app

    celery_app.send_task(TASK_NAME, args=[tenant_id, preview_id, request], ignore_result=True)


def dispatch_autoconfigure(
    tenant_id: str, customer_id: int | None = None, site_key: str | None = None,
    *, discovery_cycle_id: str | None = None,
    activation_listing_ids: list[int] | None = None,
    activation_markers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """After a site is confirmed, ask for one on-demand autoconfigure run for that pair.

    The confirm is already committed; a queueing failure is returned to the caller and never
    undoes the assignment. The scheduled beat stays off while discovery.schedule_enabled is
    unset, so this on-demand run is the path that configures the reader after confirm.
    Tests replace this.
    """
    from app.services.listing_capture.autoconfig_schedule import request_autoconfigure_after_confirm

    return request_autoconfigure_after_confirm(
        tenant_id, customer_id=customer_id, site_key=site_key,
        discovery_cycle_id=discovery_cycle_id,
        **({"activation_listing_ids": activation_listing_ids,
            "activation_markers": activation_markers} if activation_listing_ids else {}),
    )


def _setup_dispatch_row(
    pair: dict[str, Any], outcome: dict[str, Any] | None
) -> dict[str, Any]:
    result = outcome or {"queued": False, "reason": "enqueue_failed"}
    return {
        "customer_id": int(pair["customer_id"]),
        "site_key": str(pair["site_key"]),
        "queued": bool(result.get("queued")),
        "reason": result.get("reason"),
        "run_at": result.get("run_at"),
        "status": result.get("status")
        or ("queued" if result.get("queued") else result.get("reason")),
    }


def _store_apply_dispatches(
    store: web_preview.PlanStore, tenant_id: str, preview_id: str, applied: dict[str, Any]
) -> None:
    """Keep dispatch outcomes on the saved apply result so a replay does not queue again."""
    try:
        plan = store.load(tenant_id, preview_id)
        if not isinstance(plan, dict):
            return
        plan["applied"] = dict(applied)
        store.save(tenant_id, preview_id, plan)
    except Exception:  # noqa: BLE001 - the assignment is already committed
        logger.exception("discovery apply %s: could not keep setup dispatch outcomes", preview_id)


class ApplyLookupError(RuntimeError):
    """Committed Apply lookup failed. Distinct from a missing receipt."""


def load_committed_apply(session: Any, tenant_id: str, preview_id: str) -> dict[str, Any] | None:
    """Recover a committed Apply from the discovery_apply audit row. No new schema."""
    from sqlalchemy import select

    from app.models.steward_audit import StewardAuditEvent
    from app.services.listing_capture.web_discovery.apply import empty_counts

    try:
        rows = list(
            session.scalars(
                select(StewardAuditEvent)
                .where(
                    StewardAuditEvent.action == "discovery_apply",
                    StewardAuditEvent.importer == "listing_discovery",
                    StewardAuditEvent.payload_json["preview_id"].astext == str(preview_id),
                    StewardAuditEvent.payload_json["tenant_id"].astext == str(tenant_id),
                )
                .order_by(StewardAuditEvent.id.desc())
            ).all()
        )
    except Exception as exc:  # noqa: BLE001 - lookup failure is not absence
        raise ApplyLookupError("committed Apply lookup failed") from exc
    for row in rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        payload_tenant = str(payload.get("tenant_id") or "")
        row_tenant = str(getattr(row, "tenant_id", "") or "")
        if payload_tenant != str(tenant_id):
            continue
        if str(payload.get("preview_id") or "") != str(preview_id):
            continue
        if row_tenant and payload_tenant and row_tenant != payload_tenant:
            continue
        counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
        receipt = {**empty_counts(), **counts, "preview_id": str(preview_id)}
        skipped = payload.get("skipped")
        if isinstance(skipped, list):
            receipt["skipped"] = skipped
        elif int(skipped or 0) == 0:
            receipt["skipped"] = []
        else:
            receipt["counts_unavailable"] = True
            receipt["skipped"] = []
        pairs = payload.get("confirmed_pairs") or counts.get("confirmed_pairs") or []
        receipt["confirmed_pairs"] = list(pairs)
        dispatches = payload.get("setup_dispatches")
        if isinstance(dispatches, list):
            receipt["setup_dispatches"] = list(dispatches)
        receipt["recovered"] = True
        return receipt
    return None


def _dispatch_confirmed_pairs(
    tenant_id: str, pairs: list[dict[str, Any]], *, preview_id: str,
    activations: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    dispatches: list[dict[str, Any]] = []
    for pair in pairs:
        markers = {str(item["listing_id"]): item["marker"] for item in activations or []
                   if item["customer_id"] == pair["customer_id"] and item["site_key"] == pair["site_key"]}
        outcome = dispatch_autoconfigure(
            tenant_id,
            customer_id=int(pair["customer_id"]),
            site_key=str(pair["site_key"]),
            discovery_cycle_id=preview_id,
            **({"activation_listing_ids": sorted(int(item) for item in markers),
                "activation_markers": markers} if markers else {}),
        )
        dispatches.append(
            _setup_dispatch_row(pair, outcome if isinstance(outcome, dict) else None)
        )
    return dispatches


def _error(status_code: int, code: str, message: str = "", **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "message": message, **extra})


class PreviewBody(BaseModel):
    scope: str
    # Keep the JSON value intact. ``int | None`` would coerce ``true`` to customer 1
    # before the unlinked-scope check can refuse it.
    customer_id: Any = None
    domain: str | None = None
    site_key: str | None = None


class CandidateDecisionBody(BaseModel):
    action: str


class OtherSellerRejectBody(BaseModel):
    customer_id: int
    domain: str


@router.get("/capabilities")
def get_capabilities(user: dict = Depends(get_current_user)):
    tenant_id = tenant_id_from_user(user)
    with SessionLocal() as session:
        try:
            missing = load_discovery_settings(session, tenant_id).missing
        except Exception:  # noqa: BLE001 - an unreadable settings table reads as "not set"
            logger.exception("discovery capabilities: settings unreadable")
            session.rollback()
            missing = ["tenant.country", "tenant.domain_endings"]
    return {
        "live_fetch": listing_live_fetch_enabled(),
        "browser_available": browser_available(),
        "providers": PROVIDERS,
        "settings": {"missing": missing},
    }


@router.post("/previews")
def post_preview(body: PreviewBody, user: dict = Depends(require_roles(Role.STEWARD))):
    tenant_id = tenant_id_from_user(user)
    try:
        request = web_preview.normalize_request(body.model_dump())
    except web_preview.RequestError as exc:
        return _error(422, exc.code, str(exc))
    with SessionLocal() as session:
        if request["scope"] in (SCOPE_CUSTOMER, SCOPE_DOMAIN, SCOPE_UNLINKED):
            customer = session.get(DimCustomer, int(request["customer_id"]))
            if not isinstance(customer, DimCustomer) or str(customer.tenant_id) != tenant_id:
                return _error(422, "customer_not_found", "That customer is not in this tenant.")
        missing = load_discovery_settings(session, tenant_id).missing_for(request["scope"])
    if missing:
        return _error(
            409,
            "settings_missing",
            "Set the tenant country and domain endings in Settings → Discovery.",
            missing=missing,
        )
    if not listing_live_fetch_enabled():
        return _error(
            409,
            "live_fetch_off",
            "Live page fetching is off. Set CIP_LISTING_LIVE_FETCH=1 in apps/api/.env or enable it on the worker.",
        )

    preview_id = web_preview.new_preview_id()
    started_by = {
        "id": str(user.get("id") or "") or None,
        "name": user.get("display_name") or None,
    }
    try:
        store = get_plan_store()
        running = store.acquire(tenant_id, preview_id)
        if running is not None:
            return _error(409, "preview_running", "A preview is already running.", preview_id=running)
        try:
            store.save(
                tenant_id,
                preview_id,
                web_preview.new_plan(tenant_id, preview_id, request, started_by=started_by),
                promote_latest=True,
            )
            dispatch_preview(tenant_id, preview_id, request)
        except Exception:
            store.release(tenant_id, preview_id)
            raise
    except web_preview.StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    except Exception:  # noqa: BLE001
        logger.exception("discovery preview could not be queued")
        return _error(503, "dispatch_failed", "The preview could not be queued. Try again shortly.")
    return JSONResponse(status_code=202, content={"preview_id": preview_id, "status": web_preview.STATUS_QUEUED})


# What a person would call the work a queued run waits behind. The longest matching prefix wins.
WORK_LABELS = {
    "imports.": "an import",
    "reports.": "a scheduled report",
    "customers.": "a customer merge",
    "distributors.": "a distributor merge",
    "listing_capture.poll_listings": "price checks",
    "listing_capture.fetch_now": "price checks",
    "listing_capture.autoconfigure_sites": "price reading setup",
    "listing_capture.match_listings": "product page matching",
    "listing_capture.start_matching": "product page matching",
    "listing_capture.discovery_preview": "another discovery run",
    "listing_capture.competition_preview": "a competition search",
}


def waiting_for() -> dict[str, Any]:
    """Why a queued run has not started: the worker is busy, not running, or about to take it."""
    from app.worker.liveness import running_tasks

    running = running_tasks()
    if running is None:
        return {"reason": "worker_not_running", "label": None, "since": None}
    if not running:
        return {"reason": "starting", "label": None, "since": None}
    task = running[0]
    name = str(task.get("name") or "")
    known = [prefix for prefix in WORK_LABELS if name.startswith(prefix)]
    return {
        "reason": "worker_busy",
        "label": WORK_LABELS[max(known, key=len)] if known else "other background work",
        "since": task.get("since"),
    }


def _run_summary(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    if plan is None:
        return None
    request = plan.get("request") if isinstance(plan.get("request"), dict) else {}
    return {
        "waiting_for": waiting_for() if plan.get("status") == web_preview.STATUS_QUEUED else None,
        "preview_id": plan.get("preview_id"),
        "status": plan.get("status"),
        "progress": plan.get("progress") or {"done": 0, "total": 0},
        "created_at": plan.get("created_at"),
        "finished_at": plan.get("finished_at"),
        "started_by": plan.get("started_by"),
        "error": plan.get("error"),
        "scope": request.get("scope"),
    }


@router.get("/current")
def get_current(user: dict = Depends(get_current_user)):
    """The tenant's latest discovery run, including one that has finished. Readable after leaving the page."""
    tenant_id = tenant_id_from_user(user)
    try:
        store = get_plan_store()
        preview_id = store.latest(tenant_id)
        plan = store.load(tenant_id, preview_id) if preview_id else None
    except web_preview.StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    return {"run": _run_summary(plan)}


@router.get("/unlinked-sites")
def get_unlinked_sites(customer_id: int = Query(...), user: dict = Depends(get_current_user)):
    """The sites one customer has listings with no product on, for the optional rerun."""
    from sqlalchemy import func, select

    from app.models.listing_capture import CustomerListing
    from app.models.listing_site import ListingSite

    tenant_id = tenant_id_from_user(user)
    site_key = func.lower(func.trim(CustomerListing.marketplace))
    with SessionLocal() as session:
        rows = session.execute(
            select(ListingSite.site_key, ListingSite.display_name, func.count(CustomerListing.id))
            .join(CustomerListing, site_key == ListingSite.site_key)
            .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
            .where(
                ListingSite.tenant_id == tenant_id,
                DimCustomer.tenant_id == tenant_id,
                CustomerListing.customer_id == customer_id,
                CustomerListing.product_id.is_(None),
            )
            .group_by(ListingSite.site_key, ListingSite.display_name)
            .order_by(ListingSite.display_name)
        ).all()
    return {
        "items": [
            {"site_key": key, "display_name": name or key, "unlinked": int(count)}
            for key, name, count in rows
        ]
    }


@router.get("/matching")
def get_matching(user: dict = Depends(get_current_user)):
    """The latest automatic matching run of every customer and site. Read only."""
    from sqlalchemy import select

    from app.services.listing_capture.match_schedule import list_runs

    tenant_id = tenant_id_from_user(user)
    try:
        runs = list_runs(tenant_id)
    except Exception:  # noqa: BLE001 - the run store is optional for reading the page
        logger.exception("matching runs could not be read")
        return _error(503, "store_unavailable", "The matching runs could not be read. Try again shortly.")
    ids = {int(run["customer_id"]) for run in runs}
    names: dict[int, str] = {}
    if ids:
        with SessionLocal() as session:
            names = {
                int(key): name
                for key, name in session.execute(
                    select(DimCustomer.id, DimCustomer.name).where(
                        DimCustomer.tenant_id == tenant_id, DimCustomer.id.in_(ids)
                    )
                ).all()
            }
    return {
        "items": [
            {**run, "customer_name": names[int(run["customer_id"])]}
            for run in runs
            if int(run["customer_id"]) in names
        ]
    }


@router.get("/previews/{preview_id}")
def get_preview(preview_id: str, user: dict = Depends(get_current_user)):
    tenant_id = tenant_id_from_user(user)
    try:
        plan = get_plan_store().load(tenant_id, preview_id)
    except web_preview.StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    if plan is None:
        return {
            "preview_id": preview_id,
            "status": web_preview.STATUS_EXPIRED,
            "progress": {"done": 0, "total": 0},
            "applied": None,
            "result": None,
        }
    allowed = None
    result = plan.get("result")
    if visibility.restricted_scope():
        with SessionLocal() as session:
            allowed = visibility.visible_ids(session, tenant_id)
            editable = visibility.caller_editable_ids(session, tenant_id, allowed)
        result = visibility.project_result(result, allowed, editable)
    return {
        "preview_id": preview_id,
        "status": plan.get("status"),
        "progress": plan.get("progress") or {"done": 0, "total": 0},
        "applied": visibility.project_receipt(plan.get("applied"), allowed),
        "result": result,
        "error": plan.get("error"),
        "created_at": plan.get("created_at"),
        "finished_at": plan.get("finished_at"),
        "started_by": plan.get("started_by"),
    }


@router.post("/previews/{preview_id}/cancel")
def post_cancel(preview_id: str, user: dict = Depends(require_roles(Role.STEWARD))):
    """Stop a queued or running preview and release the tenant lock so another preview can start."""
    tenant_id = tenant_id_from_user(user)
    try:
        store = get_plan_store()
        plan = store.load(tenant_id, preview_id)
    except web_preview.StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")
    if plan is None:
        return _error(404, "preview_expired", "This preview expired. Start a new preview.")
    if plan.get("status") not in (web_preview.STATUS_QUEUED, web_preview.STATUS_RUNNING):
        return {"run": _run_summary(plan)}
    store.request_cancel(tenant_id, preview_id)
    plan["status"] = web_preview.STATUS_CANCELLED
    plan["finished_at"] = datetime.now(UTC).isoformat()
    store.save(tenant_id, preview_id, plan)
    store.release(tenant_id, preview_id)
    logger.info("discovery preview %s cancelled", preview_id)
    return {"run": _run_summary(plan)}


def _complete_apply_receipt(applied: dict[str, Any]) -> dict[str, Any]:
    from app.services.listing_capture.web_discovery.apply import empty_counts

    receipt = {**empty_counts(), **applied}
    if not isinstance(receipt.get("skipped"), list):
        receipt["skipped"] = []
    return receipt


def _visible_apply_receipt(tenant_id: str, applied: dict[str, Any]) -> dict[str, Any]:
    allowed = None
    if visibility.restricted_scope():
        with SessionLocal() as session:
            allowed = visibility.visible_ids(session, tenant_id)
    return visibility.project_receipt(applied, allowed) or {}


@router.post("/previews/{preview_id}/apply")
def post_apply(preview_id: str, user: dict = Depends(require_roles(Role.STEWARD))):
    tenant_id = tenant_id_from_user(user)
    from app.services.listing_capture.autoconfig_schedule import (
        read_apply_intent,
        save_apply_intent,
    )

    store = None
    try:
        store = get_plan_store()
    except web_preview.StoreUnavailable:
        store = None

    applied: dict[str, Any] | None = None
    recovered = False
    try:
        with SessionLocal() as session:
            from sqlalchemy import text

            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"wd_apply:{tenant_id}:{preview_id}"},
            )
            committed = load_committed_apply(session, tenant_id, preview_id)
            if committed is not None:
                applied = committed
                recovered = True
            elif store is None:
                intent = read_apply_intent(tenant_id, preview_id) or {}
                receipt = intent.get("receipt") if isinstance(intent.get("receipt"), dict) else None
                if receipt:
                    applied = dict(receipt)
                    recovered = True
                elif intent.get("pairs"):
                    applied = {
                        "affected_pairs": list(intent["pairs"]),
                        "counts_unavailable": True,
                        "plan_saved": False,
                    }
                    recovered = True
                else:
                    return _error(
                        503,
                        "store_unavailable",
                        "The preview store is not reachable. Try again shortly.",
                    )
            else:
                try:
                    applied = web_apply.apply_plan(
                        session, store, tenant_id=tenant_id, preview_id=preview_id, user=user
                    )
                except web_preview.StoreUnavailable:
                    session.rollback()
                    committed = load_committed_apply(session, tenant_id, preview_id)
                    if committed is None:
                        raise
                    applied = committed
                    recovered = True
                except Exception:
                    session.rollback()
                    raise
    except ApplyLookupError:
        return _error(
            503,
            "apply_lookup_failed",
            "The saved Apply result could not be read. Try again shortly.",
        )
    except web_apply.ApplyError as exc:
        return _error(exc.status_code, exc.code, str(exc))
    except web_preview.StoreUnavailable:
        return _error(503, "store_unavailable", "The preview store is not reachable. Try again shortly.")

    applied = _complete_apply_receipt(applied or {})
    intent = read_apply_intent(tenant_id, preview_id) or {}
    if applied.get("setup_dispatches"):
        return _visible_apply_receipt(tenant_id, applied)
    saved_dispatches = intent.get("setup_dispatches")
    if not saved_dispatches and isinstance(intent.get("receipt"), dict):
        saved_dispatches = intent["receipt"].get("setup_dispatches")
    if store is not None and hasattr(store, "load"):
        try:
            plan = store.load(tenant_id, preview_id)
        except web_preview.StoreUnavailable:
            plan = None
        if isinstance(plan, dict) and isinstance(plan.get("applied"), dict):
            plan_dispatches = plan["applied"].get("setup_dispatches")
            if isinstance(plan_dispatches, list) and plan_dispatches:
                saved_dispatches = plan_dispatches
    if (
        str(intent.get("preview_id") or preview_id) == str(preview_id)
        and isinstance(saved_dispatches, list)
        and saved_dispatches
    ):
        return _visible_apply_receipt(tenant_id, {**applied, "setup_dispatches": list(saved_dispatches)})
    pairs = list({(int(pair["customer_id"]), str(pair["site_key"])): pair
                  for pair in [*(applied.get("confirmed_pairs") or []), *(applied.get("affected_pairs") or [])]}.values())
    if not pairs:
        pairs = list(intent.get("pairs") or [])
    if recovered and (int(applied.get("sites_confirmed") or 0) > 0 or pairs):
        unknown = [
            {
                "customer_id": int(pair["customer_id"]),
                "site_key": str(pair["site_key"]),
                "queued": False,
                "reason": "dispatch_unknown",
                "status": "unknown",
            }
            for pair in pairs
        ]
        return _visible_apply_receipt(tenant_id, {**applied, "setup_dispatches": unknown, "dispatch_unknown": True})
    if int(applied.get("sites_confirmed") or 0) > 0 or pairs:
        applied = {
            **applied,
            "setup_dispatches": _dispatch_confirmed_pairs(tenant_id, pairs, preview_id=preview_id,
                                                        activations=applied.get("activations")),
        }
        save_apply_intent(
            tenant_id,
            preview_id,
            pairs,
            receipt={**applied, "setup_dispatches": applied["setup_dispatches"]},
        )
        if store is not None:
            _store_apply_dispatches(store, tenant_id, preview_id, applied)
        try:
            with SessionLocal() as session:
                from app.models.steward_audit import StewardAuditEvent
                from sqlalchemy import select

                row = session.scalar(
                    select(StewardAuditEvent)
                    .where(
                        StewardAuditEvent.action == "discovery_apply",
                        StewardAuditEvent.payload_json["preview_id"].astext == str(preview_id),
                        StewardAuditEvent.payload_json["tenant_id"].astext == str(tenant_id),
                    )
                    .order_by(StewardAuditEvent.id.desc())
                )
                if row is not None and isinstance(row.payload_json, dict):
                    row.payload_json = {
                        **row.payload_json,
                        "setup_dispatches": list(applied["setup_dispatches"]),
                    }
                    session.commit()
        except Exception:  # noqa: BLE001 - dispatch already happened; cache may still hold it
            logger.exception("discovery apply %s: could not keep dispatch evidence", preview_id)
    return _visible_apply_receipt(tenant_id, applied)


@router.get("/site-candidates")
def get_site_candidates(
    status: str = Query(default=WEB_SITE_PROPOSED),
    user: dict = Depends(get_current_user),
):
    if status not in (WEB_SITE_PROPOSED, WEB_SITE_CONFIRMED, WEB_SITE_REJECTED):
        return _error(422, "status_invalid", "status must be proposed, confirmed or rejected")
    with SessionLocal() as session:
        tenant_id = tenant_id_from_user(user)
        if status == WEB_SITE_PROPOSED:
            grouped = web_apply.read_proposed_queue(session, tenant_id)
            if visibility.restricted_scope():
                allowed = visibility.visible_ids(session, tenant_id)
                for rows in grouped.values():
                    for row in rows:
                        row["evidence"] = visibility.site_evidence(row.get("evidence") or {}, allowed)
            session.rollback()
            return grouped
        items = web_apply.list_site_candidates(session, tenant_id, status)
        if visibility.restricted_scope():
            allowed = visibility.visible_ids(session, tenant_id)
            for row in items:
                row["evidence"] = visibility.site_evidence(row.get("evidence") or {}, allowed)
        return {
            "items": items,
            "no_longer_qualifies": [],
        }


@router.post("/other-sellers/reject")
def post_other_seller_reject(
    body: OtherSellerRejectBody,
    user: dict = Depends(require_roles(Role.STEWARD)),
):
    tenant_id = tenant_id_from_user(user)
    with SessionLocal() as session:
        try:
            result = web_apply.reject_other_seller(
                session,
                tenant_id=tenant_id,
                customer_id=body.customer_id,
                domain=body.domain,
                user=user,
            )
            session.commit()
        except web_apply.ApplyError as exc:
            session.rollback()
            return _error(exc.status_code, exc.code, str(exc))
        except Exception:
            session.rollback()
            raise
    return result


@router.post("/site-candidates/{candidate_id}")
def post_site_candidate(
    candidate_id: int,
    body: CandidateDecisionBody,
    user: dict = Depends(require_roles(Role.STEWARD)),
):
    tenant_id = tenant_id_from_user(user)
    with SessionLocal() as session:
        try:
            result = web_apply.decide_site_candidate(
                session,
                tenant_id=tenant_id,
                candidate_id=candidate_id,
                action=body.action,
                user=user,
            )
            session.commit()
        except web_apply.ApplyError as exc:
            session.rollback()
            return _error(exc.status_code, exc.code, str(exc))
        except Exception:
            session.rollback()
            raise
    customer_id = result.pop("customer_id", None)
    site_key = result.pop("site_key", None)
    if (
        body.action == "confirm"
        and result.get("status") == WEB_SITE_CONFIRMED
        and customer_id is not None
        and site_key
    ):
        outcome = dispatch_autoconfigure(
            tenant_id,
            customer_id=int(customer_id),
            site_key=str(site_key),
            discovery_cycle_id=f"site-confirm:{candidate_id}",
        )
        result["setup"] = _setup_dispatch_row(
            {"customer_id": int(customer_id), "site_key": str(site_key)},
            outcome if isinstance(outcome, dict) else None,
        )
    return result
