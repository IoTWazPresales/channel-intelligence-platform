"""Regressions for the 003-rereview continuation, Apply, poll, fetch and store findings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.services.listing_capture import autoconfig, autoconfig_schedule
from app.services.listing_capture.site_pause import MemorySitePauseStore

TENANT = "unit-tenant"
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _freeze_clock(monkeypatch) -> None:
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)


class _Session:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def execute(self, *_a, **_k):
        return self

    def scalars(self, *_a, **_k):
        return self

    def all(self):
        return []

    def scalar(self, *_a, **_k):
        return None


def test_late_send_failure_does_not_overwrite_a_replacement_attempt() -> None:
    store = MemorySitePauseStore()
    clock = {"now": NOW}

    def enqueue(*, kwargs, countdown=None):
        clock["now"] = NOW + timedelta(minutes=21)
        replacement = autoconfig_schedule.request_autoconfigure_after_confirm(
            TENANT,
            customer_id=18,
            site_key="computermania-co-za",
            enqueue=lambda **_k: type("Sent", (), {"id": "b-1"})(),
            store=store,
            now=clock["now"],
            coalesce_seconds=0,
        )
        assert replacement.get("queued") is True
        raise RuntimeError("late send failure")

    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=clock["now"]
    )
    assert current is not None
    assert current["status"] == "queued"
    assert current["attempt_id"] != out.get("attempt_id")
    assert current.get("reason") != "enqueue_failed"


def test_superseded_running_attempt_does_not_publish_price_checks(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    sent: list[object] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "queued",
            "attempt_id": "attempt-a",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
        },
        store=store,
    )
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )

    def setup(*_a, **_k):
        later = NOW + timedelta(minutes=21)
        autoconfig_schedule.request_autoconfigure_after_confirm(
            TENANT,
            customer_id=20,
            site_key="takealot",
            enqueue=lambda **_k: type("Sent", (), {"id": "b-1"})(),
            store=store,
            now=later,
            coalesce_seconds=0,
        )
        return {"configured": [{"site_key": "takealot"}], "excluded": [], "needs_pattern": []}

    monkeypatch.setattr("app.services.listing_capture.autoconfig.autoconfigure_sites", setup)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [52],
    )
    monkeypatch.setattr(
        tasks.celery_app,
        "send_task",
        lambda *_a, **_k: sent.append(True),
    )
    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-a",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW + timedelta(minutes=21)
    )
    assert sent == []
    assert current is not None
    assert current["attempt_id"] != "attempt-a"
    assert current["status"] == "queued"


def test_replacement_is_refused_before_the_stale_boundary(monkeypatch) -> None:
    store = MemorySitePauseStore()
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "running",
            "attempt_id": "attempt-a",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
            "started_at": NOW.isoformat(),
        },
        store=store,
    )
    early = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=lambda **_k: type("Sent", (), {"id": "early"})(),
        store=store,
        now=NOW + timedelta(minutes=19),
        coalesce_seconds=0,
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW + timedelta(minutes=19)
    )
    assert early.get("queued") is False
    assert early.get("reason") == "already_queued"
    assert current is not None
    assert current["attempt_id"] == "attempt-a"


def test_new_preview_dispatches_even_when_the_pair_already_finished(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[tuple[int, str]] = []
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {"status": "finished", "attempt_id": "old", "finished_at": NOW.isoformat()},
        store=store,
    )
    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: object())
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: {
            "sites_confirmed": 1,
            "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
            "skipped": [],
        },
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: None)
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda tenant_id, customer_id=None, site_key=None, **_kwargs: dispatched.append(
            (int(customer_id), str(site_key))
        )
        or {"queued": True, "run_at": NOW.isoformat(), "status": "queued"},
    )
    body = endpoint.post_apply("preview-new", user={"role": "steward"})
    assert dispatched == [(18, "computermania-co-za")]
    assert body["setup_dispatches"][0]["queued"] is True


def test_store_unavailable_recovery_returns_a_complete_receipt(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery import preview as web_preview
    from app.services.listing_capture.web_discovery.apply import empty_counts

    store = MemorySitePauseStore()
    receipt = {
        **empty_counts(),
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "skipped": [{"item_id": "c2", "reason": "changed_since_preview"}],
        "preview_id": "preview-1",
    }
    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)

    class _Store:
        def load(self, tenant_id, preview_id):
            raise web_preview.StoreUnavailable("down")

        def save(self, *_a, **_k):
            raise web_preview.StoreUnavailable("down")

    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: dict(receipt))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: {"queued": True, "run_at": NOW.isoformat(), "status": "queued"},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    for key in empty_counts():
        assert key in body
    assert body["skipped"] == receipt["skipped"]
    assert body["setup_dispatches"][0]["reason"] == "dispatch_unknown"
    assert body["dispatch_unknown"] is True


def test_readable_unapplied_plan_recovers_committed_apply_before_reapply(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery.apply import empty_counts

    applied_calls: list[str] = []
    receipt = {
        **empty_counts(),
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "preview_id": "preview-1",
    }

    class _Store:
        def load(self, tenant_id, preview_id):
            return {"tenant_id": tenant_id, "preview_id": preview_id, "applied": None}

        def save(self, *_a, **_k):
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: dict(receipt))
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: applied_calls.append("apply") or dict(receipt),
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: {"queued": True, "status": "queued"},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert applied_calls == []
    assert body["sites_confirmed"] == 1
    assert body["setup_dispatches"][0]["reason"] == "dispatch_unknown"


def test_successful_price_check_reaches_a_final_poll_state(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "queued",
                "attempt_id": "attempt-1",
                "queued_ids": [52],
                "remaining_ids": [],
                "batches": [{"chunk_id": "c1", "listing_ids": [52], "status": "queued"}],
            },
        },
        store=store,
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: {
            "polled": 1,
            "failed": 0,
            "considered_ids": [52],
            "skipped_not_configured": 0,
            "outcomes": {"52": "observed"},
        },
    )
    result = tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
        chunk_id="c1",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    assert result["skipped"] is False
    assert current is not None
    poll = current.get("poll") or {}
    assert poll.get("status") in {"complete", "observed"}
    assert 52 in (poll.get("observed_ids") or [])


def test_disabled_fetch_is_recorded_as_blocked(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "a1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "queued",
                "attempt_id": "a1",
                "queued_ids": [52],
                "batches": [{"chunk_id": "c1", "listing_ids": [52], "status": "queued"}],
            },
        },
        store=store,
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: False)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    result = tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="a1",
        chunk_id="c1",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    assert result["skipped"] is True
    assert result["reason"] == "live_fetch_not_enabled"
    assert current is not None
    poll = current.get("poll") or {}
    assert poll.get("status") == "blocked"
    assert 52 in (poll.get("blocked_ids") or [])


def test_failed_price_check_reaches_a_final_poll_state(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "queued",
                "attempt_id": "attempt-1",
                "queued_ids": [52],
                "batches": [{"chunk_id": "c1", "listing_ids": [52], "status": "queued"}],
            },
        },
        store=store,
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: {
            "polled": 0,
            "failed": 1,
            "considered_ids": [52],
            "skipped_not_configured": 0,
            "outcomes": {"52": "error"},
        },
    )
    tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
        chunk_id="c1",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    poll = (current or {}).get("poll") or {}
    assert poll.get("status") == "read_failed"
    assert 52 in (poll.get("failed_ids") or [])


def test_lost_price_check_reaches_a_final_poll_state(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "queued",
                "attempt_id": "attempt-1",
                "queued_ids": [52],
                "batches": [{"chunk_id": "c1", "listing_ids": [52], "status": "queued"}],
            },
        },
        store=store,
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )

    def boom(*_a, **_k):
        raise RuntimeError("fetch lost")

    monkeypatch.setattr("app.services.listing_capture.registry.poll_active_listings", boom)
    try:
        tasks.listing_capture_fetch_now_task.run(
            [52],
            tenant_id=TENANT,
            customer_id=20,
            site_key="takealot",
            attempt_id="attempt-1",
            chunk_id="c1",
        )
        raised = False
    except RuntimeError:
        raised = True
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    poll = (current or {}).get("poll") or {}
    assert raised is True
    assert poll.get("status") == "lost"
    assert 52 in (poll.get("lost_ids") or [])


def test_partial_price_check_retry_sends_only_unresolved_ids(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[list[int]] = []
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "partial",
                "attempt_id": "attempt-1",
                "queued_ids": list(range(1, 51)),
                "remaining_ids": [51],
                "observed_ids": list(range(1, 51)),
            },
        },
        store=store,
    )
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: list(range(1, 52)),
    )
    monkeypatch.setattr(
        tasks.celery_app,
        "send_task",
        lambda name, kwargs=None, args=None, **_opts: sent.append(list((args or [[]])[0])),
    )
    requested = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT, customer_id=20, site_key="takealot", store=store, now=NOW,
        coalesce_seconds=0, enqueue=lambda **_kw: None,
    )
    assert requested["queued"]
    attempt = requested["attempt_id"]
    assert autoconfig_schedule.claim_pair_continuation(
        TENANT, 20, "takealot", attempt_id=attempt, store=store, now=NOW,
    )
    poll = tasks._queue_pair_price_check(
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        live=True,
        log=__import__("logging").getLogger("t"),
        attempt_id=attempt,
        store=store,
    )
    assert sent == [[51]]
    assert poll["queued_ids"] == [51]
    assert poll["remaining_ids"] == []


def test_stale_price_check_completion_does_not_overwrite_a_newer_attempt(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-new",
            "finished_at": NOW.isoformat(),
            "poll": {"status": "queued", "attempt_id": "attempt-new", "queued_ids": [53]},
        },
        store=store,
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: {"polled": 1, "failed": 0, "considered_ids": [52]},
    )
    tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-old",
        chunk_id="c-old",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    assert current is not None
    assert current["attempt_id"] == "attempt-new"
    assert (current.get("poll") or {}).get("queued_ids") == [53]


def test_fetch_now_passes_pair_scope_into_the_listing_selection(monkeypatch) -> None:
    from app.worker import tasks

    captured: dict = {}
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(TENANT, 20, "takealot", {
        "status": "finished", "attempt_id": "attempt-1", "finished_at": NOW.isoformat(),
        "poll": {"status": "queued", "attempt_id": "attempt-1", "queued_ids": [52, 99],
                 "batches": [{"chunk_id": "c1", "listing_ids": [52, 99], "status": "queued"}]},
    }, store=store)
    monkeypatch.setattr(autoconfig_schedule, "default_continuation_store", lambda: store)
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda session, **kwargs: captured.update(kwargs) or {"polled": 0, "considered_ids": []},
    )
    tasks.listing_capture_fetch_now_task.run(
        [52, 99], tenant_id=TENANT, customer_id=20, site_key="takealot",
        attempt_id="attempt-1", chunk_id="c1",
    )
    assert captured.get("listing_ids") == [52, 99]
    assert captured.get("tenant_id") == TENANT
    assert captured.get("customer_id") == 20
    assert captured.get("site_key") == "takealot"


def test_blank_pair_scope_fails_closed(monkeypatch) -> None:
    from app.worker import tasks

    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    result = tasks.listing_capture_fetch_now_task.run(
        [52], tenant_id="  ", customer_id=20, site_key="takealot"
    )
    assert result["skipped"] is True
    assert result["reason"] == "incomplete_scope"


def test_individual_continuation_read_failure_is_unavailable() -> None:
    class _Broken(MemorySitePauseStore):
        def get(self, marketplace: str):
            if marketplace.startswith("autoconfigure:continuation:"):
                raise RuntimeError("record unreadable")
            return super().get(marketplace)

    store = _Broken()
    store.add_member(
        autoconfig_schedule.continuation_index_key(TENANT),
        "18:computermania-co-za",
        ttl_seconds=60,
    )
    listed, unavailable = autoconfig_schedule.try_list_pair_continuations(TENANT, store=store)
    assert listed == {}
    assert unavailable is True


def test_expired_membership_is_absent_work_not_an_outage() -> None:
    store = MemorySitePauseStore()
    store.add_member(
        autoconfig_schedule.continuation_index_key(TENANT),
        "18:computermania-co-za",
        ttl_seconds=60,
    )
    listed, unavailable = autoconfig_schedule.try_list_pair_continuations(TENANT, store=store)
    assert listed == {}
    assert unavailable is False


def test_default_continuation_store_does_not_fall_back_to_process_memory(monkeypatch) -> None:
    from app.services.listing_capture import site_pause

    monkeypatch.setattr(
        autoconfig_schedule,
        "_redis_client",
        lambda: (_ for _ in ()).throw(site_pause.redis.exceptions.ConnectionError("down")),
    )
    store = autoconfig_schedule.default_continuation_store()
    assert store is not site_pause._memory_run_store
    try:
        store.get("autoconfigure:continuation:unit-tenant:18:takealot")
        raised = False
    except Exception:
        raised = True
    assert raised is True


def test_independent_stores_share_one_reservation() -> None:
    shared = MemorySitePauseStore()
    api_store = shared
    worker_store = shared
    queued: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        queued.append(kwargs)
        return type("Sent", (), {"id": "api-1"})()

    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=api_store,
        now=NOW,
        coalesce_seconds=0,
    )
    claimed = autoconfig_schedule.claim_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        attempt_id=out.get("attempt_id"),
        store=worker_store,
        now=NOW,
    )
    other = MemorySitePauseStore()
    missed = autoconfig_schedule.claim_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        attempt_id=out.get("attempt_id"),
        store=other,
        now=NOW,
    )
    assert claimed is True
    assert missed is False
    listed, unavailable = autoconfig_schedule.try_list_pair_continuations(
        TENANT, store=worker_store, now=NOW
    )
    assert unavailable is False
    assert listed["18:computermania-co-za"]["status"] == "running"


def test_health_marks_individual_read_failure_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    class _Broken(MemorySitePauseStore):
        def get(self, marketplace: str):
            if "continuation:" in marketplace and "continuations:" not in marketplace:
                raise RuntimeError("record unreadable")
            return super().get(marketplace)

    store = _Broken()
    store.add_member(
        autoconfig_schedule.continuation_index_key(TENANT),
        "20:takealot",
        ttl_seconds=60,
    )
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(autoconfig, "_site_health", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id=TENANT, run_store=store)
    assert health["continuation_unavailable"] is True
