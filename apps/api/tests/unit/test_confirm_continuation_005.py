"""Regressions for the 005-rereview finish, retry, status and pagination findings."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from app.services.listing_capture import autoconfig_schedule
from app.services.listing_capture.registry import poll_active_listings
from app.services.listing_capture.site_pause import MemorySitePauseStore
from tests.listing_site_fixtures import html_site

TENANT = "unit-tenant"
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
SITE = html_site("takealot", rate=0)
IN_STOCK = '{"price": 999.0, "availability": "in_stock"}'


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


def _listing(lid: int, **kw):
    return SimpleNamespace(
        id=lid,
        url=kw.pop("url", f"https://example.test/takealot/{lid}"),
        marketplace="takealot",
        status=kw.pop("status", "active"),
        status_observed_at=kw.pop("status_observed_at", None),
        meta_json=kw.pop("meta_json", None),
        product_id=1,
        external_id=None,
        customer_id=20,
    )


def _queued_poll(listing_ids: list[int], chunk_id: str = "c1") -> dict:
    return {
        "status": "queued",
        "attempt_id": "attempt-1",
        "queued_ids": list(listing_ids),
        "listing_ids": list(listing_ids),
        "batches": [{"chunk_id": chunk_id, "listing_ids": list(listing_ids), "status": "queued"}],
    }


def test_finish_does_not_requeue_a_claimed_chunk() -> None:
    store = MemorySitePauseStore()
    snapshot = _queued_poll([1])
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "running",
            "attempt_id": "attempt-1",
            "queued_at": NOW.isoformat(),
            "poll": snapshot,
        },
        store=store,
    )
    assert autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1", listing_ids=[1], store=store
    )
    autoconfig_schedule.mark_pair_continuation_finished(
        TENANT,
        20,
        "takealot",
        attempt_id="attempt-1",
        store=store,
        now=NOW,
    )
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert poll["batches"][0]["status"] == "running"
    assert (
        autoconfig_schedule.claim_pair_poll_chunk(
            TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1",
            listing_ids=[1], store=store,
        )
        is False
    )


def test_finish_keeps_an_observation_written_after_the_snapshot() -> None:
    store = MemorySitePauseStore()
    snapshot = _queued_poll([1])
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "running",
            "attempt_id": "attempt-1",
            "queued_at": NOW.isoformat(),
            "poll": snapshot,
        },
        store=store,
    )
    autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1", listing_ids=[1], store=store
    )
    autoconfig_schedule.record_pair_poll_chunk(
        TENANT,
        20,
        "takealot",
        attempt_id="attempt-1",
        chunk_id="c1",
        listing_ids=[1],
        result={"outcomes": {"1": "observed"}, "polled": 1},
        store=store,
        now=NOW,
    )
    autoconfig_schedule.mark_pair_continuation_finished(
        TENANT,
        20,
        "takealot",
        attempt_id="attempt-1",
        store=store,
        now=NOW,
    )
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert poll["observed_ids"] == [1]
    assert poll["status"] == "complete"


def test_failed_registration_sends_nothing(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    sent: list[object] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "queued",
            "attempt_id": "attempt-1",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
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
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": "takealot"}],
            "excluded": [],
            "needs_pattern": [],
        },
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: list(range(1, 52)),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.register_pair_poll_chunks",
        lambda *_a, **_k: False,
    )
    monkeypatch.setattr(tasks.celery_app, "send_task", lambda *_a, **_k: sent.append(True))
    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
    )
    assert sent == []


def test_repeat_request_during_a_running_poll_does_not_replace_the_attempt() -> None:
    store = MemorySitePauseStore()
    sent: list[dict] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "running",
                "attempt_id": "attempt-1",
                "queued_at": NOW.isoformat(),
                "queued_ids": [1],
                "batches": [{"chunk_id": "c1", "listing_ids": [1], "status": "running"}],
            },
        },
        store=store,
    )
    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=lambda **kwargs: sent.append(kwargs) or type("Sent", (), {"id": "r2"})(),
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    assert out.get("queued") is False
    assert out.get("reason") == "already_queued"
    assert sent == []
    assert current is not None
    assert current["attempt_id"] == "attempt-1"
    assert current["poll"]["status"] == "running"


def test_retry_of_a_failed_read_moves_through_queued_then_the_new_outcome(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    sent: list[list[int]] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "read_failed",
                "attempt_id": "attempt-1",
                "failed_ids": [1],
                "listing_ids": [1],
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
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": "takealot"}],
            "excluded": [],
            "needs_pattern": [],
        },
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [1],
    )
    monkeypatch.setattr(
        tasks.celery_app,
        "send_task",
        lambda name, kwargs=None, args=None, **_opts: sent.append(list((args or [[]])[0])),
    )
    published: dict = {}

    def enqueue(*, kwargs, countdown=None):
        published.update(kwargs)
        return type("Sent", (), {"id": "retry-fail"})()

    autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    tasks.listing_capture_autoconfigure_sites_task.run(**published)
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert sent == [[1]]
    assert poll["queued_ids"] == [1]
    assert poll["status"] == "queued"
    assert 1 not in (poll.get("failed_ids") or [])
    chunk_id = poll["batches"][0]["chunk_id"]
    attempt_id = poll["attempt_id"]
    assert autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id=attempt_id, chunk_id=chunk_id,
        listing_ids=[1], store=store,
    )
    running = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert running["status"] == "running"
    autoconfig_schedule.record_pair_poll_chunk(
        TENANT,
        20,
        "takealot",
        attempt_id=attempt_id,
        chunk_id=chunk_id,
        listing_ids=[1],
        result={"outcomes": {"1": "observed"}, "polled": 1},
        store=store,
        now=NOW,
    )
    done = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert done["status"] == "complete"
    assert done["observed_ids"] == [1]


def test_partial_publish_after_first_chunk_completes_is_not_complete(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "queued",
            "attempt_id": "attempt-1",
            "queued_at": NOW.isoformat(),
            "run_at": NOW.isoformat(),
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
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": "takealot"}],
            "excluded": [],
            "needs_pattern": [],
        },
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: list(range(1, 52)),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **kwargs: {
            "outcomes": {str(item): "observed" for item in (kwargs.get("listing_ids") or [])},
            "polled": len(kwargs.get("listing_ids") or []),
        },
    )
    calls = {"n": 0}

    def send_first_then_fail(name, kwargs=None, args=None, **_opts):
        calls["n"] += 1
        if calls["n"] == 1:
            tasks.listing_capture_fetch_now_task.run(list((args or [[]])[0]), **(kwargs or {}))
            return
        raise RuntimeError("second chunk refused")

    monkeypatch.setattr(tasks.celery_app, "send_task", send_first_then_fail)
    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
    )
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert poll["status"] != "complete"
    assert 51 in (poll.get("remaining_ids") or [])
    assert set(poll.get("observed_ids") or []) == set(range(1, 51))


def test_observed_plus_blocked_or_skipped_is_not_complete() -> None:
    store = MemorySitePauseStore()
    for outcome, bucket in (("blocked", "blocked_ids"), ("skipped", "skipped_ids")):
        autoconfig_schedule.save_pair_continuation(
            TENANT,
            20,
            "takealot",
            {
                "status": "finished",
                "attempt_id": "attempt-1",
                "finished_at": NOW.isoformat(),
                "poll": _queued_poll([1, 2]),
            },
            store=store,
        )
        autoconfig_schedule.claim_pair_poll_chunk(
            TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1",
            listing_ids=[1, 2], store=store,
        )
        autoconfig_schedule.record_pair_poll_chunk(
            TENANT,
            20,
            "takealot",
            attempt_id="attempt-1",
            chunk_id="c1",
            listing_ids=[1, 2],
            result={"outcomes": {"1": "observed", "2": outcome}},
            store=store,
            now=NOW,
        )
        poll = autoconfig_schedule.read_pair_continuation(
            TENANT, 20, "takealot", store=store, now=NOW
        )["poll"]
        assert poll["status"] != "complete"
        assert 1 in poll["observed_ids"]
        assert 2 in poll[bucket]


def test_scheduled_poll_advances_past_a_skipped_listing(monkeypatch) -> None:
    from app.worker import tasks

    listings = [_listing(i) for i in range(1, 7)]
    listings[1].status = "dead_link"
    listings[1].meta_json = {"consecutive_failures": 3}
    listings[1].status_observed_at = NOW
    session = MagicMock()
    session.scalars.return_value.all.return_value = listings
    fetched: list[int] = []

    def getter(url: str, headers=None):
        fetched.append(int(url.rsplit("/", 1)[-1]))
        return 200, IN_STOCK

    first = poll_active_listings(
        session,
        http_get=getter,
        limit=5,
        pause_store=MemorySitePauseStore(),
        sleep=lambda _s: None,
        site_for=lambda _listing: SITE,
        log_result=False,
        now=NOW,
    )
    assert first["traversed_ids"] == [1, 2, 3, 4, 5]
    assert 2 not in first["considered_ids"]
    session.scalars.return_value.all.return_value = [listings[5]]
    second = poll_active_listings(
        session,
        http_get=getter,
        limit=5,
        exclude_ids=first["traversed_ids"],
        pause_store=MemorySitePauseStore(),
        sleep=lambda _s: None,
        site_for=lambda _listing: SITE,
        log_result=False,
        now=NOW,
    )
    assert second["traversed_ids"] == [6]
    assert fetched == [1, 3, 4, 5, 6]

    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.worker.celery_queues.dev_beat_disabled", lambda: False)
    monkeypatch.setattr(
        "app.services.listing_capture.registry.scheduler_should_run",
        lambda *_a, **_k: {"should_run": True},
    )
    pages = [
        {
            "traversed_ids": [1, 2, 3, 4, 5],
            "considered_ids": [1, 3, 4, 5],
            "polled": 4,
            "failed": 0,
        },
        {"traversed_ids": [6], "considered_ids": [6], "polled": 1, "failed": 0},
    ]
    continued: list[object] = []

    class _PollSession(_Session):
        pass

    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _PollSession())
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: pages.pop(0),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.finish_listing_poll_run",
        lambda run, *_a, **_k: run,
    )
    monkeypatch.setattr(
        tasks.listing_capture_poll_listings_task,
        "apply_async",
        lambda kwargs=None, **_k: continued.append(kwargs),
    )
    first_task = tasks.listing_capture_poll_listings_task.run()
    assert first_task.get("continued") is True
    assert continued
    second_task = tasks.listing_capture_poll_listings_task.run(continued[0]["run"])
    assert second_task.get("continued") is not True


def test_completion_during_a_repeat_request_keeps_the_observation() -> None:
    store = MemorySitePauseStore()
    sent: list[dict] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-1",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "running",
                "attempt_id": "attempt-1",
                "queued_at": NOW.isoformat(),
                "queued_ids": [1],
                "batches": [{"chunk_id": "c1", "listing_ids": [1], "status": "running"}],
            },
        },
        store=store,
    )
    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=lambda **kwargs: sent.append(kwargs) or type("Sent", (), {"id": "r2"})(),
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    autoconfig_schedule.record_pair_poll_chunk(
        TENANT,
        20,
        "takealot",
        attempt_id="attempt-1",
        chunk_id="c1",
        listing_ids=[1],
        result={"outcomes": {"1": "observed"}, "polled": 1},
        store=store,
        now=NOW,
    )
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert out.get("queued") is False
    assert sent == []
    assert poll["status"] == "complete"
    assert poll["observed_ids"] == [1]


def test_retry_after_a_partial_publish_sends_only_the_unsent_listing(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    sent: list[list[int]] = []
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
                "observed_ids": list(range(1, 51)),
                "remaining_ids": [51],
                "queued_ids": [],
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
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {
            "configured": [{"site_key": "takealot"}],
            "excluded": [],
            "needs_pattern": [],
        },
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
    published: dict = {}

    def enqueue(*, kwargs, countdown=None):
        published.update(kwargs)
        return type("Sent", (), {"id": "retry-51"})()

    autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    tasks.listing_capture_autoconfigure_sites_task.run(**published)
    assert sent == [[51]]


def test_scheduled_poll_continues_after_a_full_page_of_skips(monkeypatch) -> None:
    from app.worker import tasks

    listings = [_listing(i) for i in range(1, 7)]
    for row in listings[:5]:
        row.status = "dead_link"
        row.meta_json = {"consecutive_failures": 3}
        row.status_observed_at = NOW
    session = MagicMock()
    session.scalars.return_value.all.return_value = listings
    fetched: list[int] = []

    def getter(url: str, headers=None):
        fetched.append(int(url.rsplit("/", 1)[-1]))
        return 200, IN_STOCK

    first = poll_active_listings(
        session,
        http_get=getter,
        limit=5,
        pause_store=MemorySitePauseStore(),
        sleep=lambda _s: None,
        site_for=lambda _listing: SITE,
        log_result=False,
        now=NOW,
    )
    assert first["traversed_ids"] == [1, 2, 3, 4, 5]
    assert first["considered_ids"] == []
    assert fetched == []

    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.worker.celery_queues.dev_beat_disabled", lambda: False)
    monkeypatch.setattr(
        "app.services.listing_capture.registry.scheduler_should_run",
        lambda *_a, **_k: {"should_run": True},
    )
    pages = [
        {"traversed_ids": [1, 2, 3, 4, 5], "considered_ids": [], "polled": 0, "failed": 0},
        {"traversed_ids": [6], "considered_ids": [6], "polled": 1, "failed": 0},
    ]
    continued: list[object] = []

    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: pages.pop(0),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.finish_listing_poll_run",
        lambda run, *_a, **_k: run,
    )
    monkeypatch.setattr(
        tasks.listing_capture_poll_listings_task,
        "apply_async",
        lambda kwargs=None, **_k: continued.append(kwargs),
    )
    first_task = tasks.listing_capture_poll_listings_task.run()
    assert first_task.get("continued") is True
    second_task = tasks.listing_capture_poll_listings_task.run(continued[0]["run"])
    assert second_task.get("continued") is not True
    assert continued[0]["run"]["visited_ids"] == [1, 2, 3, 4, 5]
