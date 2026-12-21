"""A confirm runs one (customer, site) pair; a bulk run gives every pair a share."""

from __future__ import annotations

from unittest.mock import MagicMock

from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_site import ListingSite
from app.services.listing_capture import autoconfig, discovery
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore

TENANT = "unit-tenant"


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def _site(site_id: int, key: str, host: str) -> ListingSite:
    return ListingSite(
        id=site_id,
        tenant_id=TENANT,
        site_key=key,
        display_name=key,
        adapter_key="html_page",
        is_active=True,
        first_party_seller="Counter",
        search_url_pattern=f"https://{host}/search?q={{query}}",
        sellers=[],
        rate_limit_seconds=0,
    )


def _setup(monkeypatch, sites: dict[str, ListingSite], customers: list[tuple[int, str]]):
    session = MagicMock()
    session.scalar.return_value = None
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X")
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    pairs = []
    for customer_id, key in customers:
        customer = DimCustomer(id=customer_id, tenant_id=TENANT, name=f"C{customer_id}")
        config = CustomerReportConfig(
            customer_id=customer_id,
            reports_expected=True,
            feed_profile_json={"listing_seed": {"marketplace": key}},
        )
        pairs.append((config, customer))
    monkeypatch.setattr(discovery, "_reporting_customers", lambda *args: pairs)
    monkeypatch.setattr(discovery, "_load_site", lambda _s, _t, key: sites.get(key))
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1])
    monkeypatch.setattr(discovery, "_has_listing", lambda *args, **kwargs: False)
    monkeypatch.setattr(discovery, "_queue_exists", lambda *args, **kwargs: False)
    monkeypatch.setattr(discovery, "_proposed_seed", lambda *args, **kwargs: None)
    monkeypatch.setattr(discovery, "confirmed_link", lambda *args: None)
    monkeypatch.setattr(discovery, "_rejected_urls", lambda *args: set())
    monkeypatch.setattr(discovery, "remember_link", MagicMock())
    monkeypatch.setattr(discovery, "queue_case", MagicMock())
    monkeypatch.setattr(discovery, "_safe_update", MagicMock())
    return session


def test_confirm_scope_searches_only_the_named_pair(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
    }
    session = _setup(monkeypatch, sites, [(11, "alpha"), (12, "beta")])
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 200, "no matches"

    clock = FakeClock()
    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=FetchPolicy(
            store=MemorySitePauseStore(), clock=clock, sleep=clock.sleep, time_limit_seconds=600.0
        ),
        only_customer_id=12,
        only_site_key="beta",
    )
    assert [row["customer_id"] for row in report["customers"]] == [12]
    assert report["customers"][0]["sites"][0]["site_key"] == "beta"
    assert any("beta.example.test" in url for url in seen)
    assert not any("alpha.example.test" in url for url in seen)


def test_bulk_fair_share_lets_the_later_pair_search(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
    }
    session = _setup(monkeypatch, sites, [(11, "alpha"), (12, "beta")])
    clock = FakeClock()
    hosts: list[str] = []

    def http(url: str, headers=None):
        hosts.append(url.split("/")[2])
        clock.t += 8.0
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 200, "no matches"

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=FetchPolicy(
            store=MemorySitePauseStore(), clock=clock, sleep=clock.sleep, time_limit_seconds=20.0
        ),
    )
    assert "alpha.example.test" in hosts
    assert "beta.example.test" in hosts
    assert [row["customer_id"] for row in report["customers"]] == [11, 12]


def test_scoped_autoconfigure_passes_the_pair(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_discover(_session, **kwargs):
        seen["discover"] = kwargs
        return {"customers": []}

    def fake_configure(_session, tenant_id, **kwargs):
        seen["configure"] = {"tenant_id": tenant_id, **kwargs}
        return []

    monkeypatch.setattr(
        "app.services.listing_capture.observation.listing_live_fetch_enabled", lambda: True
    )
    monkeypatch.setattr(autoconfig, "_advisory_lock", lambda *_a: None)
    monkeypatch.setattr(autoconfig, "_site_run_summary", lambda *_a: [])
    monkeypatch.setattr(discovery, "discover_reporting_customers", fake_discover)
    monkeypatch.setattr(autoconfig, "_configure_tenant", fake_configure)
    monkeypatch.setattr(autoconfig, "save_run_state", lambda *a, **k: None)
    autoconfig.autoconfigure_sites(
        MagicMock(),
        tenant_id=TENANT,
        http_get=lambda url: (200, ""),
        run_store=MemorySitePauseStore(),
        customer_id=18,
        site_key="computermania-co-za",
    )
    assert seen["discover"]["only_customer_id"] == 18
    assert seen["discover"]["only_site_key"] == "computermania-co-za"
    assert seen["configure"]["only_customer_id"] == 18
    assert seen["configure"]["only_site_key"] == "computermania-co-za"


def test_steward_budget_still_gives_the_first_pair_a_search_floor(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
        "gamma": _site(9, "gamma", "gamma.example.test"),
    }
    for row in sites.values():
        row.rate_limit_seconds = 5
    session = _setup(
        monkeypatch, sites, [(11, "alpha"), (12, "beta"), (13, "gamma")]
    )
    monkeypatch.setattr(discovery, "_load_site", lambda _s, _t, key: sites.get(key))
    clock = FakeClock()
    policy = FetchPolicy(
        store=MemorySitePauseStore(), clock=clock, sleep=clock.sleep, time_limit_seconds=45.0
    )
    share = discovery._pair_share_seconds(
        policy,
        remaining_keys=["alpha", "beta", "gamma"],
        session=session,
        tenant_id=TENANT,
    )
    floor = discovery._pair_floor_seconds(session, TENANT, "alpha")
    assert floor == 20.0
    assert share >= floor


def _three_pair_run(monkeypatch, *, limit: float, run_store, seconds_per_request: float = 1.0):
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
        "gamma": _site(9, "gamma", "gamma.example.test"),
    }
    for row in sites.values():
        row.rate_limit_seconds = 5
    session = _setup(
        monkeypatch, sites, [(11, "alpha"), (12, "beta"), (13, "gamma")]
    )
    products = {
        pid: DimProduct(
            id=pid, tenant_id=TENANT, sku=f"sku-{pid}", name=f"MODEL{pid}X", model_name=f"MODEL{pid}X"
        )
        for pid in range(1, 26)
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: list(products))
    clock = FakeClock()
    hosts: list[str] = []

    def http(url: str, headers=None):
        hosts.append(url.split("/")[2])
        clock.t += seconds_per_request
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 200, "no matches"

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=run_store,
        fetch_policy=FetchPolicy(
            store=run_store, clock=clock, sleep=clock.sleep, time_limit_seconds=limit
        ),
    )
    return report, hosts, clock


def test_steward_budget_rotates_the_pair_that_missed_its_floor(monkeypatch) -> None:
    run_store = MemorySitePauseStore()
    _report, hosts, _clock = _three_pair_run(monkeypatch, limit=45.0, run_store=run_store)
    assert hosts[0] == "alpha.example.test"
    assert run_store.get(f"discovery:{TENANT}:rotation") == {
        "customer_id": 13,
        "site_key": "gamma",
    }
    report2, hosts2, _clock2 = _three_pair_run(monkeypatch, limit=45.0, run_store=run_store)
    assert hosts2[0] == "gamma.example.test"
    by_key = {
        site["site_key"]: site
        for row in report2["customers"]
        for site in row["sites"]
    }
    assert int((by_key["gamma"].get("fetch") or {}).get("requests") or 0) > 2
    assert run_store.get(f"discovery:{TENANT}:rotation") == {
        "customer_id": 12,
        "site_key": "beta",
    }


def test_pair_with_no_requests_becomes_the_next_start(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
    }
    session = _setup(monkeypatch, sites, [(11, "alpha"), (12, "beta")])
    clock = FakeClock()
    run_store = MemorySitePauseStore()

    def http(url: str, headers=None):
        clock.t += 12.0
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 200, "no matches"

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=run_store,
        fetch_policy=FetchPolicy(
            store=run_store, clock=clock, sleep=clock.sleep, time_limit_seconds=12.0
        ),
    )
    saved = run_store.get(f"discovery:{TENANT}:rotation")
    assert saved == {"customer_id": 12, "site_key": "beta"}


def test_slow_first_site_does_not_take_the_whole_budget_when_floors_fit(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
        "gamma": _site(9, "gamma", "gamma.example.test"),
    }
    sites["alpha"].rate_limit_seconds = 5
    sites["beta"].rate_limit_seconds = 5
    sites["gamma"].rate_limit_seconds = 5
    session = _setup(
        monkeypatch, sites, [(11, "alpha"), (12, "beta"), (13, "gamma")]
    )
    clock = FakeClock()
    policy = FetchPolicy(
        store=MemorySitePauseStore(), clock=clock, sleep=clock.sleep, time_limit_seconds=100.0
    )
    share = discovery._pair_share_seconds(
        policy,
        remaining_keys=["alpha", "beta", "gamma"],
        session=session,
        tenant_id=TENANT,
    )
    assert share < 100.0
    assert share >= 20.0


def test_steward_run_lets_every_pair_search(monkeypatch) -> None:
    run_store = MemorySitePauseStore()
    _report, hosts, clock = _three_pair_run(monkeypatch, limit=45.0, run_store=run_store)
    assert "alpha.example.test" in hosts
    assert "beta.example.test" in hosts
    assert "gamma.example.test" in hosts
    assert clock.t <= 45.0 + 1.0


def test_slow_first_pair_leaves_time_for_later_pairs(monkeypatch) -> None:
    run_store = MemorySitePauseStore()
    _report, hosts, _clock = _three_pair_run(
        monkeypatch, limit=100.0, run_store=run_store, seconds_per_request=2.0
    )
    first_alpha = hosts.index("alpha.example.test")
    later = [host for host in hosts[first_alpha + 1 :] if host != "alpha.example.test"]
    assert "beta.example.test" in later
    assert "gamma.example.test" in later
    alpha_requests = hosts.count("alpha.example.test")
    assert alpha_requests < len(hosts)


def test_confirm_endpoint_dispatches_only_the_confirmed_pair(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[dict[str, object]] = []

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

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
        lambda tenant_id, customer_id=None, site_key=None, **_kwargs: dispatched.append(
            {"tenant_id": tenant_id, "customer_id": customer_id, "site_key": site_key}
        )
        or {"queued": True, "run_at": "2026-12-21T10:00:00+00:00", "status": "queued"},
    )
    body = endpoint.post_site_candidate(
        9, endpoint.CandidateDecisionBody(action="confirm"), user={"role": "steward"}
    )
    assert body["id"] == 9
    assert body["status"] == "confirmed"
    assert body["site_created"] is True
    assert body["setup"]["queued"] is True
    assert dispatched == [
        {
            "tenant_id": TENANT,
            "customer_id": 18,
            "site_key": "computermania-co-za",
        }
    ]


def test_apply_endpoint_dispatches_each_confirmed_pair(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_discovery as endpoint

    dispatched: list[dict[str, object]] = []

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

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "tenant_id_from_user", lambda _user: TENANT)
    monkeypatch.setattr(endpoint, "get_plan_store", lambda: object())
    from app.services.listing_capture.site_pause import MemorySitePauseStore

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
    monkeypatch.setattr(
        endpoint,
        "dispatch_autoconfigure",
        lambda tenant_id, customer_id=None, site_key=None, **_kwargs: dispatched.append(
            {"tenant_id": tenant_id, "customer_id": customer_id, "site_key": site_key}
        )
        or {"queued": True, "run_at": "2026-12-21T10:00:00+00:00", "status": "queued"},
    )
    endpoint.post_apply("preview-1", user={"role": "steward"})
    assert dispatched == [
        {"tenant_id": TENANT, "customer_id": 18, "site_key": "computermania-co-za"},
        {"tenant_id": TENANT, "customer_id": 57, "site_key": "game-co-za"},
    ]


def test_bulk_probe_gives_the_later_pair_a_share(monkeypatch) -> None:
    sites = {
        "alpha": _site(7, "alpha", "alpha.example.test"),
        "beta": _site(8, "beta", "beta.example.test"),
        "gamma": _site(9, "gamma", "gamma.example.test"),
    }
    for row in sites.values():
        row.rate_limit_seconds = 5
    customers = []
    for customer_id, key in ((11, "alpha"), (12, "beta"), (13, "gamma")):
        customers.append(
            (
                CustomerReportConfig(
                    customer_id=customer_id,
                    reports_expected=True,
                    feed_profile_json={"listing_seed": {"marketplace": key}},
                ),
                DimCustomer(id=customer_id, tenant_id=TENANT, name=f"C{customer_id}"),
            )
        )
    clock = FakeClock()
    seen: list[tuple[str, float | None]] = []

    def fake_site(_session, *, customer, site_key, policy=None, **_kwargs):
        limit = None if policy is None else float(policy.time_limit_seconds)
        seen.append((site_key, limit))
        if policy is not None:
            clock.t += min(float(policy.time_limit_seconds), 20.0)
        return {
            "customer_id": int(customer.id),
            "tenant_id": TENANT,
            "site_key": site_key,
            "outcome": "needs_pattern",
            "reason": "needs_details_pattern",
            "reasons": ["needs_details_pattern"],
            "probe": {"reason": "time_limit", "corroborated": False},
        }

    session = MagicMock()
    monkeypatch.setattr(
        "app.services.listing_capture.observation.listing_live_fetch_enabled", lambda: True
    )
    monkeypatch.setattr(autoconfig, "_advisory_lock", lambda *_a: None)
    monkeypatch.setattr(autoconfig, "_site_run_summary", lambda *_a: [])
    monkeypatch.setattr(autoconfig, "_reporting_customers", lambda *_a: customers)
    monkeypatch.setattr(autoconfig, "_site_keys", lambda *_a, **_k: [_k["seed"]["marketplace"]])
    monkeypatch.setattr(autoconfig, "_configure_site", fake_site)
    monkeypatch.setattr(discovery, "discover_reporting_customers", lambda *_a, **_k: {"customers": []})
    monkeypatch.setattr(discovery, "_load_site", lambda _s, _t, key: sites.get(key))
    monkeypatch.setattr(
        discovery,
        "default_fetch_policy",
        lambda: FetchPolicy(
            store=MemorySitePauseStore(), clock=clock, sleep=clock.sleep, time_limit_seconds=45.0
        ),
    )
    run_store = MemorySitePauseStore()
    autoconfig.autoconfigure_sites(
        session,
        tenant_id=TENANT,
        http_get=lambda url: (200, ""),
        run_store=run_store,
        time_limit_seconds=45.0,
    )
    limits = {key: limit for key, limit in seen}
    assert limits["alpha"] is not None and limits["alpha"] >= 20.0
    assert limits["beta"] is not None and limits["beta"] > 0
    assert limits["gamma"] is not None
    assert run_store.get(f"autoconfig:{TENANT}:probe-rotation") == {
        "customer_id": 13,
        "site_key": "gamma",
    }
