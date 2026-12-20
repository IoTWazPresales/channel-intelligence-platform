"""Confirm queues reader setup, and an unconfigured site keeps a plain-language reason."""

from __future__ import annotations

from datetime import UTC, datetime

from app.services.listing_capture import autoconfig, autoconfig_schedule, discovery
from app.services.listing_capture.site_pause import MemorySitePauseStore


def test_unset_confirm_wait_queues_the_on_demand_run() -> None:
    queued: list[dict] = []

    def enqueue(*, kwargs, countdown=None):
        queued.append({"kwargs": kwargs, "countdown": countdown})

    store = MemorySitePauseStore()
    out = autoconfig_schedule.request_autoconfigure_after_confirm(
        "default",
        customer_id=18,
        site_key="computermania-co-za",
        enqueue=enqueue,
        store=store,
        now=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
        coalesce_seconds=0,
    )
    assert out["queued"] is True
    assert queued == [
        {
            "kwargs": {
                "tenant_id": "default",
                "on_demand": True,
                "customer_id": 18,
                "site_key": "computermania-co-za",
            },
            "countdown": 0,
        }
    ]


def test_missing_confirm_wait_reads_as_start_at_once(monkeypatch) -> None:
    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.tenant_settings.get_setting",
        lambda _session, _tenant, _key: None,
    )
    assert autoconfig_schedule.coalesce_seconds_for("default") == 0


def test_saved_confirm_wait_is_kept(monkeypatch) -> None:
    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr("app.db.session_sync.SessionLocal", lambda: _Session())
    monkeypatch.setattr(
        "app.services.tenant_settings.get_setting",
        lambda _session, _tenant, _key: 90,
    )
    assert autoconfig_schedule.coalesce_seconds_for("default") == 90


def test_scheduled_timing_still_needs_both_saved_waits(monkeypatch) -> None:
    def missing(_session, _tenant, key):
        if key == "discovery.scheduled_run_debounce_hours":
            return 20
        return None

    monkeypatch.setattr("app.services.tenant_settings.get_setting", missing)
    assert autoconfig_schedule._timing(object(), "default") is None


def test_confirmed_domain_becomes_the_search_origin(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "_confirmed_domain", lambda *_a, **_k: "game.co.za")
    seed = discovery._seed_with_confirmed_domain(
        object(),
        tenant_id="default",
        customer_id=57,
        site_key="game-co-za",
        seed={},
    )
    assert seed["site"]["domain"] == "game.co.za"
    assert discovery._origin_text(discovery._seed_origin(seed)) == "https://game.co.za"


def test_seed_origin_is_left_alone_when_the_seed_already_names_one(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "_confirmed_domain", lambda *_a, **_k: "game.co.za")
    seed = {"site": {"domain": "shop.example.test"}}
    out = discovery._seed_with_confirmed_domain(
        object(),
        tenant_id="default",
        customer_id=57,
        site_key="game-co-za",
        seed=seed,
    )
    assert out is seed


def test_setup_reason_names_the_step_that_stopped() -> None:
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=[],
            probes=[],
            proposed_listings=0,
            ran=False,
        )
        == "Reader setup has not run yet"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["no_search_url"],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        == "No search page found"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["not_found_on_site"],
            probes=[],
            proposed_listings=3,
            ran=True,
        )
        == "Product pages found. Confirm the links to start reading prices."
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=51,
            discovery_reasons=["not_found_on_site"],
            probes=[{"reason": "no_listing_with_product_and_url"}],
            proposed_listings=0,
            ran=True,
        )
        == "Listings are not linked to products"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=57,
            discovery_reasons=["reader_not_configured"],
            probes=[{"reason": "no_barcode_or_model_match"}],
            proposed_listings=0,
            ran=True,
        )
        == "Page did not match the product"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["site_paused"],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        == "Site blocks automated checks"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["capture_incomplete"],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        == "Page read but no price"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["robots_blocked"],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        == "robots.txt blocks this path"
    )
    assert (
        autoconfig._setup_reason_for(
            configured=True,
            listings_due=4,
            discovery_reasons=[],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        is None
    )


def test_capture_health_does_not_invent_a_reason_for_a_site_the_last_run_missed(monkeypatch) -> None:
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(
        autoconfig,
        "_site_health",
        lambda *_a, **_k: [
            {
                "site_key": "game-co-za",
                "configured": False,
                "listings_due": 0,
                "skipped_not_configured": 0,
            }
        ],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(
        autoconfig,
        "_last_autoconfigure_run",
        lambda *_a, **_k: {"sites": [{"site_key": "evetech", "probes": []}]},
    )
    health = autoconfig.capture_health(object(), tenant_id="default", run_store=object())
    assert health["sites"][0]["setup_reason"] == "Reader setup has not run yet"
