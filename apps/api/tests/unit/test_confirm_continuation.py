"""Confirm and Apply keep the assignment and report reader-setup dispatch honestly."""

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


def test_zero_wait_second_request_does_not_queue_again() -> None:
    queued: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        queued.append({"kwargs": kwargs, "countdown": countdown})

    store = MemorySitePauseStore()
    first = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    second = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    assert first["queued"] is True
    assert second["queued"] is False
    assert second["reason"] in {"coalesced", "already_queued"}
    assert len(queued) == 1
    continuation = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=NOW
    )
    assert continuation is not None
    assert continuation["status"] == "queued"


def test_enqueue_failure_is_kept_on_the_pair() -> None:
    def enqueue(*, kwargs, countdown=None):
        raise RuntimeError("broker down")

    store = MemorySitePauseStore()
    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        TENANT,
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=NOW,
        coalesce_seconds=0,
    )
    assert out == {"queued": False, "reason": "enqueue_failed"}
    continuation = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=NOW
    )
    assert continuation is not None
    assert continuation["status"] == "enqueue_failed"


def test_stale_queued_run_reads_as_interrupted() -> None:
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {
            "status": "queued",
            "queued_at": (NOW - timedelta(hours=2)).isoformat(),
            "run_at": (NOW - timedelta(hours=2)).isoformat(),
        },
        store=store,
    )
    continuation = autoconfig_schedule.read_pair_continuation(
        TENANT, 18, "computermania-co-za", store=store, now=NOW
    )
    assert continuation is not None
    assert continuation["status"] == "interrupted"


def test_setup_retry_after_failure_queues_again() -> None:
    queued: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        queued.append(kwargs)

    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {"status": "enqueue_failed", "queued_at": NOW.isoformat()},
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
    assert len(queued) == 1


def test_confirm_endpoint_returns_enqueue_failure_without_undoing_confirm(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(
        endpoint.web_apply,
        "decide_site_candidate",
        lambda *_a, **_k: {
            "id": 9,
            "status": "confirmed",
            "site_created": True,
            "customer_id": 18,
            "site_key": "computermania-co-za",
        },
    )
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: {"queued": False, "reason": "enqueue_failed"},
    )
    body = endpoint.post_site_candidate(
        9, endpoint.CandidateDecisionBody(action="confirm"), user={"role": "steward"}
    )
    assert body["id"] == 9
    assert body["status"] == "confirmed"
    assert body["setup"]["reason"] == "enqueue_failed"
    assert body["setup"]["queued"] is False


def test_apply_endpoint_returns_each_pair_dispatch(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[tuple[int, str]] = []

    def fake_dispatch(tenant_id, customer_id=None, site_key=None, *, discovery_cycle_id=None):
        assert discovery_cycle_id == "preview-1"
        dispatched.append((int(customer_id), str(site_key)))
        if site_key == "game-co-za":
            return {"queued": False, "reason": "enqueue_failed"}
        return {"queued": True, "run_at": NOW.isoformat()}

    saved: dict[str, object] = {}

    class _Store:
        def load(self, tenant_id, preview_id):
            return {
                "applied": saved.get("applied"),
                "tenant_id": tenant_id,
                "preview_id": preview_id,
            }

        def save(self, tenant_id, preview_id, plan):
            saved["applied"] = plan.get("applied")

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: _Store())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(
        endpoint.web_apply,
        "apply_plan",
        lambda *_a, **_k: {
            "sites_confirmed": 2,
            "confirmed_pairs": [
                {"customer_id": 18, "site_key": "computermania-co-za"},
                {"customer_id": 57, "site_key": "game-co-za"},
            ],
        },
    )
    monkeypatch.setattr(endpoint, "dispatch_autoconfigure", fake_dispatch)
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == [(18, "computermania-co-za"), (57, "game-co-za")]
    outcomes = {(row["customer_id"], row["site_key"]): row for row in body["setup_dispatches"]}
    assert outcomes[(18, "computermania-co-za")]["queued"] is True
    assert outcomes[(57, "game-co-za")]["reason"] == "enqueue_failed"


def test_apply_replay_does_not_dispatch_again(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[object] = []
    cached = {
        "sites_confirmed": 1,
        "confirmed_pairs": [{"customer_id": 18, "site_key": "computermania-co-za"}],
        "setup_dispatches": [
            {
                "customer_id": 18,
                "site_key": "computermania-co-za",
                "queued": True,
                "run_at": NOW.isoformat(),
            }
        ],
    }

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: object())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(endpoint.web_apply, "apply_plan", lambda *_a, **_k: dict(cached))
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda *_a, **_k: dispatched.append(True) or {"queued": True},
    )
    body = endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == []
    assert body["setup_dispatches"] == cached["setup_dispatches"]


def test_setup_endpoint_still_reports_enqueue_failure(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as capture_endpoint
    from fastapi import HTTPException

    monkeypatch.setattr(capture_endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(capture_endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.site_keys_for_customer",
        lambda *_a, **_k: ["takealot"],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.request_autoconfigure_after_confirm",
        lambda *_a, **_k: {"queued": False, "reason": "enqueue_failed"},
    )
    try:
        capture_endpoint.post_setup_site(
            capture_endpoint.SiteSetupBody(customer_id=20, site_key="takealot"),
            user={"role": "steward", "tenant_id": TENANT},
        )
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("expected 503")


def test_health_shows_queued_continuation_before_setup_finishes(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {"status": "queued", "queued_at": NOW.isoformat(), "run_at": NOW.isoformat()},
        store=store,
    )
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(autoconfig, "_site_health", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id=TENANT, run_store=store)
    rows = {(row["customer_id"], row["site_key"]): row for row in health["pair_setup"]}
    pair = rows[(18, "computermania-co-za")]
    assert pair["continuation_status"] == "queued"
    assert pair["setup_reason"] == "Reader setup is queued"
    assert "Set up the reader" not in (pair.get("next_action") or "")


def test_health_omits_worker_listing_ids_and_markers(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    store = MemorySitePauseStore()
    autoconfig_schedule.save_pair_continuation(
        TENANT,
        18,
        "computermania-co-za",
        {
            "status": "finished",
            "queued_at": NOW.isoformat(),
            "finished_at": NOW.isoformat(),
            "poll": {
                "status": "partial",
                "listing_ids": [777],
                "observed_ids": [],
                "failed_ids": [777],
                "remaining_ids": [777],
                "observed_markers": {"777": "secret-marker"},
                "batches": [{"listing_ids": [777], "status": "failed"}],
                "outcomes": {"777": "error"},
            },
        },
        store=store,
    )
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(autoconfig, "_site_health", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id=TENANT, run_store=store)
    dumped = str(health)
    assert "777" not in dumped
    assert "secret-marker" not in dumped
    pair = health["pair_setup"][0]
    poll = pair["continuation"]["poll"]
    assert poll["status"] == "read_failed"
    assert "listing_ids" not in poll
    assert "observed_markers" not in poll
    assert poll["intended_count"] == 1
    assert poll["outstanding_count"] == 1


def test_on_demand_setup_polls_only_the_pair_listings(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[dict] = []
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

    class _TaskSession(_Session):
        pass

    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _TaskSession())
    monkeypatch.setattr(autoconfig_schedule, "_now", lambda: NOW)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [52, 53],
    )
    monkeypatch.setattr(
        tasks.celery_app,
        "send_task",
        lambda name, kwargs=None, args=None, **_opts: sent.append(
            {"name": name, "kwargs": kwargs or {}, "args": args or []}
        ),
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
        "app.services.listing_capture.autoconfig_schedule.mark_pair_continuation_finished",
        lambda *_a, **_k: None,
    )
    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
    )
    assert sent == [
        {
            "name": "listing_capture.fetch_now",
            "kwargs": {
                "tenant_id": TENANT,
                "customer_id": 20,
                "site_key": "takealot",
                "attempt_id": "attempt-1",
                "chunk_id": "attempt-1:0",
            },
            "args": [[52, 53]],
        }
    ]


def test_on_demand_setup_does_not_poll_when_the_pair_has_no_listings(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[object] = []
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.default_continuation_store",
        lambda: MemorySitePauseStore(),
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(tasks.celery_app, "send_task", lambda *_a, **_k: sent.append(True))
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.claim_pair_continuation",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.pair_owns_attempt",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.mark_pair_continuation_finished",
        lambda *_a, **_k: None,
    )
    tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=57,
        site_key="game-co-za",
        attempt_id="attempt-1",
    )
    assert sent == []


def test_scheduled_setup_does_not_start_a_pair_poll(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[object] = []
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr("app.worker.celery_queues.dev_beat_disabled", lambda: False)
    monkeypatch.setattr(
        "app.services.tenant_settings.tenants_with_true",
        lambda *_a, **_k: [TENANT],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.due_scheduled_tenants",
        lambda *_a, **_k: ([TENANT], []),
    )
    monkeypatch.setattr(
        tasks.celery_app, "send_task", lambda name, **kwargs: sent.append((name, kwargs["kwargs"]))
    )
    tasks.listing_capture_autoconfigure_sites_task.run(tenant_id=TENANT)
    # No price check for one pair. The daily run asks once for matching, for its own tenants.
    assert sent == [
        ("listing_capture.start_matching", {"tenant_ids": [TENANT], "trigger": "daily_run"})
    ]


def test_on_demand_without_a_pair_does_not_poll_every_listing(monkeypatch) -> None:
    from app.worker import tasks

    sent: list[dict] = []
    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.autoconfigure_sites",
        lambda *_a, **_k: {"configured": [], "excluded": [], "needs_pattern": []},
    )
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        tasks.celery_app,
        "send_task",
        lambda name, kwargs=None, args=None, **_opts: sent.append(
            {"name": name, "kwargs": kwargs or {}, "args": args or []}
        ),
    )
    tasks.listing_capture_autoconfigure_sites_task.run(tenant_id=TENANT, on_demand=True)
    assert sent == []


def test_pair_poll_enqueue_failure_does_not_undo_setup(monkeypatch) -> None:
    from app.worker import tasks

    finished: list[str] = []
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
    monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: True)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.eligible_pair_listing_ids",
        lambda *_a, **_k: [52],
    )

    def boom(*_a, **_k):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.celery_app, "send_task", boom)
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.claim_pair_continuation",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.pair_owns_attempt",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.mark_pair_continuation_finished",
        lambda *_a, **_k: finished.append("finished"),
    )
    result = tasks.listing_capture_autoconfigure_sites_task.run(
        tenant_id=TENANT,
        on_demand=True,
        customer_id=20,
        site_key="takealot",
        attempt_id="attempt-1",
    )
    assert result["skipped"] is False
    assert finished == ["finished"]
