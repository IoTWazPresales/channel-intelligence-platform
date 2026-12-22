"""Exercise setup, publication, fetch completion and recovery as one lifecycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from threading import Barrier, Event, Thread
from types import SimpleNamespace

import pytest
from app.services.listing_capture import autoconfig
from app.services.listing_capture import autoconfig_schedule as schedule
from app.services.listing_capture.site_pause import MemorySitePauseStore
from app.worker import tasks

NOW = datetime(2026, 12, 21, 10, tzinfo=UTC)
TENANT = "unit-publication"
CUSTOMER = 20
SITE = "example-test"


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def commit(self):
        pass

    def rollback(self):
        pass


class Lifecycle:
    def __init__(self, monkeypatch):
        self.store = MemorySitePauseStore()
        self.eligible = [1, 2]
        self.live = True
        self.lookup_error = False
        self.outcomes = {1: "observed", 2: "observed"}
        self.markers = {}
        self.sent = []
        self.fetched = []
        self.publish = self.deliver
        monkeypatch.setattr(schedule, "_now", lambda: NOW)
        monkeypatch.setattr(schedule, "default_continuation_store", lambda: self.store)
        monkeypatch.setattr(schedule, "eligible_pair_listing_ids", self.lookup)
        monkeypatch.setattr(schedule, "FETCH_NOW_BATCH", 1)
        monkeypatch.setattr(tasks, "_listing_live_fetch_enabled", lambda: self.live)
        monkeypatch.setattr("app.db.session_sync.SessionLocal", Session)
        monkeypatch.setattr(autoconfig, "autoconfigure_sites", lambda *_a, **_k: {
            "configured": [{"site_key": SITE}], "excluded": [], "needs_pattern": [],
        })
        monkeypatch.setattr("app.services.listing_capture.registry.poll_active_listings", self.poll)
        monkeypatch.setattr(tasks.celery_app, "send_task", self.send)

    def lookup(self, *_args, **_kwargs):
        if self.lookup_error:
            raise RuntimeError("eligibility unavailable")
        return list(self.eligible) if self.eligible is not None else None

    def poll(self, _session, *, listing_ids, tenant_id, customer_id, site_key, **_kwargs):
        assert (tenant_id, customer_id, site_key) == (TENANT, CUSTOMER, SITE)
        self.fetched.extend(listing_ids)
        return {"outcomes": {str(i): self.outcomes[i] for i in listing_ids},
                "observed_markers": {str(i): self.markers[i] for i in listing_ids if i in self.markers}}

    def send(self, name, *, args, kwargs, **_options):
        assert name == schedule.FETCH_NOW_TASK_NAME
        self.sent.append(list(args[0]))
        return self.publish(list(args[0]), dict(kwargs))

    def deliver(self, ids, kwargs):
        return tasks.listing_capture_fetch_now_task.run(ids, **kwargs)

    def request(self, *, discovery_cycle_id=None, activation_listing_ids=None, activation_markers=None):
        published = []

        def enqueue(*, kwargs, countdown):
            published.append(kwargs)
            return SimpleNamespace(id="setup-task")

        result = schedule.request_autoconfigure_after_confirm(
            TENANT, customer_id=CUSTOMER, site_key=SITE, store=self.store,
            enqueue=enqueue, now=NOW, coalesce_seconds=0,
            discovery_cycle_id=discovery_cycle_id,
            activation_listing_ids=activation_listing_ids,
            activation_markers=activation_markers,
        )
        return result, published

    def run(self, *, discovery_cycle_id=None):
        result, published = self.request(discovery_cycle_id=discovery_cycle_id)
        assert result["queued"] is True, result
        assert len(published) == 1
        tasks.listing_capture_autoconfigure_sites_task.run(**published[0])
        return self.state()

    def state(self):
        return schedule.read_pair_continuation(TENANT, CUSTOMER, SITE, store=self.store, now=NOW)

    def health(self):
        rows, unavailable = autoconfig._merge_pair_continuations(TENANT, {}, self.store)
        assert not unavailable
        return autoconfig._pair_health_row(rows[schedule.pair_id(CUSTOMER, SITE)], [
            {"site_key": SITE, "configured": True},
        ])

    def seed_partial(self):
        schedule.save_pair_continuation(TENANT, CUSTOMER, SITE, {
            "status": "finished", "attempt_id": "previous", "finished_at": NOW.isoformat(),
            "poll": {"status": "partial", "attempt_id": "previous", "listing_ids": [1, 2],
                     "observed_ids": [1], "remaining_ids": [2], "queued_ids": []},
        }, store=self.store)


@pytest.fixture
def lifecycle(monkeypatch):
    return Lifecycle(monkeypatch)


@pytest.mark.parametrize("fault,reason", [
    ("disabled", "live_fetch_not_enabled"), ("lookup_error", "listing_read_failed"),
    ("ineligible", "listings_ineligible"), ("missing_reader", "reader_not_configured"),
])
def test_retry_preserves_scope_when_no_work_can_be_published(lifecycle, fault, reason):
    lifecycle.seed_partial()
    if fault == "disabled":
        lifecycle.live = False
    elif fault == "lookup_error":
        lifecycle.lookup_error = True
    elif fault == "ineligible":
        lifecycle.eligible = [1]
    else:
        lifecycle.eligible = None

    poll = lifecycle.run()["poll"]
    assert lifecycle.sent == []
    assert poll["observed_ids"] == [1]
    assert poll["remaining_ids"] == [2]
    assert poll["status"] != "complete"
    assert poll["reason"] == reason
    assert poll["listing_ids"] == [1, 2]
    assert poll["ineligible_ids"] == ([2] if fault == "ineligible" else [])
    assert lifecycle.health()["next_action"]

    lifecycle.live = True
    lifecycle.lookup_error = False
    lifecycle.eligible = [1, 2]
    recovered = lifecycle.run()["poll"]
    assert lifecycle.sent == [[2]]
    assert recovered["status"] == "complete"
    assert sorted(recovered["observed_ids"]) == [1, 2]
    assert recovered["remaining_ids"] == []


@pytest.mark.parametrize("registration", [True, False])
def test_zero_accepted_publication_is_failed_and_immediately_retryable(
    lifecycle, monkeypatch, registration,
):
    lifecycle.eligible = [1]
    original = schedule.register_pair_poll_chunks

    def reject_send(_ids, _kwargs):
        raise RuntimeError("broker refused publication")

    if registration:
        monkeypatch.setattr(schedule, "register_pair_poll_chunks", lambda *_a, **_k: False)
    else:
        lifecycle.publish = reject_send
    poll = lifecycle.run()["poll"]
    assert poll["status"] == "failed"
    assert poll["reason"] == ("registration_failed" if registration else "enqueue_failed")
    assert poll["queued_ids"] == []
    assert poll["remaining_ids"] == [1]
    assert lifecycle.health()["next_action"]
    assert lifecycle.fetched == []

    monkeypatch.setattr(schedule, "register_pair_poll_chunks", original)
    lifecycle.publish = lifecycle.deliver
    recovered = lifecycle.run()["poll"]
    assert recovered["status"] == "complete"
    assert lifecycle.fetched == [1]


@pytest.mark.parametrize("timing", ["during_send", "before_finish", "after_finish"])
@pytest.mark.parametrize("outcome,bucket,status", [
    ("observed", "observed_ids", "complete"),
    ("unchanged", "unchanged_ids", "complete"),
    ("error", "failed_ids", "read_failed"),
    ("refused", "refused_ids", "read_failed"),
    ("blocked", "blocked_ids", "blocked"),
    ("skipped", "skipped_ids", "skipped"),
    ("lost", "lost_ids", "lost"),
    ("unvisited", "unvisited_ids", "skipped"),
])
def test_worker_outcomes_survive_setup_finish(
    lifecycle, monkeypatch, timing, outcome, bucket, status,
):
    lifecycle.eligible = [1]
    lifecycle.outcomes = {1: outcome}
    pending = []
    original_finish = schedule.mark_pair_continuation_finished
    if timing != "during_send":
        lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    if timing == "before_finish":
        def finish(*args, **kwargs):
            lifecycle.deliver(*pending.pop())
            return original_finish(*args, **kwargs)
        monkeypatch.setattr(schedule, "mark_pair_continuation_finished", finish)

    lifecycle.run()
    if timing == "after_finish":
        lifecycle.deliver(*pending.pop())
    poll = lifecycle.state()["poll"]
    assert poll["status"] == status
    assert poll[bucket] == [1]
    assert poll["queued_ids"] == []
    assert poll["remaining_ids"] == ([] if status == "complete" else [1])
    assert lifecycle.health()["poll_status"] == status
    if status != "complete":
        assert lifecycle.health()["next_action"]
        monkeypatch.setattr(schedule, "mark_pair_continuation_finished", original_finish)
        lifecycle.publish = lifecycle.deliver
        lifecycle.outcomes = {1: "observed"}
        assert lifecycle.run()["poll"]["status"] == "complete"


@pytest.mark.parametrize("outcome,status,reason", [
    ("observed", "complete", None), ("refused", "read_failed", "refused"),
    ("error", "read_failed", "read_failed"),
])
def test_claim_wins_publication_error_and_worker_completion_is_retained(
    lifecycle, outcome, status, reason,
):
    from kombu.exceptions import OperationalError

    lifecycle.eligible = [1]
    lifecycle.outcomes = {1: outcome}
    pending = []

    def claim_then_error(ids, kwargs):
        # The fake broker delivered the message synchronously, then lost its acknowledgement.
        lifecycle.deliver(ids, kwargs)
        pending.append((ids, kwargs))
        raise OperationalError("broker acknowledgement lost")

    lifecycle.publish = claim_then_error
    poll = lifecycle.run()["poll"]
    assert poll["status"] == status
    assert poll["reason"] == reason
    assert poll["outcomes"] == {"1": outcome}
    assert not poll.get("publication_reason")
    assert poll["queued_ids"] == []
    assert lifecycle.deliver(*pending.pop())["skipped"] is True
    assert lifecycle.fetched == [1]
    if outcome == "refused":
        assert "pause" in lifecycle.health()["next_action"]


def test_retirement_wins_late_delivery_after_unknown_publication(lifecycle):
    from kombu.exceptions import OperationalError

    lifecycle.eligible = [1]
    pending = []

    def send_then_error(ids, kwargs):
        pending.append((ids, kwargs))
        raise OperationalError("broker acknowledgement lost")

    lifecycle.publish = send_then_error
    poll = lifecycle.run()["poll"]
    assert poll["status"] == "failed"
    assert poll["reason"] == "publication_unknown"
    assert poll["queued_ids"] == []
    assert lifecycle.deliver(*pending.pop())["skipped"] is True
    assert lifecycle.fetched == []
    lifecycle.publish = lifecycle.deliver
    assert lifecycle.run()["poll"]["observed_ids"] == [1]
    assert lifecycle.fetched == [1]


@pytest.mark.parametrize("outcome,status,reason", [
    ("observed", "complete", None), ("refused", "read_failed", "refused"),
    ("error", "read_failed", "read_failed"),
])
def test_running_claim_survives_rejection_and_setup_finish(
    lifecycle, monkeypatch, outcome, status, reason,
):
    started = Event()
    release = Event()
    lifecycle.eligible = [1]
    lifecycle.outcomes = {1: outcome}
    threads = []
    errors = []

    def slow_poll(*args, **kwargs):
        started.set()
        assert release.wait(timeout=10)
        return lifecycle.poll(*args, **kwargs)

    monkeypatch.setattr("app.services.listing_capture.registry.poll_active_listings", slow_poll)

    def deliver(ids, kwargs):
        try:
            lifecycle.deliver(ids, kwargs)
        except BaseException as exc:
            errors.append(exc)

    def reject_after_claim(ids, kwargs):
        thread = Thread(target=deliver, args=(ids, kwargs))
        threads.append(thread)
        thread.start()
        assert started.wait(timeout=5)
        raise RuntimeError("broker failed after delivery")

    lifecycle.publish = reject_after_claim
    try:
        state = lifecycle.run()
        assert state["status"] == "finished"
        assert state["poll"]["status"] == "running"
        assert state["poll"]["queued_ids"] == [1]
        assert lifecycle.request()[0]["reason"] == "already_queued"
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()
    assert errors == []
    poll = lifecycle.state()["poll"]
    assert poll["status"] == status
    assert poll["reason"] == reason
    assert poll["outcomes"] == {"1": outcome}
    assert not poll.get("publication_reason")
    assert lifecycle.fetched == [1]
    if outcome == "refused":
        assert "pause" in lifecycle.health()["next_action"]


def test_refusal_with_unsent_work_preserves_both_facts(lifecycle):
    lifecycle.outcomes = {1: "refused", 2: "observed"}

    def reject_second(ids, kwargs):
        if ids == [2]:
            raise RuntimeError("second chunk rejected")
        return lifecycle.deliver(ids, kwargs)

    lifecycle.publish = reject_second
    poll = lifecycle.run()["poll"]
    assert poll["reason"] == "refused"
    assert poll["publication_reason"] == "enqueue_failed"
    assert poll["refused_ids"] == [1]
    assert poll["remaining_ids"] == [1, 2]
    assert poll["queued_ids"] == []
    health = lifecycle.health()
    assert "refused" in health["setup_reason"]
    assert "queue" in health["setup_reason"]
    assert "pause" in health["next_action"]


def test_new_apply_cycle_checks_new_stock_after_targeted_retry(lifecycle, monkeypatch):
    from app.api.v1.endpoints import listing_discovery as endpoint
    from app.services.listing_capture.web_discovery.apply import empty_counts
    from app.services.listing_capture.web_discovery.preview import MemoryPlanStore

    lifecycle.seed_partial()
    lifecycle.eligible = [1, 3]
    lifecycle.outcomes[3] = "observed"
    previous = lifecycle.run()["poll"]
    assert previous["listing_ids"] == [1, 2]
    assert previous["ineligible_ids"] == [2]
    assert lifecycle.sent == []

    class ApplySession(Session):
        def execute(self, *_args, **_kwargs):
            return None

        def scalar(self, *_args, **_kwargs):
            return None

    receipts = {}
    plan_store = MemoryPlanStore()
    monkeypatch.setattr(endpoint, "SessionLocal", ApplySession)
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: plan_store)
    monkeypatch.setattr(endpoint, "load_committed_apply", lambda _s, _t, pid: receipts.get(pid))
    monkeypatch.setattr(schedule, "coalesce_seconds_for", lambda _tenant: 0)
    monkeypatch.setattr(
        "app.services.listing_capture.site_pause.default_run_state_store", lambda: lifecycle.store,
    )

    def apply(_session, _store, *, preview_id, **_kwargs):
        receipt = {**empty_counts(), "sites_confirmed": 1, "preview_id": preview_id,
                   "confirmed_pairs": [{"customer_id": CUSTOMER, "site_key": SITE}]}
        receipts[preview_id] = dict(receipt)
        return receipt

    def enqueue(*, kwargs, countdown):
        tasks.listing_capture_autoconfigure_sites_task.run(**kwargs)
        return SimpleNamespace(id="new-preview-task")

    monkeypatch.setattr(endpoint.web_apply, "apply_plan", apply)
    monkeypatch.setattr(schedule, "_send_task", enqueue)
    applied = endpoint.post_apply("new-preview", user={"role": "steward"})
    assert applied["setup_dispatches"][0]["queued"]
    poll = lifecycle.state()["poll"]
    assert poll["listing_ids"] == [1, 2, 3]
    assert poll["observed_ids"] == [1, 3]
    assert poll["ineligible_ids"] == [2]
    assert poll["remaining_ids"] == [2]
    assert lifecycle.sent == [[3]]
    replayed = endpoint.post_apply("new-preview", user={"role": "steward"})
    assert replayed["setup_dispatches"] == applied["setup_dispatches"]
    assert lifecycle.sent == [[3]]
    # The new cycle has fixed its denominator. Another newly eligible listing
    # belongs to a further discovery cycle, even when ID 2 becomes eligible.
    lifecycle.eligible = [1, 2, 3, 4]
    assert lifecycle.run()["poll"]["status"] == "complete"
    assert lifecycle.sent == [[3], [2]]
    assert lifecycle.fetched == [3, 2]


def test_new_cycle_scope_is_established_only_after_eligibility_recovers(lifecycle):
    lifecycle.seed_partial()
    lifecycle.eligible = [1, 3]
    lifecycle.outcomes[3] = "observed"
    lifecycle.lookup_error = True
    poll = lifecycle.run(discovery_cycle_id="new-preview")["poll"]
    assert poll["listing_ids"] == [1, 2]
    assert poll["remaining_ids"] == [2]
    assert lifecycle.sent == []
    assert lifecycle.request(discovery_cycle_id="new-preview")[1] == []

    lifecycle.lookup_error = False
    recovered = lifecycle.run()["poll"]
    assert recovered["listing_ids"] == [1, 2, 3]
    assert recovered["observed_ids"] == [1, 3]
    assert recovered["ineligible_ids"] == [2]
    assert lifecycle.sent == [[3]]
    assert not recovered.get("pending_scope_expansion")


def test_partial_publication_keeps_accepted_claim_and_retries_only_unsent(lifecycle):
    accepted = []

    def reject_second(ids, kwargs):
        if ids == [2]:
            raise RuntimeError("definite rejection")
        accepted.append((ids, kwargs))

    lifecycle.publish = reject_second
    poll = lifecycle.run()["poll"]
    assert poll["queued_ids"] == [1]
    assert poll["remaining_ids"] == [2]
    assert poll["publication_reason"] == "enqueue_failed"
    assert lifecycle.request()[0]["reason"] == "already_queued"
    lifecycle.deliver(*accepted.pop())
    poll = lifecycle.state()["poll"]
    assert poll["status"] == "partial"
    assert poll["observed_ids"] == [1]
    assert poll["remaining_ids"] == [2]
    lifecycle.publish = lifecycle.deliver
    assert lifecycle.run()["poll"]["status"] == "complete"
    assert lifecycle.sent == [[1], [2], [2]]
    assert lifecycle.fetched == [1, 2]


@pytest.mark.parametrize("invalid_ids", [[], [2], [1, 2], [1, 1], [True], ["1"], [1] * 51])
def test_scoped_delivery_must_match_claimed_chunk_before_fetch(lifecycle, invalid_ids):
    lifecycle.eligible = [1]
    pending = []
    lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    lifecycle.run()
    ids, kwargs = pending.pop()
    assert lifecycle.deliver(invalid_ids, kwargs)["skipped"] is True
    assert lifecycle.fetched == []
    assert lifecycle.state()["poll"]["queued_ids"] == [1]
    lifecycle.deliver(ids, kwargs)
    assert lifecycle.fetched == [1]


@pytest.mark.parametrize("field,value", [
    ("tenant_id", "elsewhere"), ("customer_id", 21), ("site_key", "wrong-site"),
    ("attempt_id", None), ("chunk_id", None), ("chunk_id", "other"),
])
def test_scoped_delivery_rejects_wrong_or_missing_metadata(lifecycle, field, value):
    lifecycle.eligible = [1]
    pending = []
    lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    lifecycle.run()
    ids, kwargs = pending.pop()
    assert lifecycle.deliver(ids, {**kwargs, field: value})["skipped"] is True
    assert lifecycle.fetched == []
    lifecycle.deliver(ids, kwargs)
    assert lifecycle.fetched == [1]


def test_fresh_claim_remains_owned_when_original_plan_is_stale(lifecycle, monkeypatch):
    lifecycle.eligible = [1, 2]
    pending = []
    lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    lifecycle.run()
    _, kwargs = pending[0]
    claim_time = NOW + timedelta(minutes=19)
    monkeypatch.setattr(schedule, "_now", lambda: claim_time)
    assert schedule.claim_pair_poll_chunk(
        TENANT, CUSTOMER, SITE, attempt_id=kwargs["attempt_id"],
        chunk_id=kwargs["chunk_id"], listing_ids=[1], store=lifecycle.store,
    )
    later = NOW + timedelta(minutes=21)
    monkeypatch.setattr(schedule, "_now", lambda: later)
    state = schedule.read_pair_continuation(
        TENANT, CUSTOMER, SITE, store=lifecycle.store, now=later,
    )
    assert state["poll"]["status"] == "running"
    assert state["poll"]["queued_ids"] == [1]
    assert state["poll"]["lost_ids"] == [2]
    result = schedule.request_autoconfigure_after_confirm(
        TENANT, customer_id=CUSTOMER, site_key=SITE, store=lifecycle.store,
        enqueue=lambda **_: pytest.fail("fresh claim must coalesce"), now=later, coalesce_seconds=0,
    )
    assert result["reason"] == "already_queued"


def test_aggregate_only_poll_result_cannot_claim_observation(lifecycle, monkeypatch):
    lifecycle.eligible = [1]
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings",
        lambda *_a, **_k: {"polled": 1, "failed": 0, "considered_ids": [1]},
    )
    poll = lifecycle.run()["poll"]
    assert poll["status"] == "skipped"
    assert poll["observed_ids"] == []
    assert poll["unvisited_ids"] == [1]


def test_concurrent_fetches_keep_mixed_results_and_retry_only_unresolved(lifecycle, monkeypatch):
    pending = []
    lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    lifecycle.run()
    barrier = Barrier(2)

    def mixed_poll(_session, *, listing_ids, **_kwargs):
        barrier.wait(timeout=5)
        return {"outcomes": {str(i): "observed" if i == 1 else "error" for i in listing_ids}}

    monkeypatch.setattr("app.services.listing_capture.registry.poll_active_listings", mixed_poll)
    errors = []

    def deliver(args):
        try:
            lifecycle.deliver(*args)
        except BaseException as exc:
            errors.append(exc)

    threads = [Thread(target=deliver, args=(message,)) for message in pending]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert errors == []
    poll = lifecycle.state()["poll"]
    assert poll["status"] == "partial"
    assert poll["observed_ids"] == [1]
    assert poll["failed_ids"] == [2]
    assert poll["remaining_ids"] == [2]
    monkeypatch.setattr(
        "app.services.listing_capture.registry.poll_active_listings", lifecycle.poll,
    )
    lifecycle.publish = lifecycle.deliver
    assert lifecycle.run()["poll"]["status"] == "complete"
    assert lifecycle.sent == [[1], [2], [2]]


def test_worker_completion_wins_stale_retry_compare_and_set(lifecycle, monkeypatch):
    lifecycle.eligible = [1]
    pending = []
    lifecycle.publish = lambda ids, kwargs: pending.append((ids, kwargs))
    lifecycle.run()
    ids, kwargs = pending.pop()
    assert schedule.claim_pair_poll_chunk(
        TENANT, CUSTOMER, SITE, attempt_id=kwargs["attempt_id"],
        chunk_id=kwargs["chunk_id"], listing_ids=ids, store=lifecycle.store,
    )
    later = NOW + timedelta(minutes=21)
    monkeypatch.setattr(schedule, "_now", lambda: later)
    original_cas = lifecycle.store.compare_and_set
    completed = False

    def completion_races_retry(*args, **cas):
        nonlocal completed
        if not completed and cas["record"]["attempt_id"] != kwargs["attempt_id"]:
            completed = True
            assert schedule.record_pair_poll_chunk(
                TENANT, CUSTOMER, SITE, attempt_id=kwargs["attempt_id"],
                chunk_id=kwargs["chunk_id"], listing_ids=ids,
                result={"outcomes": {"1": "observed"}}, store=lifecycle.store,
            )
        return original_cas(*args, **cas)

    monkeypatch.setattr(lifecycle.store, "compare_and_set", completion_races_retry)
    retry = schedule.request_autoconfigure_after_confirm(
        TENANT, customer_id=CUSTOMER, site_key=SITE, store=lifecycle.store,
        enqueue=lambda **_: pytest.fail("completed scope must never be sent again"),
        now=later, coalesce_seconds=0,
    )
    assert completed
    assert retry["reason"] == "already_finished"
    state = schedule.read_pair_continuation(
        TENANT, CUSTOMER, SITE, store=lifecycle.store, now=later,
    )
    assert state["attempt_id"] == kwargs["attempt_id"]
    assert state["poll"]["status"] == "complete"
    assert state["poll"]["observed_ids"] == [1]
