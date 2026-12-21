"""Regressions for the 004-rereview retry, poll outcome, chunk and Apply findings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
        product_id=kw.pop("product_id", 1),
        external_id=None,
        customer_id=20,
    )


def test_retry_setup_keeps_prior_observations_and_sends_only_remaining(monkeypatch) -> None:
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
        return type("Sent", (), {"id": "retry-1"})()

    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=20,
        site_key="takealot",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    tasks.listing_capture_autoconfigure_sites_task.run(**published)
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )
    poll = (current or {}).get("poll") or {}
    assert out.get("queued") is True
    assert sent == [[51]]
    assert poll.get("observed_ids") == list(range(1, 51))


def test_mixed_poll_loop_keeps_failed_skipped_and_unvisited_ids() -> None:
    listings = [_listing(1), _listing(2), _listing(3), _listing(4)]
    listings[1].status = "dead_link"
    listings[1].meta_json = {"consecutive_failures": 3}
    listings[1].status_observed_at = NOW
    session = MagicMock()
    session.scalars.return_value.all.return_value = listings
    calls: list[str] = []

    def getter(url: str, headers=None):
        calls.append(url)
        if url.endswith("/3"):
            raise RuntimeError("read failed")
        return 200, IN_STOCK

    clock = {"t": 0.0}

    def now_clock():
        return clock["t"]

    def getter_and_tick(url: str, headers=None):
        clock["t"] += 10
        return getter(url, headers=headers)

    result = poll_active_listings(
        session,
        http_get=getter_and_tick,
        listing_ids=[1, 2, 3, 4],
        pause_store=MemorySitePauseStore(),
        clock=now_clock,
        sleep=lambda _s: None,
        site_for=lambda _listing: SITE,
        time_limit_seconds=15,
        log_result=False,
        now=NOW,
    )
    outcomes = result["outcomes"]
    assert outcomes["1"] == "observed"
    assert outcomes["2"] == "skipped"
    assert outcomes["3"] == "error"
    assert outcomes["4"] == "unvisited"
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
                "queued_ids": [1, 2, 3, 4],
                "batches": [{"chunk_id": "c1", "listing_ids": [1, 2, 3, 4], "status": "queued"}],
            },
        },
        store=store,
    )
    assert autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1",
        listing_ids=[1, 2, 3, 4], store=store,
    )
    assert autoconfig_schedule.record_pair_poll_chunk(
        TENANT,
        20,
        "takealot",
        attempt_id="attempt-1",
        chunk_id="c1",
        listing_ids=[1, 2, 3, 4],
        result=result,
        store=store,
        now=NOW,
    )
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert poll["status"] != "complete"
    assert 1 in poll["observed_ids"]
    assert 2 in poll["skipped_ids"]
    assert 3 in poll["failed_ids"]
    assert 4 in poll["unvisited_ids"] or 4 in poll["remaining_ids"]


def test_immediate_chunk_completion_is_not_overwritten_by_setup_finish(monkeypatch) -> None:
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
        lambda *_a, **_k: [52],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: {
            "polled": 1,
            "failed": 0,
            "considered_ids": [52],
            "outcomes": {"52": "observed"},
        },
    )

    def send_and_finish(name, kwargs=None, args=None, **_opts):
        tasks.listing_capture_fetch_now_task.run(list((args or [[]])[0]), **(kwargs or {}))

    monkeypatch.setattr(tasks.celery_app, "send_task", send_and_finish)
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
    assert 52 in (poll.get("observed_ids") or [])
    assert poll.get("status") == "complete"
    assert poll.get("queued_ids") == []


def test_stale_or_duplicate_fetch_does_not_call_the_getter(monkeypatch) -> None:
    from app.worker import tasks

    store = MemorySitePauseStore()
    polls: list[object] = []
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        20,
        "takealot",
        {
            "status": "finished",
            "attempt_id": "attempt-new",
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "queued",
                "attempt_id": "attempt-new",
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
        lambda *_a, **_k: polls.append(True) or {"outcomes": {"52": "observed"}, "polled": 1},
    )
    stale = tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-old",
        chunk_id="c1",
    )
    first = tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-new",
        chunk_id="c1",
    )
    duplicate = tasks.listing_capture_fetch_now_task.run(
        [52],
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-new",
        chunk_id="c1",
    )
    assert stale["reason"] == "stale_attempt"
    assert first["skipped"] is False
    assert duplicate["reason"] == "duplicate_or_stale_chunk"
    assert polls == [True]


def test_lost_queued_chunk_becomes_retryable_after_stale_window() -> None:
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
                "queued_at": NOW.isoformat(),
                "queued_ids": [52],
                "batches": [{"chunk_id": "c1", "listing_ids": [52], "status": "queued"}],
            },
        },
        store=store,
    )
    current = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW + timedelta(minutes=21)
    )
    poll = (current or {}).get("poll") or {}
    assert poll.get("status") == "lost"
    assert 52 in (poll.get("lost_ids") or [])
    assert autoconfig_schedule.unresolved_poll_listing_ids(poll, [52]) == [52]


def test_membership_failure_does_not_strand_the_reservation() -> None:
    class _Flaky(MemorySitePauseStore):
        def __init__(self) -> None:
            super().__init__()
            self.fail = True

        def add_member(self, name: str, member: str, *, ttl_seconds: int) -> None:
            if self.fail:
                raise RuntimeError("membership write failed")
            super().add_member(name, member, ttl_seconds=ttl_seconds)

    store = _Flaky()
    sent: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        sent.append(kwargs)
        return type("Sent", (), {"id": "m1"})()

    first = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    store.fail = False
    second = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    listed, unavailable = autoconfig_schedule.try_list_pair_continuations(
        TENANT, store=store, now=NOW
    )
    assert first.get("queued") is False
    assert second.get("queued") is True
    assert len(sent) == 1
    assert unavailable is False
    assert "18:computermania-co-za" in listed


def test_recovered_apply_replay_does_not_dispatch_without_evidence(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery.apply import empty_counts

    dispatched: list[object] = []
    receipt = {
        **empty_counts(),
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "preview_id": "preview-1",
        "setup_dispatches": [
            {
                "customer_id": 18,
                "site_key": "computermania-co-za",
                "queued": True,
                "status": "queued",
            }
        ],
    }

    class _Store:
        def load(self, tenant_id, preview_id):
            return {
                "tenant_id": tenant_id,
                "preview_id": preview_id,
                "applied": dict(receipt),
            }

        def save(self, *_a, **_k):
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: dict(receipt))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: dispatched.append(True) or {"queued": True},
    )
    first = endpoint.post_apply("preview-1", user={"role": "steward"})
    second = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == []
    assert first["setup_dispatches"][0]["queued"] is True
    assert second["setup_dispatches"][0]["queued"] is True


def test_overlapping_chunk_completions_keep_both_results() -> None:
    import threading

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
                "queued_ids": [1, 2],
                "batches": [
                    {"chunk_id": "c1", "listing_ids": [1], "status": "queued"},
                    {"chunk_id": "c2", "listing_ids": [2], "status": "queued"},
                ],
            },
        },
        store=store,
    )
    assert autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c1", listing_ids=[1], store=store
    )
    assert autoconfig_schedule.claim_pair_poll_chunk(
        TENANT, 20, "takealot", attempt_id="attempt-1", chunk_id="c2", listing_ids=[2], store=store
    )
    errors: list[BaseException] = []

    def finish(chunk_id: str, listing_id: int) -> None:
        try:
            autoconfig_schedule.record_pair_poll_chunk(
                TENANT,
                20,
                "takealot",
                attempt_id="attempt-1",
                chunk_id=chunk_id,
                listing_ids=[listing_id],
                result={"outcomes": {str(listing_id): "observed"}, "polled": 1},
                store=store,
                now=NOW,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=finish, args=("c1", 1)),
        threading.Thread(target=finish, args=("c2", 2)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    poll = autoconfig_schedule.read_pair_continuation(
        TENANT, 20, "takealot", store=store, now=NOW
    )["poll"]
    assert errors == []
    assert sorted(poll.get("observed_ids") or []) == [1, 2]
    assert poll.get("queued_ids") == []
    assert poll.get("status") == "complete"


def test_recovered_apply_reuses_plan_dispatch_evidence(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery.apply import empty_counts

    dispatched: list[object] = []
    receipt = {
        **empty_counts(),
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "preview_id": "preview-1",
    }

    class _Store:
        def load(self, tenant_id, preview_id):
            return {
                "tenant_id": tenant_id,
                "preview_id": preview_id,
                "applied": {
                    **receipt,
                    "setup_dispatches": [
                        {
                            "customer_id": 18,
                            "site_key": "computermania-co-za",
                            "queued": True,
                            "status": "queued",
                        }
                    ],
                },
            }

        def save(self, *_a, **_k):
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: dict(receipt))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.read_apply_intent",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: dispatched.append(True) or {"queued": True},
    )
    first = endpoint.post_apply("preview-1", user={"role": "steward"})
    second = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == []
    assert first["setup_dispatches"][0]["queued"] is True
    assert second["setup_dispatches"][0]["queued"] is True


def test_recovered_apply_without_dispatch_evidence_stays_unknown(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery.apply import empty_counts

    dispatched: list[object] = []
    receipt = {
        **empty_counts(),
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "preview_id": "preview-1",
    }

    class _Store:
        def load(self, tenant_id, preview_id):
            return {"tenant_id": tenant_id, "preview_id": preview_id, "applied": dict(receipt)}

        def save(self, *_a, **_k):
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda *_a, **_k: dict(receipt))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.read_apply_intent",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: dispatched.append(True) or {"queued": True},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == []
    assert body["dispatch_unknown"] is True
    assert body["setup_dispatches"][0]["reason"] == "dispatch_unknown"
