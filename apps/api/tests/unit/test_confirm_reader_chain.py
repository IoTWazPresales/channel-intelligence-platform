"""Confirm queues reader setup, and an unconfigured site keeps a plain-language reason."""

from __future__ import annotations

from datetime import UTC, datetime

from app.services.listing_capture import autoconfig, autoconfig_schedule, discovery
from app.services.listing_capture.site_pause import MemorySitePauseStore, save_run_state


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
    assert len(queued) == 1
    assert queued[0]["countdown"] == 0
    assert queued[0]["kwargs"]["tenant_id"] == "default"
    assert queued[0]["kwargs"]["on_demand"] is True
    assert queued[0]["kwargs"]["customer_id"] == 18
    assert queued[0]["kwargs"]["site_key"] == "computermania-co-za"
    assert queued[0]["kwargs"]["attempt_id"]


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
            listings_due=51,
            discovery_reasons=["no_search_url"],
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
    assert (
        autoconfig._setup_reason_for(
            configured=False,
            listings_due=0,
            discovery_reasons=["seller_seed_invalid"],
            probes=[],
            proposed_listings=0,
            ran=True,
        )
        == "The saved seller could not be read"
    )


def test_capture_health_does_not_invent_a_reason_for_a_site_the_last_run_missed(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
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
    assert health["pair_setup"] == []


def test_pair_setup_keeps_each_customer_site_reason() -> None:
    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "computermania-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 18, "site_key": "computermania-co-za"}],
        [{"customer_id": 18, "sites": [{"site_key": "computermania-co-za", "reason": "site_paused"}]}],
        store,
    )
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "game-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 57, "site_key": "game-co-za"}],
        [{"customer_id": 57, "sites": [{"site_key": "game-co-za", "reason": "no_search_url"}]}],
        store,
    )
    pairs = autoconfig._load_pair_setup("default", store)
    assert pairs is not None
    mania = pairs["18:computermania-co-za"]
    game = pairs["57:game-co-za"]
    assert mania["setup_reason"] == "Site blocks automated checks"
    assert mania["next_action"] == "Wait until the pause ends, then set up the reader again."
    assert game["setup_reason"] == "No search page found"
    assert game["next_action"] == "Set up the reader again, or add listing URLs for this site."


def test_pair_setup_keeps_a_human_check_reason() -> None:
    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "game-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 57, "site_key": "game-co-za"}],
        [{"customer_id": 57, "sites": [{"site_key": "game-co-za", "reason": "bot_check"}]}],
        store,
    )
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "computermania-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 18, "site_key": "computermania-co-za"}],
        [{"customer_id": 18, "sites": [{"site_key": "computermania-co-za", "reason": "site_paused"}]}],
        store,
    )
    pairs = autoconfig._load_pair_setup("default", store)
    assert pairs is not None
    game = pairs["57:game-co-za"]
    mania = pairs["18:computermania-co-za"]
    assert game["setup_reason"] == "This site asks for a human check"
    assert game["next_action"] == (
        "CIP will not complete a human check. Set up the reader again after the site serves product pages."
    )
    assert mania["setup_reason"] == "Site blocks automated checks"


def test_scoped_run_keeps_the_untouched_site_reason() -> None:
    store = MemorySitePauseStore()
    save_run_state(
        autoconfig.run_state_key_autoconfigure("default"),
        {
            "tenant_id": "default",
            "sites": [
                {
                    "site_key": "computermania-co-za",
                    "configured": False,
                    "listings_due": 0,
                    "ran": True,
                    "discovery_reasons": ["site_paused"],
                    "setup_reason": "Site blocks automated checks",
                    "next_action": "Wait until the pause ends, then set up the reader again.",
                }
            ],
        },
        store=store,
    )
    merged = autoconfig._merge_site_run_summary(
        "default",
        [
            {
                "site_key": "computermania-co-za",
                "configured": False,
                "listings_due": 0,
                "ran": False,
                "setup_reason": "Reader setup has not run yet",
            },
            {
                "site_key": "game-co-za",
                "configured": False,
                "listings_due": 0,
                "ran": True,
                "discovery_reasons": ["no_search_url"],
                "setup_reason": "No search page found",
            },
        ],
        [{"tenant_id": "default", "customer_id": 57, "site_key": "game-co-za"}],
        [{"customer_id": 57, "sites": [{"site_key": "game-co-za", "reason": "no_search_url"}]}],
        store,
    )
    assert merged is not None
    by_key = {row["site_key"]: row for row in merged}
    assert by_key["computermania-co-za"]["setup_reason"] == "Site blocks automated checks"
    assert by_key["game-co-za"]["setup_reason"] == "No search page found"


def test_setup_endpoint_queues_one_known_pair(monkeypatch) -> None:
    monkeypatch.setattr("app.api.v1.endpoints.listing_capture.pending_activations", lambda *_a, **_k: [])
    from app.api.v1.endpoints import listing_capture as endpoint

    queued: list[dict[str, object]] = []

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def rollback(self) -> None:
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: "default")
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.site_keys_for_customer",
        lambda *_a, **_k: ["takealot"],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig_schedule.request_autoconfigure_after_confirm",
        lambda tenant_id, customer_id=None, site_key=None: queued.append(
            {"tenant_id": tenant_id, "customer_id": customer_id, "site_key": site_key}
        )
        or {"queued": True, "run_at": "2026-12-20T20:00:00+00:00"},
    )
    body = endpoint.post_setup_site(
        endpoint.SiteSetupBody(customer_id=20, site_key="Takealot"),
        user={"role": "steward", "tenant_id": "default"},
    )
    assert body["queued"] is True
    assert body["site_key"] == "takealot"
    assert queued == [{"tenant_id": "default", "customer_id": 20, "site_key": "takealot"}]


def test_failed_pair_read_does_not_wipe_other_sites() -> None:
    class _Flaky(MemorySitePauseStore):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False

        def get(self, marketplace: str):
            if self.fail:
                raise RuntimeError("store unavailable")
            return super().get(marketplace)

    store = _Flaky()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "computermania-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 18, "site_key": "computermania-co-za"}],
        [{"customer_id": 18, "sites": [{"site_key": "computermania-co-za", "reason": "site_paused"}]}],
        store,
    )
    store.fail = True
    saved = autoconfig._save_pair_setup(
        "default",
        [{"site_key": "game-co-za", "configured": False, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 57, "site_key": "game-co-za"}],
        [{"customer_id": 57, "sites": [{"site_key": "game-co-za", "reason": "no_search_url"}]}],
        store,
    )
    store.fail = False
    pairs = autoconfig._load_pair_setup("default", store)
    assert saved is False
    assert pairs is not None
    assert "18:computermania-co-za" in pairs
    assert "57:game-co-za" not in pairs


def test_setup_endpoint_refuses_a_site_the_customer_does_not_own(monkeypatch) -> None:
    from fastapi import HTTPException

    from app.api.v1.endpoints import listing_capture as endpoint

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def rollback(self) -> None:
            return None

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: "default")
    monkeypatch.setattr(
        "app.services.listing_capture.autoconfig.site_keys_for_customer",
        lambda *_a, **_k: ["takealot"],
    )
    try:
        endpoint.post_setup_site(
            endpoint.SiteSetupBody(customer_id=20, site_key="game-co-za"),
            user={"role": "steward", "tenant_id": "default"},
        )
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("expected 422")


def test_capture_health_returns_saved_pair_setup(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "takealot", "configured": False, "listings_due": 57, "probes": []}],
        [{"tenant_id": "default", "customer_id": 20, "site_key": "takealot"}],
        [{"customer_id": 20, "sites": [{"site_key": "takealot", "reason": "reader_not_configured"}]}],
        store,
    )
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(
        autoconfig,
        "_site_health",
        lambda *_a, **_k: [
            {
                "site_key": "takealot",
                "configured": True,
                "listings_due": 57,
                "skipped_not_configured": 0,
            }
        ],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id="default", run_store=store)
    assert health["pair_setup"][0]["customer_id"] == 20
    assert health["pair_setup"][0]["site_key"] == "takealot"
    assert health["pair_setup"][0]["configured"] is True
    assert health["sites"][0]["configured"] is True
    assert health["sites"][0]["setup_reason"] is None
    assert health["pair_setup"][0]["setup_reason"] is None
    assert health["pair_setup"][0]["next_action"] is None
    assert health["pair_setup_unavailable"] is False


def test_configured_pair_with_unconfirmed_pages_asks_to_confirm_links() -> None:
    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "incredible-co-za", "configured": True, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 12, "site_key": "incredible-co-za"}],
        [
            {
                "customer_id": 12,
                "sites": [
                    {
                        "site_key": "incredible-co-za",
                        "proposed_listings": 1,
                    }
                ],
            }
        ],
        store,
    )
    pairs = autoconfig._load_pair_setup("default", store)
    assert pairs is not None
    row = pairs["12:incredible-co-za"]
    assert row["setup_reason"] == "Product pages found. Confirm the links to start reading prices."
    assert row["next_action"] == "Confirm the product-page links to start reading prices."
    health_row = autoconfig._pair_health_row(row, [{"site_key": "incredible-co-za", "configured": True}])
    assert health_row["setup_reason"] == row["setup_reason"]
    assert health_row["next_action"] == row["next_action"]


def test_later_run_keeps_live_proposed_pages_for_confirm() -> None:
    class _Session:
        def execute(self, statement, _params=None):
            sql = str(statement)

            class _Result:
                def scalar(self_inner):
                    if "cst_listing_seed" in sql:
                        return 1
                    return 0

            return _Result()

    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "incredible-co-za", "configured": True, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 12, "site_key": "incredible-co-za"}],
        [
            {
                "customer_id": 12,
                "sites": [
                    {
                        "site_key": "incredible-co-za",
                        "reason": "not_found_on_site",
                        "proposed_listings": 0,
                    }
                ],
            }
        ],
        store,
        session=_Session(),
    )
    pairs = autoconfig._load_pair_setup("default", store)
    assert pairs is not None
    row = pairs["12:incredible-co-za"]
    assert row["proposed_listings"] == 1
    assert row["setup_reason"] == "Product pages found. Confirm the links to start reading prices."
    assert row["next_action"] == "Confirm the product-page links to start reading prices."


def test_capture_health_shows_live_proposed_pages_when_the_pair_count_was_cleared(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    class _Session:
        def execute(self, statement, _params=None):
            sql = str(statement)

            class _Result:
                def scalar(self_inner):
                    if "cst_listing_seed" in sql:
                        return 1
                    return 0

                def all(self_inner):
                    if "cst_listing_seed" in sql:
                        return [(12, "incredible-co-za", 1)]
                    return []

            return _Result()

        def scalars(self, _statement, _params=None):
            class _Result:
                def all(self_inner):
                    return []

            return _Result()

    store = MemorySitePauseStore()
    autoconfig._save_pair_setup(
        "default",
        [{"site_key": "incredible-co-za", "configured": True, "listings_due": 0, "probes": []}],
        [{"tenant_id": "default", "customer_id": 12, "site_key": "incredible-co-za"}],
        [
            {
                "customer_id": 12,
                "sites": [{"site_key": "incredible-co-za", "proposed_listings": 0}],
            }
        ],
        store,
    )
    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(
        autoconfig,
        "_site_health",
        lambda *_a, **_k: [
            {
                "site_key": "incredible-co-za",
                "configured": True,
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
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(_Session(), tenant_id="default", run_store=store)
    row = health["pair_setup"][0]
    assert row["proposed_listings"] == 1
    assert row["setup_reason"] == "Product pages found. Confirm the links to start reading prices."
    assert row["next_action"] == "Confirm the product-page links to start reading prices."


def test_capture_health_marks_pair_setup_unavailable_when_the_store_fails(monkeypatch) -> None:
    monkeypatch.setattr("app.services.listing_capture.activation.pending_activations", lambda *_a, **_k: [])
    class _Flaky(MemorySitePauseStore):
        def get(self, marketplace: str):
            raise RuntimeError("store unavailable")

    monkeypatch.setattr(autoconfig, "_configure_tenant", lambda *_a, **_k: [])
    monkeypatch.setattr(
        autoconfig,
        "_site_health",
        lambda *_a, **_k: [
            {
                "site_id": 1,
                "site_key": "takealot",
                "configured": False,
                "listings_due": 57,
                "skipped_not_configured": 57,
                "missing_fields": ["adapter_key"],
            }
        ],
    )
    monkeypatch.setattr(
        "app.services.listing_capture.coverage.customer_coverage",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(autoconfig, "_last_poll_run", lambda *_a, **_k: None)
    monkeypatch.setattr(autoconfig, "_last_autoconfigure_run", lambda *_a, **_k: None)
    health = autoconfig.capture_health(object(), tenant_id="default", run_store=_Flaky())
    assert health["pair_setup"] == []
    assert health["pair_setup_unavailable"] is True
