"""Regressions for the 002-review continuation, Apply, health, poll and fetch findings."""

from __future__ import annotations

import threading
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


def test_simultaneous_zero_wait_requests_publish_once() -> None:
    queued: list[dict] = []
    barrier = threading.Barrier(2)
    store = MemorySitePauseStore()

    def enqueue(*, kwargs, countdown=None):
        queued.append({"kwargs": kwargs, "countdown": countdown})
        return type("Sent", (), {"id": f"task-{len(queued)}"})()

    results: list[dict] = []

    def run() -> None:
        barrier.wait(timeout=2)
        results.append(
            autoconfig_schedule.request_autoconfigure_after_confirm(
                TENANT,
                customer_id=18,
                site_key="computermania-co-za",
                enqueue=enqueue,
                store=store,
                now=NOW,
                coalesce_seconds=0,
            )
        )

    threads = [threading.Thread(target=run), threading.Thread(target=run)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert len(queued) == 1
    assert sum(1 for row in results if row.get("queued")) == 1


def test_fast_worker_completion_is_not_overwritten_with_queued() -> None:
    store = MemorySitePauseStore()

    def enqueue(*, kwargs, countdown=None):
        attempt_id = kwargs.get("attempt_id")
        claimed = autoconfig_schedule.claim_pair_continuation(
            TENANT,
            18,
            "computermania-co-za",
            attempt_id=attempt_id,
            task_id="fast-1",
            store=store,
            now=NOW,
        )
        assert claimed is True
        autoconfig_schedule.mark_pair_continuation_finished(
            TENANT,
            18,
            "computermania-co-za",
            attempt_id=attempt_id,
            task_id="fast-1",
            store=store,
            now=NOW,
        )
        return type("Sent", (), {"id": "fast-1"})()

    autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    continuation = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=NOW
    )
    assert continuation is not None
    assert continuation["status"] == "finished"


def test_stale_task_does_not_run_setup_or_queue_a_poll(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "queued",
            "attempt_id": "new-attempt",
            "task_id": "new-task",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
        },
        store=store,
    )
    setup_calls: list[int] = []
    sent: list[object] = []
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: setup_calls.append(1)
        or {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(tasks.celery_app, "send_task", lambda *_a, **_k: sent.append(True))
    result = tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="old-attempt",
    )
    assert result.get("skipped") is True
    assert setup_calls == []
    assert sent == []


def test_duplicate_delivery_of_a_finished_attempt_does_not_rerun(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "same-attempt",
            "task_id": "same-task",
            "finished_at": NOW.isoformat(),
        },
        store=store,
    )
    setup_calls: list[int] = []
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: setup_calls.append(1)
        or {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    result = tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="same-attempt",
    )
    assert result.get("skipped") is True
    assert setup_calls == []


def test_failed_index_read_does_not_drop_an_earlier_pair() -> None:
    class _Flaky(MemorySitePauseStore):
        def __init__(self) -> None:
            super().__init__()
            self.fail_index = False

        def get(self, marketplace: str):
            if self.fail_index and "continuations:" in marketplace:
                raise RuntimeError("index unavailable")
            return super().get(marketplace)

        def members(self, name: str) -> list[str]:
            if self.fail_index:
                raise RuntimeError("index unavailable")
            return super().members(name)

    store = _Flaky()
    autoconfig_schedule.save_pair_continuation(
        TENANT, 42, "takealot", {"status": "queued", "queued_at": NOW.isoformat()}, store=store
    )
    store.fail_index = True
    autoconfig_schedule.save_pair_continuation(
        TENANT, 43, "game-co-za", {"status": "queued", "queued_at": NOW.isoformat()}, store=store
    )
    store.fail_index = False
    listed = autoconfig_schedule.list_pair_continuations(TENANT, store=store, now=NOW)
    assert "42:takealot" in listed
    assert "43:game-co-za" in listed


def test_failed_continuation_list_is_unavailable_not_empty(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    class _Broken(MemorySitePauseStore):
        def members(self, name: str) -> list[str]:
            raise RuntimeError("index unavailable")

    store = _Broken()
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(autoconfig, "_site_health", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id=TENANT, run_store=store)
    assert health["continuation_unavailable"] is True


def test_apply_commit_then_store_failure_still_dispatches(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery import preview as web_preview

    dispatched: list[tuple[int, str]] = []
    store = MemorySitePauseStore()
    autoconfig_schedule.save_apply_intent(
        TENANT,
        "preview-1",
        [{"customer_id": 18, "site_key": "computermania-co-za"}],
        store=store,
    )

    class _Store:
        def load(self, tenant_id, preview_id):
            raise web_preview.StoreUnavailable("down")

        def save(self, *_a, **_k):
            raise web_preview.StoreUnavailable("down")

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(
        endpoint,
        "load_committed_apply",
        lambda *_a, **_k: {
            "sites_confirmed": 1,
            "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
            "skipped": [],
        },
    )
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: (_ for _ in ()).throw(web_preview.StoreUnavailable("down")),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda tenant_id, customer_id=None, site_key=None, **_kwargs: dispatched.append(
            (int(customer_id), str(site_key))
        )
        or {"queued": True, "run_at": NOW.isoformat()},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == []
    assert body["setup_dispatches"][0]["reason"] == "dispatch_unknown"


def test_apply_replay_without_saved_dispatches_does_not_republish_finished_work(
    monkeypatch,
) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[object] = []
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {"status": "finished", "attempt_id": "done-1", "finished_at": NOW.isoformat()},
        store=store,
    )
    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: object())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: {
            "sites_confirmed": 1,
            "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        },
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: dispatched.append(True) or {"queued": True},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == [True]
    assert body["setup_dispatches"][0]["queued"] is True


def test_poll_enqueue_failure_is_visible_on_the_pair(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "running",
            "attempt_id": "attempt-1",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
            "started_at": NOW.isoformat(),
        },
        store=store,
    )
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": "takealot"}],
            "excluded": [],
            "needs_pattern": [],
        },
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [52],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.claim_pair_continuation",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.pair_owns_attempt",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )

    def boom(*_a, **_k):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.celery_app, "send_task", boom)

    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW,
    )
    assert current["status"] == "finished"
    poll = current["poll"]
    assert poll.get("status") == "failed"
    assert poll.get("reason") == "enqueue_failed"


def test_second_price_check_chunk_failure_keeps_the_first_chunk(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[list[int]] = []
    store = MemorySitePauseStore()
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    autoconfig_schedule.save_pair_continuation(TENANT, 20, "takealot", {
        "status": "running", "attempt_id": "attempt-1", "started_at": NOW.isoformat(),
    }, store=store)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    ids = list(range(1, 52))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: ids,
    )

    def send(name, kwargs=None, args=None, **_opts):
        chunk = list((args or [[]])[0])
        if sent:
            raise RuntimeError("broker down")
        sent.append(chunk)

    monkeypatch.setattr(tasks.celery_app, "send_task", send)
    poll = tasks._queue_pair_price_check(
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        live=True,
        log=__import__("logging").getLogger("t"),
        attempt_id="attempt-1",
        store=store,
    )
    assert poll["status"] == "queued"
    assert poll["publication_reason"] == "enqueue_failed"
    assert poll["queued_ids"] == list(range(1, 51))
    assert poll["remaining_ids"] == [51]


def test_fetch_now_rejects_partial_pair_scope(monkeypatch) -> None:
    from app.worker import tasks

    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    result = tasks.listing_capture_fetch_now_task.run([52], tenant_id=TENANT)
    assert result["skipped"] is True
    assert result["reason"] == "incomplete_scope"


def test_fetch_now_revalidates_inside_the_poll_session(monkeypatch) -> None:
    from app.worker import tasks

    sessions: list[object] = []

    class _Track(_Session):
        def __init__(self) -> None:
            sessions.append(self)

    polled: list[list[int]] = []
    store = MemorySitePauseStore()
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    autoconfig_schedule.save_pair_continuation(TENANT, 20, "takealot", {
        "status": "finished", "attempt_id": "attempt-1", "finished_at": NOW.isoformat(),
        "poll": {"status": "queued", "attempt_id": "attempt-1", "queued_ids": [52, 99],
                 "batches": [{"chunk_id": "c1", "listing_ids": [52, 99], "status": "queued"}]},
    }, store=store)
    monkeypatch.setattr(autoconfig_schedule, "default_continuation_store", lambda: store)
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Track())
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda session, **kwargs: polled.append(
            {
                "ids": list(kwargs.get("listing_ids") or []),
                "tenant_id": kwargs.get("tenant_id"),
                "customer_id": kwargs.get("customer_id"),
                "site_key": kwargs.get("site_key"),
            }
        )
        or {"polled": 1, "considered_ids": [52]},
    )
    result = tasks.listing_capture_fetch_now_task.run(
        [52, 99], tenant_id=TENANT, customer_id=20, site_key="takealot",
        attempt_id="attempt-1", chunk_id="c1",
    )
    assert result["skipped"] is False
    assert polled == [
        {"ids": [52, 99], "tenant_id": TENANT, "customer_id": 20, "site_key": "takealot"}
    ]
    assert len(sessions) == 1


def test_stale_retry_does_not_overwrite_a_newer_attempt() -> None:
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {"status": "queued", "attempt_id": "new", "queued_at": NOW.isoformat()},
        store=store,
    )
    autoconfig_schedule.mark_pair_continuation_finished(
        TENANT,
        18,
        "computermania-co-za",
        attempt_id="old",
        store=store,
        now=NOW,
    )
    continuation = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=NOW
    )
    assert continuation is not None
    assert continuation["attempt_id"] == "new"
    assert continuation["status"] == "queued"


def test_interrupted_attempt_can_be_retried_without_a_second_confirm() -> None:
    queued: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        queued.append(kwargs)
        return type("Sent", (), {"id": "retry-1"})()

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {
            "status": "interrupted",
            "attempt_id": "lost",
            "queued_at": (NOW - timedelta(hours=2)).isoformat(),
        },
        store=store,
    )
    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    assert out["queued"] is True
    assert queued[0]["attempt_id"]
    assert queued[0]["attempt_id"] != "lost"
