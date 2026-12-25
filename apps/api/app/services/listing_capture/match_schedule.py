"""When the automatic matching run starts, and how it carries on until it is done.

Four things start it (``install_triggers`` watches the first three, the daily setup task asks for
the fourth):

* a customer's site is confirmed,
* a listing is stored without a product,
* an article code of a customer becomes confirmed,
* the daily scheduled run, which stays behind the tenant's own "Scheduled discovery" switch.

A run belongs to one customer and one site. Its record lives in the shared run-state store. Each
step works for well under a minute and then queues the next one at the end of the default queue, so
price checks and imports take their turn in between. The step number in the record makes a repeated
delivery harmless. A trigger during a run does not start a second one: it is remembered, and the
run goes round once more. A run that waits for a paused site, or lost its worker, is picked up by
``resume_matching``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session

from app.models.customer_article_alias import CustomerArticleAlias
from app.models.customer_web_site import WEB_SITE_CONFIRMED, CustomerWebSite
from app.models.dimensions import DimCustomer
from app.models.listing_capture import CustomerListing
from app.models.listing_site import ListingSite
from app.services.imports.cst_d1 import CONFIRMED_ALIAS_STATUSES
from app.services.listing_capture.site_pause import RUN_STATE_TTL_SECONDS, SitePauseStore

logger = logging.getLogger(__name__)

START_TASK = "listing_capture.start_matching"
STEP_TASK = "listing_capture.match_listings"
RESUME_TASK = "listing_capture.resume_matching"

TRIGGER_SITE = "site_confirmed"
TRIGGER_LISTING = "listing_added"
TRIGGER_CODES = "codes_confirmed"
TRIGGER_DAILY = "daily_run"

QUEUED = "queued"
RUNNING = "running"
WAITING = "waiting"
FINISHED = "done"
FAILED = "failed"
ACTIVE = frozenset({QUEUED, RUNNING, WAITING})
ANY = frozenset({QUEUED, RUNNING, WAITING, FINISHED, FAILED})

STALE_SECONDS = 20 * 60
RESUME_EVERY_MINUTES = 10

Enqueue = Callable[..., Any]


def _now() -> datetime:
    return datetime.now(UTC)


def _send(name: str, kwargs: dict[str, Any]) -> Any:
    from app.worker.celery_app import celery_app

    return celery_app.send_task(name, kwargs=kwargs, ignore_result=True)


def _store(store: SitePauseStore | None) -> SitePauseStore:
    from app.services.listing_capture.autoconfig_schedule import default_continuation_store

    return store if store is not None else default_continuation_store()


def record_key(tenant_id: str, customer_id: int, site_key: str) -> str:
    return f"match:run:{tenant_id}:{int(customer_id)}:{site_key}"


def facts_key(tenant_id: str, customer_id: int, site_key: str) -> str:
    return f"match:pages:{tenant_id}:{int(customer_id)}:{site_key}"


INDEX_KEY = "match:runs"


def _member(tenant_id: str, customer_id: int, site_key: str) -> str:
    return f"{int(customer_id)}|{site_key}|{tenant_id}"


def _change(
    store: SitePauseStore,
    key: str,
    mutate: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Apply ``mutate`` to the newest record. None when it declines or the record is gone."""
    for _ in range(8):
        current = store.get(key)
        if not current:
            return None
        revision = int(current.get("revision") or 0)
        changed = mutate(dict(current))
        if changed is None:
            return None
        changed["revision"] = revision + 1
        if store.compare_and_set(
            key,
            attempt_id=str(current.get("attempt_id") or ""),
            statuses=ANY,
            record=changed,
            ttl_seconds=RUN_STATE_TTL_SECONDS,
            expected_revision=revision,
        ):
            return changed
    logger.warning("listing matching: the run record %s kept changing", key)
    return None


# ---------------------------------------------------------------------- starting a run


def request_matching(
    tenant_id: str,
    customer_id: int,
    site_key: str,
    *,
    trigger: str,
    store: SitePauseStore | None = None,
    enqueue: Enqueue = _send,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Start one run for this customer and site, or let the active one go round once more."""
    from app.services.listing_capture.match_run import new_state

    target = _store(store)
    moment = now or _now()
    key = record_key(tenant_id, customer_id, site_key)
    fresh = {
        "tenant_id": str(tenant_id),
        "customer_id": int(customer_id),
        "site_key": site_key,
        "status": QUEUED,
        "attempt_id": uuid.uuid4().hex,
        "step": 0,
        "again": False,
        "triggers": [trigger],
        "queued_at": moment.isoformat(),
        "touched_at": moment.isoformat(),
        "state": new_state(),
        "revision": 0,
    }
    for _ in range(8):
        current = target.get(key)
        if not current:
            if not target.set_if_absent(key, fresh, ttl_seconds=RUN_STATE_TTL_SECONDS):
                continue
            break
        revision = int(current.get("revision") or 0)
        if current.get("status") in ACTIVE:
            # Not started yet: that run already sees this change. Otherwise it goes round again.
            started = current["status"] != QUEUED or int(current.get("step") or 0) > 0
            record = {
                **current,
                "again": bool(current.get("again")) or started,
                "triggers": list(dict.fromkeys([*(current.get("triggers") or []), trigger])),
                "revision": revision + 1,
            }
        else:
            record = {**fresh, "revision": revision + 1, "previous": _summary(current)}
        if target.compare_and_set(
            key,
            attempt_id=str(current.get("attempt_id") or ""),
            statuses=ANY,
            record=record,
            ttl_seconds=RUN_STATE_TTL_SECONDS,
            expected_revision=revision,
        ):
            if current.get("status") in ACTIVE:
                return {"queued": False, "reason": "already_active", "status": current["status"]}
            break
    else:
        return {"queued": False, "reason": "busy"}
    target.add_member(
        INDEX_KEY, _member(tenant_id, customer_id, site_key), ttl_seconds=RUN_STATE_TTL_SECONDS
    )
    _send_step(fresh, enqueue)
    return {"queued": True, "status": QUEUED, "attempt_id": fresh["attempt_id"]}


def _send_step(record: dict[str, Any], enqueue: Enqueue) -> None:
    """A failed send leaves the record queued; ``resume_matching`` sends it again."""
    try:
        enqueue(
            STEP_TASK,
            {
                "tenant_id": record["tenant_id"],
                "customer_id": record["customer_id"],
                "site_key": record["site_key"],
                "attempt_id": record["attempt_id"],
                "step": record["step"],
            },
        )
    except Exception:  # noqa: BLE001
        logger.exception("listing matching: could not queue the next step")


def pairs_for_customer(session: Session, tenant_id: str, customer_id: int) -> list[str]:
    """Sites worth matching: confirmed for the customer, or holding a listing with no product."""
    confirmed = session.scalars(
        select(ListingSite.site_key)
        .join(CustomerWebSite, CustomerWebSite.site_id == ListingSite.id)
        .where(
            ListingSite.tenant_id == tenant_id,
            ListingSite.is_active.is_(True),
            CustomerWebSite.tenant_id == tenant_id,
            CustomerWebSite.customer_id == int(customer_id),
            CustomerWebSite.status == WEB_SITE_CONFIRMED,
        )
    ).all()
    unlinked = session.scalars(
        select(ListingSite.site_key)
        .join(
            CustomerListing,
            func.lower(func.trim(CustomerListing.marketplace)) == ListingSite.site_key,
        )
        .where(
            ListingSite.tenant_id == tenant_id,
            ListingSite.is_active.is_(True),
            CustomerListing.customer_id == int(customer_id),
            CustomerListing.product_id.is_(None),
            CustomerListing.status != "delisted",
        )
        .distinct()
    ).all()
    return sorted({str(key) for key in (*confirmed, *unlinked)})


def start_matching(
    session: Session,
    *,
    customer_ids: Iterable[int] = (),
    tenant_ids: Iterable[str] = (),
    trigger: str,
    store: SitePauseStore | None = None,
    enqueue: Enqueue = _send,
) -> list[dict[str, Any]]:
    """Resolve customers to their sites and request one run for each. Reads only."""
    from app.services.listing_capture.discovery import _reporting_customers

    target = _store(store)
    wanted: dict[int, str] = {}
    ids = {int(item) for item in customer_ids}
    if ids:
        for cid, tenant in session.execute(
            select(DimCustomer.id, DimCustomer.tenant_id).where(
                DimCustomer.id.in_(ids), DimCustomer.merged_into_customer_id.is_(None)
            )
        ).all():
            wanted[int(cid)] = str(tenant)
    for tenant in tenant_ids:
        for _config, customer in _reporting_customers(session, str(tenant)):
            wanted[int(customer.id)] = str(tenant)
    out = []
    for customer_id, tenant in sorted(wanted.items()):
        for site_key in pairs_for_customer(session, tenant, customer_id):
            result = request_matching(
                tenant, customer_id, site_key, trigger=trigger, store=target, enqueue=enqueue
            )
            out.append({"customer_id": customer_id, "site_key": site_key, **result})
    return out


# ---------------------------------------------------------------------- one step


def run_step(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int,
    site_key: str,
    attempt_id: str,
    step: int,
    live: bool,
    store: SitePauseStore | None = None,
    enqueue: Enqueue = _send,
    now: Callable[[], datetime] = _now,
    getter_factory: Callable[..., Any] | None = None,
    search: bool = True,
    request_setup: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Do one step of a run and queue the next. A repeated or outdated delivery does nothing."""
    target = _store(store)
    key = record_key(tenant_id, customer_id, site_key)

    def claim(record: dict[str, Any]) -> dict[str, Any] | None:
        if (
            record.get("attempt_id") != attempt_id
            or int(record.get("step") or 0) != int(step)
            or record.get("status") != QUEUED
        ):
            return None
        return {
            **record,
            "status": RUNNING,
            "started_at": record.get("started_at") or now().isoformat(),
            "touched_at": now().isoformat(),
        }

    record = _change(target, key, claim)
    if record is None:
        return {"skipped": True, "reason": "stale_or_duplicate_step"}
    state = record["state"]
    facts = dict((target.get(facts_key(tenant_id, customer_id, site_key)) or {}).get("pages") or {})
    outcome, error, last_at = "failed", None, record.get("last_request_at")
    try:
        if not live:
            state["reason"] = "live_fetch_not_enabled"
            outcome = "done"
        else:
            outcome, last_at = _work(
                session, record, state, facts,
                getter_factory=getter_factory, search=search, now=now,
            )
    except Exception as exc:  # noqa: BLE001 - recorded on the run; earlier items are committed
        session.rollback()
        logger.exception("listing matching: step failed for customer %s", customer_id)
        error = type(exc).__name__
    from app.services.listing_capture.match_run import trim_facts

    target.set(
        facts_key(tenant_id, customer_id, site_key),
        {"pages": trim_facts(facts, now=now())},
        ttl_seconds=RUN_STATE_TTL_SECONDS,
    )
    # Price reading is set up once per run, when it ends or has to wait, not after every step.
    if outcome != "more" and state.get("activations"):
        _set_up_reading(record, state["activations"], request_setup)
        state["activations"] = []

    def close(current: dict[str, Any]) -> dict[str, Any] | None:
        if current.get("attempt_id") != attempt_id or int(current.get("step") or 0) != int(step):
            return None
        changed = {
            **current,
            "state": state,
            "touched_at": now().isoformat(),
            "last_request_at": last_at,
        }
        if outcome == "more":
            return {**changed, "status": QUEUED, "step": int(step) + 1}
        if outcome == "waiting":
            return {**changed, "status": WAITING, "step": int(step) + 1}
        if error is None and current.get("again"):
            from app.services.listing_capture.match_run import new_state

            return {
                **changed,
                "status": QUEUED,
                "step": int(step) + 1,
                "again": False,
                "previous": _summary(changed),
                "state": new_state(),
            }
        return {
            **changed,
            "status": FINISHED if error is None else FAILED,
            "error": error,
            "again": False,
            "finished_at": now().isoformat(),
        }

    closed = _change(target, key, close)
    if closed is None:
        return {"skipped": True, "reason": "superseded"}
    if closed["status"] == QUEUED:
        _send_step(closed, enqueue)
    return {"skipped": False, **_summary(closed)}


def _work(
    session: Session,
    record: dict[str, Any],
    state: dict[str, Any],
    facts: dict[str, Any],
    *,
    getter_factory: Callable[..., Any] | None,
    search: bool,
    now: Callable[[], datetime],
) -> tuple[str, float | None]:
    from app.services.listing_capture import match_run
    from app.services.listing_capture.site_fetch import site_spacing_seconds
    from app.services.listing_capture.web_discovery.linking import CatalogueIndex

    tenant_id, site_key = record["tenant_id"], record["site_key"]
    customer = session.get(DimCustomer, int(record["customer_id"]))
    site = session.scalar(
        select(ListingSite).where(
            ListingSite.tenant_id == tenant_id, ListingSite.site_key == site_key
        )
    )
    if (
        customer is None
        or customer.merged_into_customer_id is not None
        or site is None
        or not site.is_active
    ):
        state["reason"] = "site_or_customer_not_available"
        return "done", None
    getter = (getter_factory or match_run.make_getter)(
        budget_seconds=match_run.step_seconds(state, site_spacing_seconds(site.rate_limit_seconds)),
        site_key=site_key,
        last_request_at=record.get("last_request_at"),
    )
    matcher = match_run.Matcher(
        session=session,
        state=state,
        facts=facts,
        tenant_id=tenant_id,
        customer=customer,
        site=site,
        index=CatalogueIndex.load_for_apply(session, tenant_id),
        getter=getter,
        sink=match_run.DbSink(session),
        run_id=record["attempt_id"],
        now=now,
        search=match_run.search_step(tenant_id, int(customer.id), site_key, getter.policy)
        if search
        else None,
    )
    outcome = matcher.step()
    session.commit()
    last = match_run.last_request_time(getter, site_key)
    return outcome, last if last is not None else record.get("last_request_at")


def _set_up_reading(
    record: dict[str, Any],
    activations: list[dict[str, Any]],
    request_setup: Callable[..., Any] | None,
) -> None:
    from app.services.listing_capture.autoconfig_schedule import request_autoconfigure_after_confirm

    ids = sorted({int(item["listing_id"]) for item in activations})
    cycle = sha256(f"match:{record['attempt_id']}:{ids}".encode()).hexdigest()
    (request_setup or request_autoconfigure_after_confirm)(
        record["tenant_id"],
        customer_id=record["customer_id"],
        site_key=record["site_key"],
        discovery_cycle_id=cycle,
        activation_listing_ids=ids,
        activation_markers={str(item["listing_id"]): item["marker"] for item in activations},
    )


# ---------------------------------------------------------------------- carrying on


def _records(store: SitePauseStore) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for member in store.members(INDEX_KEY):
        customer_id, site_key, tenant_id = member.split("|", 2)
        key = record_key(tenant_id, int(customer_id), site_key)
        record = store.get(key)
        if record:
            out.append((key, record))
    return out


def resume_matching(
    *,
    store: SitePauseStore | None = None,
    enqueue: Enqueue = _send,
    now: datetime | None = None,
) -> int:
    """Send waiting runs whose pause is over, and runs whose message or worker was lost."""
    target = _store(store)
    moment = now or _now()
    sent = 0
    for key, record in _records(target):
        status = record.get("status")
        touched = datetime.fromisoformat(record["touched_at"])
        stale = moment - touched > timedelta(seconds=STALE_SECONDS)
        resume_at = (record.get("state") or {}).get("resume_at")
        due = status == WAITING and (
            not resume_at or datetime.fromisoformat(resume_at) <= moment
        )
        if not due and not (stale and status in {QUEUED, RUNNING}):
            continue
        revision = record.get("revision")

        def requeue(
            current: dict[str, Any], seen: Any = revision, was: Any = status
        ) -> dict[str, Any] | None:
            if current.get("revision") != seen:
                return None
            # A lost step gets a new number, so its late copy cannot run as well.
            bump = 1 if was == RUNNING else 0
            return {
                **current,
                "status": QUEUED,
                "step": int(current.get("step") or 0) + bump,
                "touched_at": moment.isoformat(),
            }

        changed = _change(target, key, requeue)
        if changed is not None:
            _send_step(changed, enqueue)
            sent += 1
    return sent


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    state = record.get("state") or {}
    pages = state.get("pages")
    return {
        "customer_id": record.get("customer_id"),
        "site_key": record.get("site_key"),
        "status": record.get("status"),
        "stage": state.get("stage"),
        "triggers": record.get("triggers") or [],
        "queued_at": record.get("queued_at"),
        "touched_at": record.get("touched_at"),
        "finished_at": record.get("finished_at"),
        "resume_at": state.get("resume_at") if record.get("status") == WAITING else None,
        "pages_total": None if pages is None else len(pages),
        "pages_done": int(state.get("page_at") or 0),
        "counts": state.get("counts") or {},
        "reason": state.get("reason") or record.get("error"),
    }


def list_runs(tenant_id: str, *, store: SitePauseStore | None = None) -> list[dict[str, Any]]:
    """The latest run of every customer and site of one tenant, newest first."""
    rows = [_summary(r) for _key, r in _records(_store(store)) if r.get("tenant_id") == tenant_id]
    return sorted(rows, key=lambda row: str(row["touched_at"] or ""), reverse=True)


# ---------------------------------------------------------------------- triggers


_PENDING = "listing_matching_pending"
_installed = False


def _became(obj: Any, attribute: str, wanted: frozenset[str] | set[str]) -> bool:
    """True when this flush gives ``attribute`` a wanted value it did not have before."""
    if getattr(obj, attribute) not in wanted:
        return False
    state = inspect(obj)
    if state.key is None or state.pending:
        return True
    history = state.attrs[attribute].history
    return bool(history.added) and not any(old in wanted for old in history.deleted or ())


def _collect(session: Session, _context: Any, _instances: Any = None) -> None:
    pending: dict[str, set[int]] = {}
    for obj in (*session.new, *session.dirty):
        if isinstance(obj, CustomerArticleAlias):
            if _became(obj, "status", CONFIRMED_ALIAS_STATUSES) and obj.customer_id:
                pending.setdefault(TRIGGER_CODES, set()).add(int(obj.customer_id))
        elif isinstance(obj, CustomerWebSite):
            if _became(obj, "status", {WEB_SITE_CONFIRMED}) and obj.customer_id:
                pending.setdefault(TRIGGER_SITE, set()).add(int(obj.customer_id))
        elif isinstance(obj, CustomerListing) and obj in session.new:
            if obj.product_id is None and obj.customer_id:
                pending.setdefault(TRIGGER_LISTING, set()).add(int(obj.customer_id))
    if pending:
        kept = session.info.setdefault(_PENDING, {})
        for trigger, ids in pending.items():
            kept.setdefault(trigger, set()).update(ids)


def _announce(session: Session) -> None:
    if session.in_nested_transaction():
        return
    pending = session.info.pop(_PENDING, None)
    for trigger, ids in (pending or {}).items():
        try:
            _send(START_TASK, {"customer_ids": sorted(ids), "trigger": trigger,
                               "database": _database(session)})
        except Exception:  # noqa: BLE001 - the change is saved; the daily run still covers it
            logger.exception("listing matching: could not start after %s", trigger)


def _database(session: Session) -> str | None:
    bind = session.get_bind()
    url = getattr(bind, "url", None) or getattr(getattr(bind, "engine", None), "url", None)
    return getattr(url, "database", None)


def _forget(session: Session, transaction: Any) -> None:
    if transaction.parent is None:
        session.info.pop(_PENDING, None)


def install_triggers() -> None:
    """Watch committed changes in this process (API and worker). Safe to call twice."""
    global _installed
    if _installed:
        return
    event.listen(Session, "after_flush", _collect)
    event.listen(Session, "after_commit", _announce)
    event.listen(Session, "after_transaction_end", _forget)
    _installed = True
