"""When the listing-site autoconfigure task is asked to run outside its beat slot.

Two triggers, both thin and both honouring the gates that already exist:

* **Worker start** (``run_startup_autoconfigure``). When the worker comes up it asks for one
  scheduled-mode run, so discovery does not wait for the next 05:20 UTC beat slot. Beat being
  off does not skip this. The tenant setting ``discovery.schedule_enabled`` and both saved
  timings still do. A record in the run-state
  store, also written by every scheduled run, keeps a restart inside that tenant's saved
  debounce from running discovery again. A tenant with the schedule on but either timing unset
  is skipped. Nothing is filled in.
* **After a site is confirmed** (``request_autoconfigure_after_confirm``). A confirmed
  ``customer_web_site`` is only a site key until autoconfigure has searched it and set its reader,
  so a confirm asks for an on-demand run for that (customer, site) pair only. A second confirm
  of the same pair inside ``discovery.confirm_coalesce_seconds`` shares that pair's run. A
  confirm of a different pair queues its own run. When the wait is unset, the run is queued
  at once. The scheduled beat still needs the schedule switch and both saved timings.

Nothing here names a site, a customer or a domain, and nothing here confirms or links anything.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.services.listing_capture import site_pause as site_pause_mod
from app.services.listing_capture.site_pause import (
    RUN_STATE_PREFIX,
    RUN_STATE_TTL_SECONDS,
    RedisSitePauseStore,
    SitePauseStore,
    _database_name,
    _redis_client,
    load_run_state,
    save_run_state,
)

logger = logging.getLogger(__name__)

AUTOCONFIGURE_TASK_NAME = "listing_capture.autoconfigure_sites"
FETCH_NOW_TASK_NAME = "listing_capture.fetch_now"
SCHEDULED_RUN_KEY = "autoconfigure:last_scheduled_run"
CONFIRM_REQUEST_KEY_PREFIX = "autoconfigure:after_confirm:"
CONTINUATION_KEY_PREFIX = "autoconfigure:continuation:"
CONTINUATION_INDEX_PREFIX = "autoconfigure:continuations:"
CONTINUATION_STALE_SECONDS = 20 * 60
CONTINUATION_ACTIVE = frozenset({"queued", "running"})
CONTINUATION_RETRYABLE = frozenset({"enqueue_failed", "interrupted", "finished"})
APPLY_INTENT_PREFIX = "autoconfigure:apply_intent:"
FETCH_NOW_BATCH = 50


def scheduled_run_key(tenant_id: str) -> str:
    return f"{SCHEDULED_RUN_KEY}:{tenant_id}"


def continuation_pair_key(tenant_id: str, customer_id: int, site_key: str) -> str:
    site = str(site_key).strip().lower()
    return f"{CONTINUATION_KEY_PREFIX}{tenant_id}:{int(customer_id)}:{site}"


def continuation_index_key(tenant_id: str) -> str:
    return f"{CONTINUATION_INDEX_PREFIX}{tenant_id}"


def pair_id(customer_id: int, site_key: str) -> str:
    return f"{int(customer_id)}:{str(site_key).strip().lower()}"


def apply_intent_key(tenant_id: str, preview_id: str) -> str:
    return f"{APPLY_INTENT_PREFIX}{tenant_id}:{preview_id}"


class UnavailableContinuationStore:
    """Fail closed when Redis cannot own cross-process continuation state."""

    def _fail(self) -> None:
        raise RuntimeError("shared continuation store unavailable")

    def get(self, marketplace: str) -> dict[str, Any] | None:
        self._fail()
        return None

    def set(self, marketplace: str, record: dict[str, Any], *, ttl_seconds: int) -> None:
        self._fail()

    def delete(self, marketplace: str) -> None:
        self._fail()

    def set_if_absent(
        self, marketplace: str, record: dict[str, Any], *, ttl_seconds: int
    ) -> bool:
        self._fail()
        return False

    def compare_and_set(
        self,
        marketplace: str,
        *,
        attempt_id: str,
        statuses: frozenset[str],
        record: dict[str, Any],
        ttl_seconds: int,
        expected_revision: int | None = None,
    ) -> bool:
        self._fail()
        return False

    def add_member(self, name: str, member: str, *, ttl_seconds: int) -> None:
        self._fail()

    def members(self, name: str) -> list[str]:
        self._fail()
        return []


def default_continuation_store() -> SitePauseStore:
    """Shared Redis ownership for API reservations and worker claims. No process-local fallback."""
    try:
        client = _redis_client()
        client.ping()
    except site_pause_mod._REDIS_UNREACHABLE_ERRORS:
        return UnavailableContinuationStore()
    return RedisSitePauseStore(client, prefix=f"{RUN_STATE_PREFIX}{_database_name()}:")


def _store(store: SitePauseStore | None) -> SitePauseStore:
    return store if store is not None else default_continuation_store()


Enqueue = Callable[..., Any]


def _now() -> datetime:
    return datetime.now(UTC)


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _send_task(*, kwargs: dict[str, Any], countdown: int | None = None) -> Any:
    from app.worker.celery_app import celery_app

    options: dict[str, Any] = {"ignore_result": True}
    if countdown is not None:
        options["countdown"] = int(countdown)
    return celery_app.send_task(AUTOCONFIGURE_TASK_NAME, kwargs=kwargs, **options)


def save_pair_continuation(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    record: dict[str, Any],
    *,
    store: SitePauseStore | None = None,
) -> None:
    """Keep the latest setup continuation for one pair. Never raises."""
    key = str(site_key).strip().lower()
    payload = {
        **record,
        "tenant_id": str(tenant_id),
        "customer_id": int(customer_id),
        "site_key": key,
    }
    target = _store(store)
    try:
        target.set(
            continuation_pair_key(tenant_id, int(customer_id), key),
            payload,
            ttl_seconds=RUN_STATE_TTL_SECONDS,
        )
        target.add_member(
            continuation_index_key(tenant_id),
            pair_id(int(customer_id), key),
            ttl_seconds=RUN_STATE_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        logger.warning("listing capture: could not keep the pair continuation", exc_info=True)


def read_pair_continuation(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The saved continuation, with a stale queued or running record read as interrupted."""
    try:
        record = _store(store).get(continuation_pair_key(tenant_id, int(customer_id), site_key))
    except Exception:  # noqa: BLE001
        logger.warning("listing capture: could not read the pair continuation", exc_info=True)
        return None
    if not record:
        return None
    return _with_stale_status(dict(record), now=now or _now())


def list_pair_continuations(
    tenant_id: str,
    *,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    listed, unavailable = try_list_pair_continuations(tenant_id, store=store, now=now)
    if unavailable:
        return {}
    return listed


def try_list_pair_continuations(
    tenant_id: str,
    *,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return continuations and whether the membership read failed."""
    try:
        members = _store(store).members(continuation_index_key(tenant_id))
    except Exception:  # noqa: BLE001
        logger.warning("listing capture: could not list pair continuations", exc_info=True)
        return {}, True
    moment = now or _now()
    out: dict[str, dict[str, Any]] = {}
    target = _store(store)
    for key in members:
        if ":" not in str(key):
            continue
        customer_text, site_key = str(key).split(":", 1)
        try:
            customer_id = int(customer_text)
        except ValueError:
            continue
        try:
            raw = target.get(continuation_pair_key(tenant_id, customer_id, site_key))
        except Exception:  # noqa: BLE001
            logger.warning("listing capture: could not read a pair continuation", exc_info=True)
            return {}, True
        if not raw:
            continue
        out[str(key)] = _with_stale_status(dict(raw), now=moment)
    return out, False


def save_apply_intent(
    tenant_id: str,
    preview_id: str,
    pairs: list[dict[str, Any]],
    *,
    receipt: dict[str, Any] | None = None,
    store: SitePauseStore | None = None,
) -> None:
    payload = {
        "tenant_id": str(tenant_id),
        "preview_id": str(preview_id),
        "pairs": [
            {
                "customer_id": int(row["customer_id"]),
                "site_key": str(row["site_key"]).strip().lower(),
            }
            for row in pairs
            if row.get("customer_id") is not None and row.get("site_key")
        ],
    }
    if isinstance(receipt, dict):
        payload["receipt"] = dict(receipt)
        if isinstance(receipt.get("setup_dispatches"), list):
            payload["setup_dispatches"] = list(receipt["setup_dispatches"])
    try:
        _store(store).set(
            apply_intent_key(tenant_id, preview_id),
            payload,
            ttl_seconds=RUN_STATE_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001
        logger.warning("listing capture: could not keep apply dispatch intent", exc_info=True)


def read_apply_intent(
    tenant_id: str, preview_id: str, *, store: SitePauseStore | None = None
) -> dict[str, Any] | None:
    try:
        record = _store(store).get(apply_intent_key(tenant_id, preview_id))
    except Exception:  # noqa: BLE001
        logger.warning("listing capture: could not read apply dispatch intent", exc_info=True)
        return None
    return dict(record) if isinstance(record, dict) else None


def _with_stale_status(record: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    status = str(record.get("status") or "")
    if status in CONTINUATION_ACTIVE:
        stamp = _parse(record.get("started_at") if status == "running" else record.get("run_at"))
        if stamp is None:
            stamp = _parse(record.get("queued_at"))
        if stamp is not None and (now - stamp).total_seconds() > CONTINUATION_STALE_SECONDS:
            record["status"] = "interrupted"
            record["reason"] = "interrupted"
    if isinstance(record.get("poll"), dict):
        poll = _poll_state(record["poll"])
        for batch in poll["batches"]:
            state = batch.get("status")
            if state not in {"planned", "queued", "running"}:
                continue
            stamp = _parse(
                batch.get("claimed_at") if state == "running" else batch.get("accepted_at")
            ) or _parse(
                poll.get("queued_at") or record.get("started_at") or record.get("finished_at")
            )
            abandoned_plan = state == "planned" and record.get("status") in {
                "finished", "interrupted",
            }
            expired = (
                stamp is not None and (now - stamp).total_seconds() > CONTINUATION_STALE_SECONDS
            )
            if abandoned_plan or expired:
                if state == "planned":
                    batch["status"] = "retired"
                    batch["publication_reason"] = "publication_unknown"
                    poll["publication_reason"] = "publication_unknown"
                else:
                    batch["status"] = "lost"
                    for item in batch["listing_ids"]:
                        poll["outcomes"].setdefault(str(item), "lost")
        record["poll"] = _finalize_poll_status(poll)
        # A fresh accepted or claimed chunk extends ownership even if setup's
        # original start time is old. The worker remains visible and coalesced.
        if status == "running" and _poll_in_flight(record["poll"]):
            record["status"] = "running"
            record.pop("reason", None)
    return record


def _owned_transition(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str | None,
    statuses: frozenset[str],
    record: dict[str, Any] | None = None,
    store: SitePauseStore | None,
    mutate: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
) -> bool:
    if not attempt_id:
        return False
    key = continuation_pair_key(tenant_id, int(customer_id), site_key)
    target = _store(store)
    for _ in range(8):
        try:
            current = target.get(key) or {}
        except Exception:  # noqa: BLE001
            logger.warning(
                "listing capture: could not update pair continuation ownership",
                exc_info=True,
            )
            return False
        if str(current.get("attempt_id") or "") != str(attempt_id):
            return False
        if str(current.get("status") or "") not in statuses:
            return False
        revision = int(current.get("revision") or 0)
        next_record = mutate(dict(current)) if mutate is not None else dict(record or {})
        if next_record is None:
            return False
        payload = {
            **next_record,
            "tenant_id": str(tenant_id),
            "customer_id": int(customer_id),
            "site_key": str(site_key).strip().lower(),
            "attempt_id": str(attempt_id),
            "revision": revision + 1,
        }
        try:
            if target.compare_and_set(
                key,
                attempt_id=str(attempt_id),
                statuses=statuses,
                record=payload,
                ttl_seconds=RUN_STATE_TTL_SECONDS,
                expected_revision=revision,
            ):
                return True
        except Exception:  # noqa: BLE001
            logger.warning(
                "listing capture: could not update pair continuation ownership",
                exc_info=True,
            )
            return False
    return False


def claim_pair_continuation(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str | None,
    task_id: str | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    """Only the reserved attempt may start setup. Duplicate or stale deliveries return False."""
    moment = now or _now()

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        if _with_stale_status(dict(current), now=moment).get("status") != "queued":
            return None
        return {
            **current,
            "status": "running",
            "started_at": moment.isoformat(),
            "task_id": task_id or current.get("task_id"),
        }

    return _owned_transition(
        tenant_id,
        customer_id,
        site_key,
        attempt_id=attempt_id,
        statuses=frozenset({"queued"}),
        store=store,
        mutate=mutate,
    )


def mark_pair_continuation_running(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    task_id: str | None = None,
    attempt_id: str | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    return claim_pair_continuation(
        tenant_id,
        customer_id,
        site_key,
        attempt_id=attempt_id,
        task_id=task_id,
        store=store,
        now=now,
    )


def mark_pair_continuation_finished(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    task_id: str | None = None,
    attempt_id: str | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    finished_at = (now or _now()).isoformat()

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        return {
            **current,
            "status": "finished",
            "finished_at": finished_at,
            "task_id": task_id or current.get("task_id"),
        }

    return _owned_transition(
        tenant_id,
        customer_id,
        site_key,
        attempt_id=attempt_id,
        statuses=frozenset({"running", "queued"}),
        store=store,
        mutate=mutate,
    )


def mark_pair_continuation_interrupted(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    task_id: str | None = None,
    attempt_id: str | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    return _owned_transition(
        tenant_id,
        customer_id,
        site_key,
        attempt_id=attempt_id,
        statuses=frozenset({"running", "queued"}),
        mutate=lambda record: {
            **record,
            "status": "interrupted",
            "reason": "interrupted",
            "finished_at": (now or _now()).isoformat(),
            "task_id": task_id or record.get("task_id"),
        },
        store=store,
    )


def eligible_pair_listing_ids(
    session: Any, *, tenant_id: str, customer_id: int, site_key: str
) -> list[int] | None:
    """Listing IDs the poll can read for one tenant, customer and site.

    Revalidated here so a later fetch cannot widen to another pair. Unlinked URLs
    stay out: a poll is not proof that a listing is linked. None means the
    reader is missing, so the lookup cannot establish a new eligibility scope.
    """
    from sqlalchemy import func, select
    from sqlalchemy.orm import selectinload

    from app.models.dimensions import DimCustomer
    from app.models.listing_capture import CustomerListing
    from app.models.listing_site import ListingSite
    from app.services.listing_capture.adapters import configured_adapter
    from app.services.listing_capture.registry import POLLED_LISTING_STATUSES
    from app.services.listing_capture.sites import site_config_from_row

    key = str(site_key).strip().lower()
    site = session.scalar(
        select(ListingSite)
        .options(selectinload(ListingSite.sellers))
        .where(
            ListingSite.tenant_id == str(tenant_id),
            ListingSite.site_key == key,
        )
    )
    if site is None or configured_adapter(site_config_from_row(site)) is None:
        return None
    from app.models.dimensions import DimProduct

    rows = session.scalars(
        select(CustomerListing.id)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .join(DimProduct, DimProduct.id == CustomerListing.product_id)
        .where(
            DimCustomer.tenant_id == str(tenant_id),
            DimCustomer.merged_into_customer_id.is_(None),
            DimProduct.tenant_id == str(tenant_id),
            CustomerListing.customer_id == int(customer_id),
            func.lower(func.trim(CustomerListing.marketplace)) == key,
            CustomerListing.status.in_(POLLED_LISTING_STATUSES),
            CustomerListing.product_id.is_not(None),
            CustomerListing.url.is_not(None),
            CustomerListing.url != "",
        )
        .order_by(CustomerListing.id)
    ).all()
    return [int(item) for item in rows]


def note_scheduled_run(
    *, tenant_id: str, store: SitePauseStore | None = None, now: datetime | None = None
) -> None:
    """Record that a scheduled run is starting for one tenant.

    Beat or worker start. Never raises.
    """
    save_run_state(scheduled_run_key(tenant_id), {"at": (now or _now()).isoformat()}, store=store)


def _timing(session: Any, tenant_id: str) -> tuple[timedelta, int] | None:
    """The tenant's debounce and confirm wait, or None when either is unset."""
    from app.services.tenant_settings import (
        KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS,
        KEY_DISCOVERY_RUN_DEBOUNCE_HOURS,
        get_setting,
    )

    hours = get_setting(session, tenant_id, KEY_DISCOVERY_RUN_DEBOUNCE_HOURS)
    seconds = get_setting(session, tenant_id, KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
        return None
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or int(seconds) != float(seconds)
    ):
        return None
    if int(seconds) <= 0:
        return None
    return timedelta(hours=float(hours)), int(seconds)


def due_scheduled_tenants(
    session: Any, *, store: SitePauseStore | None = None, now: datetime | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Tenants whose schedule is on, both timings are saved, and the debounce has elapsed.

    A tenant with the schedule on but either timing missing is skipped. Nothing is filled in.
    """
    from app.services.tenant_settings import KEY_DISCOVERY_SCHEDULE, tenants_with_true

    moment = now or _now()
    due: list[str] = []
    skipped: list[dict[str, Any]] = []
    for tenant_id in tenants_with_true(session, KEY_DISCOVERY_SCHEDULE):
        timing = _timing(session, tenant_id)
        if timing is None:
            skipped.append({"tenant_id": tenant_id, "reason": "discovery_timing_not_configured"})
            continue
        debounce, _seconds = timing
        last = _parse((load_run_state(scheduled_run_key(tenant_id), store=store) or {}).get("at"))
        if last is not None and moment - last < debounce:
            skipped.append(
                {"tenant_id": tenant_id, "reason": "debounced", "last_run_at": last.isoformat()}
            )
            continue
        due.append(tenant_id)
    return due, skipped


def coalesce_seconds_for(tenant_id: str) -> int:
    """The tenant's confirm wait. Unset means start the on-demand run at once."""
    from app.db.session_sync import SessionLocal
    from app.services.tenant_settings import KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS, get_setting

    try:
        with SessionLocal() as session:
            seconds = get_setting(session, tenant_id, KEY_DISCOVERY_CONFIRM_COALESCE_SECONDS)
    except Exception:  # noqa: BLE001 - a missing setting still queues the confirm run
        logger.exception("listing capture: could not read the confirm wait")
        return 0
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        return 0
    if int(seconds) != float(seconds) or int(seconds) < 0:
        return 0
    return int(seconds)


def run_startup_autoconfigure(
    *,
    enqueue: Enqueue | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
    beat_disabled: bool | None = None,
) -> dict[str, Any]:
    """Ask for one scheduled-mode autoconfigure run now that the worker is up. Never raises."""
    try:
        return _startup(
            enqueue=enqueue or _send_task,
            store=store,
            now=now or _now(),
            beat_disabled=beat_disabled,
        )
    except Exception:  # noqa: BLE001 - a worker must start even if this hook cannot
        logger.exception(
            "listing capture startup discovery: hook failed; the daily beat still applies"
        )
        return {"skipped": True, "reason": "hook_failed"}


def _startup(
    *,
    enqueue: Enqueue,
    store: SitePauseStore | None,
    now: datetime,
    beat_disabled: bool | None,
) -> dict[str, Any]:
    _ = beat_disabled
    from app.db.session_sync import SessionLocal

    try:
        with SessionLocal() as session:
            due, skipped = due_scheduled_tenants(session, store=store, now=now)
    except Exception:  # noqa: BLE001 - the caller already swallows hook failures
        raise
    if not due and not skipped:
        logger.info("listing capture startup discovery: skipped (discovery_schedule_off)")
        return {"skipped": True, "reason": "discovery_schedule_off"}
    if not due:
        logger.info("listing capture startup discovery: skipped (%s)", skipped)
        return {"skipped": True, "reason": "no_tenant_due", "tenants": skipped}
    for tenant_id in due:
        note_scheduled_run(tenant_id=tenant_id, store=store, now=now)
    enqueue(kwargs={"tenant_ids": due, "startup": True})
    logger.info(
        "listing capture startup discovery: queued one scheduled run for %s tenant(s)", len(due)
    )
    return {"skipped": False, "queued": True, "tenants": len(due)}


def request_autoconfigure_after_confirm(
    tenant_id: str,
    *,
    customer_id: int | None = None,
    site_key: str | None = None,
    discovery_cycle_id: str | None = None,
    activation_listing_ids: list[int] | None = None,
    activation_markers: dict[str, str] | None = None,
    resume_pending: bool = False,
    enqueue: Enqueue | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
    coalesce_seconds: int | None = None,
) -> dict[str, Any]:
    """Queue an on-demand autoconfigure run for one confirmed (customer, site) pair.

    Never raises.
    """
    moment = now or _now()
    pair = ""
    site = str(site_key).strip().lower() if site_key else None
    if customer_id is not None and site:
        pair = f":{int(customer_id)}:{site}"
    key = f"{CONFIRM_REQUEST_KEY_PREFIX}{tenant_id}{pair}"
    attempt_id = None
    reserved_here = False
    try:
        seconds = (
            coalesce_seconds if coalesce_seconds is not None else coalesce_seconds_for(tenant_id)
        )
        run_at = moment + timedelta(seconds=int(seconds))
        if customer_id is not None and site:
            reserved = _reserve_pair_attempt(
                tenant_id,
                int(customer_id),
                site,
                discovery_cycle_id=discovery_cycle_id,
                activation_listing_ids=activation_listing_ids,
                activation_markers=activation_markers,
                resume_pending=resume_pending,
                store=store,
                now=moment,
                run_at=run_at,
            )
            if reserved.get("already"):
                return reserved["already"]
            attempt_id = reserved["attempt_id"]
            reserved_here = True
        due = _parse((load_run_state(key, store=store) or {}).get("run_at"))
        if due is not None and due > moment and attempt_id is None:
            return {"queued": False, "reason": "coalesced", "run_at": due.isoformat()}
        kwargs: dict[str, Any] = {"tenant_id": tenant_id, "on_demand": True}
        if customer_id is not None:
            kwargs["customer_id"] = int(customer_id)
        if site:
            kwargs["site_key"] = site
        if attempt_id:
            kwargs["attempt_id"] = attempt_id
        sent = (enqueue or _send_task)(kwargs=kwargs, countdown=int(seconds))
        save_run_state(key, {"run_at": run_at.isoformat()}, store=store)
        task_id = getattr(sent, "id", None)
        if customer_id is not None and site and attempt_id:
            _owned_transition(
                tenant_id,
                int(customer_id),
                site,
                attempt_id=attempt_id,
                statuses=frozenset({"queued"}),
                mutate=lambda current: {
                    **current,
                    "status": "queued",
                    "queued_at": moment.isoformat(),
                    "run_at": run_at.isoformat(),
                    "task_id": str(task_id) if task_id else current.get("task_id"),
                },
                store=store,
            )
        return {
            "queued": True,
            "run_at": run_at.isoformat(),
            "status": "queued",
            "attempt_id": attempt_id,
        }
    except Exception:  # noqa: BLE001 - the confirm is already saved; setup can be retried
        logger.exception("listing capture: could not queue autoconfigure after a site confirm")
        if reserved_here and attempt_id and customer_id is not None and site:
            _owned_transition(
                tenant_id,
                int(customer_id),
                site,
                attempt_id=str(attempt_id),
                statuses=frozenset({"queued"}),
                mutate=lambda current: {
                    **current,
                    "status": "enqueue_failed",
                    "reason": "enqueue_failed",
                    "queued_at": moment.isoformat(),
                    "attempt_id": str(attempt_id),
                },
                store=store,
            )
        return {"queued": False, "reason": "enqueue_failed"}


def _reserve_pair_attempt(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    discovery_cycle_id: str | None,
    activation_listing_ids: list[int] | None = None,
    activation_markers: dict[str, str] | None = None,
    resume_pending: bool = False,
    store: SitePauseStore | None,
    now: datetime,
    run_at: datetime,
    attempts_left: int = 8,
) -> dict[str, Any]:
    """Reserve one attempt before publication. Shared across processes."""
    target = _store(store)
    key = continuation_pair_key(tenant_id, int(customer_id), site_key)
    raw = target.get(key)
    current = _with_stale_status(dict(raw), now=now) if raw else None
    poll = current.get("poll") if isinstance((current or {}).get("poll"), dict) else None
    pending = dict((current or {}).get("pending_operations") or {})
    previous_cycle = (current or {}).get("discovery_cycle_id")
    seen = set((current or {}).get("seen_cycles") or [])
    if previous_cycle:
        seen.add(previous_cycle)
    fresh_cycle = bool(discovery_cycle_id and discovery_cycle_id not in seen)
    recovery_operation = bool(not discovery_cycle_id and activation_listing_ids)
    active = bool(current and (
        str(current.get("status") or "") in CONTINUATION_ACTIVE or _poll_in_flight(poll)
    ))
    if resume_pending and (not pending or active or (current or {}).get("status") != "finished"):
        return {"already": {"queued": False, "reason": "pending_not_ready"}}
    if resume_pending and raw and poll:
        outstanding = {}
        for cycle, operation in pending.items():
            ids = operation if isinstance(operation, list) else operation.get("listing_ids") or []
            markers = {} if isinstance(operation, list) else operation.get("markers") or {}
            covered = bool(ids) and all(poll.get("outcomes", {}).get(str(item)) in POLL_SUCCESS for item in ids)
            covered = covered and all(poll.get("observed_markers", {}).get(item) == marker for item, marker in markers.items())
            if not covered:
                outstanding[cycle] = operation
        if not outstanding:
            revision = int(raw.get("revision") or 0)
            if target.compare_and_set(
                key, attempt_id=str(raw.get("attempt_id") or ""),
                statuses=frozenset({str(raw.get("status") or "")}),
                record={**raw, "pending_operations": {}, "revision": revision + 1},
                ttl_seconds=RUN_STATE_TTL_SECONDS, expected_revision=revision,
            ):
                return {"already": {"queued": False, "reason": "already_finished", "status": "finished"}}
            if attempts_left > 1:
                return _reserve_pair_attempt(
                    tenant_id, customer_id, site_key, discovery_cycle_id=discovery_cycle_id,
                    activation_listing_ids=activation_listing_ids, activation_markers=activation_markers,
                    resume_pending=True, store=store, now=now, run_at=run_at, attempts_left=attempts_left - 1,
                )
            return {"already": {"queued": False, "reason": "enqueue_failed"}}
        pending = outstanding
    if resume_pending and poll and (
        poll.get("reason") in {"refused", "blocked", "live_fetch_not_enabled", "reader_not_configured"}
        or poll.get("refused_ids") or poll.get("blocked_ids") or poll.get("site_restriction")
    ):
        return {"already": {"queued": False, "reason": "pending_blocked"}}
    if fresh_cycle:
        pending[str(discovery_cycle_id)] = {
            "listing_ids": sorted(set(activation_listing_ids or [])),
            "markers": dict(activation_markers or {}),
        }
        seen.add(str(discovery_cycle_id))
    elif recovery_operation:
        pending["recovery"] = {"listing_ids": sorted(set(activation_listing_ids or [])),
                               "markers": dict(activation_markers or {})}
    if active:
        reason = "already_queued"
        if fresh_cycle or recovery_operation:
            assert raw is not None and current is not None
            revision = int(raw.get("revision") or 0)
            updated = {**raw, "pending_operations": pending, "seen_cycles": sorted(seen), "revision": revision + 1}
            if not target.compare_and_set(
                key, attempt_id=str(raw.get("attempt_id") or ""),
                statuses=frozenset({str(raw.get("status") or "")}), record=updated,
                ttl_seconds=RUN_STATE_TTL_SECONDS, expected_revision=revision,
            ):
                if attempts_left > 1:
                    return _reserve_pair_attempt(
                        tenant_id, customer_id, site_key, discovery_cycle_id=discovery_cycle_id,
                        activation_listing_ids=activation_listing_ids, resume_pending=resume_pending,
                        activation_markers=activation_markers,
                        store=store, now=now, run_at=run_at, attempts_left=attempts_left - 1,
                    )
                return {"already": {"queued": False, "reason": "enqueue_failed"}}
            reason = "activation_pending"
        return {
            "already": {
                "queued": False,
                "reason": reason,
                "run_at": current.get("run_at"),
                "status": current.get("status"),
            }
        }
    if discovery_cycle_id and not fresh_cycle:
        # Apply replay cannot publish a second attempt. Explicit setup retry
        # has no cycle ID and remains available for unfinished work.
        status = current.get("status")
        return {"already": {
            "queued": False,
            "reason": "enqueue_failed" if status == "enqueue_failed" else "already_finished",
            "run_at": current.get("run_at"),
            "status": status,
        }}
    attempt_id = uuid.uuid4().hex
    record = {
        "tenant_id": str(tenant_id),
        "customer_id": int(customer_id),
        "site_key": str(site_key).strip().lower(),
        "status": "queued",
        "attempt_id": attempt_id,
        "queued_at": now.isoformat(),
        "run_at": run_at.isoformat(),
        "revision": 0,
    }
    if discovery_cycle_id or previous_cycle:
        record["discovery_cycle_id"] = discovery_cycle_id or previous_cycle
    if seen:
        record["seen_cycles"] = sorted(seen)
    additions = set()
    refresh_markers = {}
    for operation in pending.values():
        if isinstance(operation, list):
            additions.update(int(item) for item in operation)
        else:
            additions.update(int(item) for item in operation.get("listing_ids") or [])
            refresh_markers.update(operation.get("markers") or {})
    recovered = _recover_poll_for_retry(
        (current or {}).get("poll"),
        attempt_id=attempt_id,
        preserve_complete=bool(additions or refresh_markers),
    )
    if recovered is not None:
        # A distinct committed preview is a new discovery cycle. On its first
        # successful eligibility lookup, admit new stock while retaining the
        # previous observations and outstanding exceptions. Ordinary retries
        # retain the established denominator.
        if pending:
            recovered["pending_scope_expansion"] = True
        for item, marker in refresh_markers.items():
            if recovered.get("observed_markers", {}).get(str(item)) == marker:
                continue
            previous = recovered["outcomes"].pop(str(item), None)
            if previous is not None:
                recovered.setdefault("previous_destination_outcomes", {})[str(item)] = previous
        # Do not invalidate coverage merely because registration arrived during
        # setup. The previous attempt may already have visited the new listing.
        recovered["listing_ids"] = list(dict.fromkeys([*recovered["listing_ids"], *sorted(additions)]))
        recovered = _finalize_poll_status(recovered)
        record["poll"] = recovered
    reserved = False
    if raw is None:
        reserved = target.set_if_absent(key, record, ttl_seconds=RUN_STATE_TTL_SECONDS)
    else:
        stored_status = str((raw or {}).get("status") or "")
        visible_status = str((current or {}).get("status") or "")
        can_retry = stored_status in CONTINUATION_RETRYABLE or visible_status == "interrupted"
        if can_retry:
            reserved = target.compare_and_set(
                key,
                attempt_id=str((raw or {}).get("attempt_id") or ""),
                statuses=frozenset({stored_status} if stored_status else CONTINUATION_RETRYABLE),
                record=record,
                ttl_seconds=RUN_STATE_TTL_SECONDS,
                expected_revision=int((raw or {}).get("revision") or 0),
            )
    if not reserved:
        if (fresh_cycle or resume_pending or recovery_operation) and attempts_left > 1:
            return _reserve_pair_attempt(
                tenant_id, customer_id, site_key, discovery_cycle_id=discovery_cycle_id,
                activation_listing_ids=activation_listing_ids, resume_pending=resume_pending,
                activation_markers=activation_markers,
                store=store, now=now, run_at=run_at, attempts_left=attempts_left - 1,
            )
        latest = (
            read_pair_continuation(
                tenant_id, customer_id, site_key, store=store, now=now
            )
            or {}
        )
        latest_poll = latest.get("poll") or {}
        if latest.get("status") in CONTINUATION_ACTIVE or _poll_in_flight(latest_poll):
            reason = "already_queued"
        elif latest.get("status") == "finished":
            # A worker can finish while a stale recovery is attempting CAS. Its
            # completed result wins; this request must not start a fresh cycle.
            reason = "already_finished"
        else:
            # The reservation was not acquired. Expose a retryable failure rather
            # than pretending a task is queued when the latest owner is terminal.
            reason = "enqueue_failed"
        return {
            "already": {
                "queued": False,
                "reason": reason,
                "run_at": latest.get("run_at"),
                "status": latest.get("status") or "queued",
            }
        }
    try:
        target.add_member(
            continuation_index_key(tenant_id),
            pair_id(int(customer_id), site_key),
            ttl_seconds=RUN_STATE_TTL_SECONDS,
        )
    except Exception:
        _owned_transition(
            tenant_id,
            customer_id,
            site_key,
            attempt_id=attempt_id,
            statuses=frozenset({"queued"}),
            mutate=lambda current: {
                **current,
                "status": "enqueue_failed",
                "reason": "membership_failed",
            },
            store=store,
        )
        raise
    return {"attempt_id": attempt_id}


def resume_pending_pair_activation(
    tenant_id: str, customer_id: int, site_key: str, *,
    store: SitePauseStore | None = None, enqueue: Enqueue | None = None,
    now: datetime | None = None, coalesce_seconds: int | None = None,
) -> dict[str, Any]:
    """Reserve the successor only when a pending committed operation has settled."""
    try:
        target = _store(store)
    except Exception:
        logger.warning("listing capture: could not resume pending activation", exc_info=True)
        return {"queued": False, "reason": "enqueue_failed"}
    current = read_pair_continuation(tenant_id, customer_id, site_key, store=target, now=now) or {}
    if not current.get("pending_operations") or current.get("status") != "finished" or _poll_in_flight(current.get("poll")):
        return {"queued": False, "reason": "pending_not_ready"}
    return request_autoconfigure_after_confirm(
        tenant_id, customer_id=customer_id, site_key=site_key, resume_pending=True,
        store=target, enqueue=enqueue, now=now, coalesce_seconds=coalesce_seconds,
    )


def pair_owns_attempt(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str | None,
    statuses: frozenset[str] | None = None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    if not attempt_id:
        return False
    current = read_pair_continuation(
        tenant_id, int(customer_id), site_key, store=store, now=now
    )
    if not current or str(current.get("attempt_id") or "") != str(attempt_id):
        return False
    if statuses is not None and str(current.get("status") or "") not in statuses:
        return False
    return True


POLL_OUTCOME_BUCKETS = {
    "observed": "observed_ids",
    "unchanged": "unchanged_ids",
    "refused": "refused_ids",
    "error": "failed_ids",
    "blocked": "blocked_ids",
    "skipped": "skipped_ids",
    "lost": "lost_ids",
    "unvisited": "unvisited_ids",
    "ineligible": "ineligible_ids",
}
POLL_SUCCESS = frozenset({"observed", "unchanged"})
POLL_OWNED = frozenset({"queued", "running", "finished", "interrupted"})


def _poll_state(record: dict[str, Any]) -> dict[str, Any]:
    """Load the intended scope, explicit outcomes and chunk states.

    Older stored records used overlapping ID lists. Recover all known IDs, and
    prefer actual chunk outcomes over those lists. New records have one outcome
    map; the public ID lists are projections only.
    """
    poll = dict(record)
    batches = [
        {**row, "listing_ids": [int(item) for item in row.get("listing_ids") or []]}
        for row in poll.get("batches") or []
        if isinstance(row, dict)
    ]
    intended = list(poll.get("listing_ids") or [])
    for key in ("queued_ids", "remaining_ids", *POLL_OUTCOME_BUCKETS.values()):
        intended.extend(poll.get(key) or [])
    for batch in batches:
        intended.extend(batch["listing_ids"])
    outcomes = {}
    if isinstance(poll.get("outcomes"), dict):
        outcomes = dict(poll["outcomes"])
    else:
        for outcome, bucket in POLL_OUTCOME_BUCKETS.items():
            for item in poll.get(bucket) or []:
                outcomes.setdefault(str(item), outcome)
        for batch in batches:
            if isinstance(batch.get("outcomes"), dict):
                outcomes.update(batch["outcomes"])
        # An old accepted record may have no chunk list. Keep it pending until
        # the stale boundary, without allowing a delivery to claim an invented ID.
        if not batches and poll.get("status") in {"queued", "running", "partial"}:
            pending = [
                int(item) for item in poll.get("queued_ids") or [] if str(item) not in outcomes
            ]
            if pending:
                status = "running" if poll.get("status") == "running" else "queued"
                batches.append({"chunk_id": None, "listing_ids": pending, "status": status})
        reason = poll.get("reason")
        if reason in {"enqueue_failed", "registration_failed", "publication_unknown"}:
            poll["publication_reason"] = reason
        elif reason in {"live_fetch_not_enabled", "listing_read_failed", "reader_not_configured"}:
            poll["eligibility_reason"] = reason
    intended.extend(outcomes)
    poll["listing_ids"] = list(dict.fromkeys(int(item) for item in intended))
    poll["scope_established"] = bool(
        poll.get("scope_established") or poll["listing_ids"] or poll.get("status") == "empty"
    )
    poll["outcomes"] = outcomes
    poll["batches"] = batches
    return poll


def _finalize_poll_status(poll: dict[str, Any]) -> dict[str, Any]:
    """Derive compatibility fields, status, and reason from current facts."""
    intended = poll["listing_ids"]
    outcomes = poll["outcomes"]
    planned = []
    queued = []
    running = False
    for batch in poll["batches"]:
        ids = [item for item in batch["listing_ids"] if str(item) not in outcomes]
        if batch["status"] == "planned":
            planned.extend(ids)
        elif batch["status"] in {"queued", "running"}:
            queued.extend(ids)
            running = running or batch["status"] == "running"
    for outcome, bucket in POLL_OUTCOME_BUCKETS.items():
        poll[bucket] = [item for item in intended if outcomes.get(str(item)) == outcome]
    success = set(poll["observed_ids"]) | set(poll["unchanged_ids"])
    outstanding = [item for item in intended if item not in success]
    poll["planned_ids"] = planned
    poll["queued_ids"] = queued
    poll["queued"] = bool(queued)
    poll["remaining_ids"] = [item for item in outstanding if item not in queued]
    eligibility_blocker = poll.get("eligibility_reason")
    publication_blocker = poll.get("publication_reason")
    if running:
        status, reason = "running", "running"
    elif queued:
        status, reason = "queued", "queued"
    elif planned:
        status, reason = "planned", "planned"
    elif intended and not outstanding:
        status, reason = "complete", None
    else:
        if eligibility_blocker:
            status = "failed" if eligibility_blocker == "listing_read_failed" else "blocked"
            reason = eligibility_blocker
        elif publication_blocker == "registration_failed":
            status, reason = "failed", publication_blocker
        elif poll["refused_ids"]:
            status, reason = "read_failed", "refused"
        elif poll["blocked_ids"]:
            status, reason = "blocked", "blocked"
            if any(batch.get("reason") == "live_fetch_not_enabled" for batch in poll["batches"]):
                reason = "live_fetch_not_enabled"
        elif poll["failed_ids"]:
            status, reason = "read_failed", "read_failed"
        elif poll["lost_ids"]:
            status, reason = "lost", "lost"
        elif publication_blocker:
            status, reason = "failed", publication_blocker
        elif poll["ineligible_ids"]:
            status, reason = "blocked", "listings_ineligible"
        elif outstanding:
            status, reason = "skipped", "skipped"
        elif poll["scope_established"]:
            status, reason = "empty", "no_eligible_listings"
        else:
            status, reason = "failed", "listing_read_failed"
        if success and outstanding:
            status = "partial"
    poll["status"] = status
    poll["reason"] = reason
    return poll


def _poll_needs_recovery(poll: dict[str, Any] | None) -> bool:
    if not isinstance(poll, dict):
        return False
    return poll.get("status") not in {"complete", "empty"} or bool(poll.get("remaining_ids"))


def _poll_in_flight(poll: dict[str, Any] | None) -> bool:
    return isinstance(poll, dict) and poll.get("status") in {"queued", "running"}


def _recover_poll_for_retry(
    poll: dict[str, Any] | None, *, attempt_id: str, preserve_complete: bool = False
) -> dict[str, Any] | None:
    if not _poll_needs_recovery(poll) and not (preserve_complete and isinstance(poll, dict)):
        return None
    recovered = _poll_state(poll or {})
    recovered["attempt_id"] = attempt_id
    recovered["recovery"] = True
    recovered["historical_outcomes"] = {
        **(recovered.get("historical_outcomes") or {}),
        **{
            item: outcome for item, outcome in recovered["outcomes"].items()
            if outcome not in POLL_SUCCESS
        },
    }
    recovered["historical_failed_ids"] = list(dict.fromkeys([
        *(recovered.get("historical_failed_ids") or []),
        *recovered.get("failed_ids", []),
    ]))
    recovered["batches"] = []
    recovered.pop("publication_reason", None)
    recovered.pop("eligibility_reason", None)
    recovered.pop("site_restriction", None)
    return _finalize_poll_status(recovered)


def unresolved_poll_listing_ids(poll: dict[str, Any] | None, eligible: list[int]) -> list[int]:
    """A recovery cannot widen its original intended scope or repeat success."""
    if not isinstance(poll, dict):
        return list(dict.fromkeys(eligible))
    state = _poll_state(poll)
    intended = set(state["listing_ids"]) if state["scope_established"] else set(eligible)
    active = set(_finalize_poll_status(state)["queued_ids"])
    return [
        item for item in dict.fromkeys(eligible)
        if item in intended and item not in active
        and state["outcomes"].get(str(item)) not in POLL_SUCCESS
    ]


def _poll_for_attempt(current: dict[str, Any], attempt_id: str) -> dict[str, Any]:
    poll = current.get("poll")
    if not isinstance(poll, dict):
        poll = {"attempt_id": attempt_id}
    return _poll_state(poll)


def _establish_poll_scope(poll: dict[str, Any], eligible_ids: list[int]) -> None:
    expand = poll.pop("pending_scope_expansion", False)
    if not poll["scope_established"] or expand:
        poll["listing_ids"] = list(dict.fromkeys([*poll["listing_ids"], *eligible_ids]))
        poll["scope_established"] = True


def record_pair_poll_blocker(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str,
    reason: str,
    eligible_ids: list[int] | None = None,
    store: SitePauseStore | None = None,
) -> bool:
    """Record a failed eligibility check or failed registration without losing scope."""
    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        poll = _poll_for_attempt(current, attempt_id)
        if eligible_ids is not None:
            _establish_poll_scope(poll, eligible_ids)
        if reason == "registration_failed":
            _retire_planned(poll, reason)
        else:
            poll["eligibility_reason"] = reason
        return {**current, "poll": _finalize_poll_status(poll)}

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=frozenset({"running"}), store=store, mutate=mutate,
    )


def register_pair_poll_chunks(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str,
    eligible_ids: list[int],
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    """Establish the scope and register planned, not yet accepted, chunks."""
    stamp = (now or _now()).isoformat()

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        poll = _poll_for_attempt(current, attempt_id)
        if poll["batches"] or poll.get("attempt_id") not in {None, attempt_id}:
            return None
        _establish_poll_scope(poll, eligible_ids)
        eligible = set(eligible_ids)
        wanted = unresolved_poll_listing_ids(poll, eligible_ids)
        for item in poll["listing_ids"]:
            if poll["outcomes"].get(str(item)) in POLL_SUCCESS:
                continue
            if item not in eligible:
                poll["outcomes"][str(item)] = "ineligible"
            else:
                poll["outcomes"].pop(str(item), None)
        poll.pop("eligibility_reason", None)
        poll.pop("publication_reason", None)
        poll["queued_at"] = stamp
        poll["batches"] = [
            {
                "chunk_id": f"{attempt_id}:{start}",
                "listing_ids": wanted[start : start + FETCH_NOW_BATCH],
                "status": "planned",
            }
            for start in range(0, len(wanted), FETCH_NOW_BATCH)
        ]
        return {**current, "poll": _finalize_poll_status(poll)}

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=frozenset({"running"}), store=store, mutate=mutate,
    )


def _retire_planned(poll: dict[str, Any], reason: str) -> None:
    retired = False
    for batch in poll["batches"]:
        if batch["status"] == "planned":
            batch["status"] = "retired"
            batch["publication_reason"] = reason
            retired = True
    if retired or reason == "registration_failed":
        poll["publication_reason"] = reason


def retire_pair_poll_plans(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str,
    reason: str,
    store: SitePauseStore | None = None,
) -> bool:
    """Retire unaccepted plans, preserving any claim or result racing publication."""
    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        poll = _poll_for_attempt(current, attempt_id)
        _retire_planned(poll, reason)
        return {**current, "poll": _finalize_poll_status(poll)}

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=frozenset({"running"}), store=store, mutate=mutate,
    )


def accept_pair_poll_chunk(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str,
    chunk_id: str,
    store: SitePauseStore | None = None,
) -> bool:
    """A broker return cannot overwrite an immediate worker claim or outcome."""
    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        poll = _poll_for_attempt(current, attempt_id)
        for batch in poll["batches"]:
            if batch["chunk_id"] != chunk_id:
                continue
            if batch["status"] == "retired":
                return None
            if batch["status"] == "planned":
                batch["status"] = "queued"
                batch["accepted_at"] = _now().isoformat()
            return {**current, "poll": _finalize_poll_status(poll)}
        return None

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=frozenset({"running"}), store=store, mutate=mutate,
    )


def claim_pair_poll_chunk(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str | None,
    chunk_id: str | None,
    listing_ids: list[int],
    store: SitePauseStore | None = None,
) -> bool:
    if not attempt_id or not chunk_id:
        return False

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        poll = _poll_for_attempt(current, attempt_id)
        if poll.get("attempt_id") not in {None, attempt_id}:
            return None
        visible = _with_stale_status(dict(current), now=_now()).get("poll") or {}
        if not any(
            row.get("chunk_id") == chunk_id and row.get("status") in {"planned", "queued"}
            for row in visible.get("batches") or []
        ):
            return None
        for batch in poll["batches"]:
            if batch["chunk_id"] != chunk_id:
                continue
            if batch["status"] not in {"planned", "queued"}:
                return None
            if (
                len(listing_ids) != len(batch["listing_ids"])
                or set(listing_ids) != set(batch["listing_ids"])
            ):
                return None
            batch["status"] = "running"
            batch["claimed_at"] = _now().isoformat()
            return {**current, "poll": _finalize_poll_status(poll)}
        return None

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=POLL_OWNED, store=store, mutate=mutate,
    )


def _chunk_outcomes(listing_ids: list[int], result: dict[str, Any] | None) -> dict[str, str]:
    result = result or {}
    if result.get("blocked"):
        return {str(item): "blocked" for item in listing_ids}
    if result.get("lost"):
        return {str(item): "lost" for item in listing_ids}
    explicit = result.get("outcomes") or {}
    return {
        str(item): outcome if outcome in POLL_OUTCOME_BUCKETS else "unvisited"
        for item in listing_ids
        for outcome in [explicit.get(str(item), explicit.get(item))]
    }


def record_pair_poll_chunk(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    attempt_id: str | None,
    chunk_id: str | None,
    listing_ids: list[int],
    result: dict[str, Any] | None,
    store: SitePauseStore | None = None,
    now: datetime | None = None,
) -> bool:
    """Record only the claimed chunk's outcomes after the observation commit."""
    if not attempt_id or not chunk_id:
        return False
    outcomes = _chunk_outcomes(listing_ids, result)

    def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
        poll = _poll_for_attempt(current, attempt_id)
        if poll.get("attempt_id") not in {None, attempt_id}:
            return None
        for batch in poll["batches"]:
            if batch["chunk_id"] != chunk_id:
                continue
            if (
                batch["status"] != "running"
                or len(listing_ids) != len(batch["listing_ids"])
                or set(listing_ids) != set(batch["listing_ids"])
            ):
                return None
            batch["status"] = "finished"
            batch["finished_at"] = (now or _now()).isoformat()
            batch["outcomes"] = outcomes
            batch["reason"] = (result or {}).get("reason")
            poll["outcomes"].update(outcomes)
            if (result or {}).get("skipped_paused") or (result or {}).get("paused_sites"):
                poll["site_restriction"] = "site_paused"
            markers = (result or {}).get("observed_markers") or {}
            for item, outcome in outcomes.items():
                if outcome in POLL_SUCCESS and isinstance(markers.get(item), str):
                    poll.setdefault("observed_markers", {})[item] = markers[item]
            return {**current, "poll": _finalize_poll_status(poll)}
        return None

    return _owned_transition(
        tenant_id, customer_id, site_key, attempt_id=attempt_id,
        statuses=POLL_OWNED, store=store, mutate=mutate,
    )

