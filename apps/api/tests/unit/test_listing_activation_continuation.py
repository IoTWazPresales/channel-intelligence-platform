"""Committed activation intent under both setup/worker settlement orders."""

from types import SimpleNamespace

from app.services.listing_capture import autoconfig_schedule as schedule
from app.worker import tasks
from tests.unit.test_confirm_continuation_publication import Lifecycle


def _successors(monkeypatch):
    sent = []

    def enqueue(*, kwargs, countdown):
        sent.append(kwargs)
        return SimpleNamespace(id="successor")

    monkeypatch.setattr(schedule, "coalesce_seconds_for", lambda _tenant: 0)
    monkeypatch.setattr(schedule, "_send_task", enqueue)
    return sent


def test_registration_already_observed_by_active_setup_does_not_repeat(monkeypatch):
    lifecycle = Lifecycle(monkeypatch)
    successors = _successors(monkeypatch)
    _, first = lifecycle.request(discovery_cycle_id="initial")
    lifecycle.eligible.append(3)
    lifecycle.outcomes[3] = "observed"
    lifecycle.markers[3] = "new-registration"
    pending, sent = lifecycle.request(
        discovery_cycle_id="registration3",
        activation_listing_ids=[3],
        activation_markers={"3": "new-registration"},
    )
    assert pending["reason"] == "activation_pending" and sent == []
    tasks.listing_capture_autoconfigure_sites_task.run(**first[0])
    assert lifecycle.fetched == [1, 2, 3]
    assert successors == []
    assert not lifecycle.state().get("pending_operations")
    assert lifecycle.state()["poll"]["observed_markers"] == {"3": "new-registration"}
    replay, sent = lifecycle.request(discovery_cycle_id="registration3", activation_listing_ids=[3])
    assert not replay["queued"] and sent == []


def test_registration_during_accepted_chunks_automatically_visits_only_new_stock(monkeypatch):
    lifecycle = Lifecycle(monkeypatch)
    successors = _successors(monkeypatch)
    deferred = []
    lifecycle.publish = lambda ids, kwargs: (
        deferred.append((ids, kwargs)) or SimpleNamespace(id="fetch")
    )
    _, first = lifecycle.request(discovery_cycle_id="initial")
    tasks.listing_capture_autoconfigure_sites_task.run(**first[0])
    assert lifecycle.state()["poll"]["status"] == "queued"
    lifecycle.eligible.append(3)
    lifecycle.outcomes[3] = "observed"
    lifecycle.markers[3] = "registration"
    pending, sent = lifecycle.request(
        discovery_cycle_id="new",
        activation_listing_ids=[3],
        activation_markers={"3": "registration"},
    )
    assert pending["reason"] == "activation_pending" and sent == []
    lifecycle.deliver(*deferred[0])
    assert successors == []
    lifecycle.deliver(*deferred[1])
    assert len(successors) == 1
    lifecycle.publish = lifecycle.deliver
    tasks.listing_capture_autoconfigure_sites_task.run(**successors[0])
    assert lifecycle.fetched == [1, 2, 3]
    assert lifecycle.state()["poll"]["observed_ids"] == [1, 2, 3]
    replay, sent = lifecycle.request(discovery_cycle_id="initial")
    assert not replay["queued"] and sent == []


def test_changed_destination_during_poll_invalidates_only_old_marker(monkeypatch):
    lifecycle = Lifecycle(monkeypatch)
    lifecycle.markers[1] = "old-url"
    successors = _successors(monkeypatch)
    deferred = []
    lifecycle.publish = lambda ids, kwargs: (
        deferred.append((ids, kwargs)) or SimpleNamespace(id="fetch")
    )
    _, first = lifecycle.request(discovery_cycle_id="initial")
    tasks.listing_capture_autoconfigure_sites_task.run(**first[0])
    lifecycle.deliver(*deferred[0])
    lifecycle.markers[1] = "new-url"
    result, _ = lifecycle.request(
        discovery_cycle_id="relink", activation_listing_ids=[1], activation_markers={"1": "new-url"}
    )
    assert result["reason"] == "activation_pending"
    lifecycle.deliver(*deferred[1])
    assert len(successors) == 1
    lifecycle.publish = lifecycle.deliver
    tasks.listing_capture_autoconfigure_sites_task.run(**successors[0])
    assert lifecycle.fetched == [1, 2, 1]
    poll = lifecycle.state()["poll"]
    assert poll["observed_ids"] == [1, 2] and poll["observed_markers"]["1"] == "new-url"
    assert poll["previous_destination_outcomes"] == {"1": "observed"}


def test_refusal_preserves_pending_activation_until_explicit_recovery(monkeypatch):
    lifecycle = Lifecycle(monkeypatch)
    lifecycle.outcomes[2] = "refused"
    successors = _successors(monkeypatch)
    _, first = lifecycle.request(discovery_cycle_id="initial")
    lifecycle.eligible.append(3)
    lifecycle.outcomes[3] = "unvisited"
    lifecycle.request(
        discovery_cycle_id="new", activation_listing_ids=[3], activation_markers={"3": "new"}
    )
    tasks.listing_capture_autoconfigure_sites_task.run(**first[0])
    assert successors == []
    assert lifecycle.state()["pending_operations"]
    assert lifecycle.health()["pending_activation_count"] == 1
    lifecycle.outcomes[2] = lifecycle.outcomes[3] = "observed"
    lifecycle.markers[3] = "new"
    recovered, sent = lifecycle.request()
    assert recovered["queued"]
    tasks.listing_capture_autoconfigure_sites_task.run(**sent[0])
    assert lifecycle.state()["poll"]["observed_ids"] == [1, 2, 3]
