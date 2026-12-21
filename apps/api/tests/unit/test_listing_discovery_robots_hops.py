"""Discovery checks robots.txt on every redirect hop and never uses a refused pattern."""

from __future__ import annotations

from unittest.mock import MagicMock

from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_site import ListingSite
from app.services.listing_capture import discovery
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore

HOST = "https://shop.example.test"
TENANT = "unit-tenant"
SITE_KEY = "shop-example"
ROBOTS = "User-agent: *\nDisallow: /blocked\nDisallow: /search?\n"


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def _policy() -> FetchPolicy:
    clock = FakeClock()
    return FetchPolicy(
        store=MemorySitePauseStore(),
        clock=clock,
        sleep=clock.sleep,
        time_limit_seconds=600.0,
    )


def _site(**fields):
    return ListingSite(
        **{
            "id": 7,
            "tenant_id": TENANT,
            "site_key": SITE_KEY,
            "display_name": "Shop",
            "adapter_key": "html_page",
            "is_active": True,
            "first_party_seller": "Counter",
            "sellers": [],
            **fields,
        }
    )


def _mock(monkeypatch, row):
    session = MagicMock()
    session.scalar.return_value = None
    product = DimProduct(
        id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"
    )
    session.get.side_effect = lambda model, pid: product if pid == 1 else None
    customer = DimCustomer(id=11, tenant_id=TENANT, name="Counter")
    config = CustomerReportConfig(
        customer_id=11,
        reports_expected=True,
        feed_profile_json={
            "listing_seed": {
                "marketplace": row.site_key,
                "site": {"domain": "shop.example.test"},
            }
        },
    )
    monkeypatch.setattr(discovery, "_reporting_customers", lambda *args: [(config, customer)])
    monkeypatch.setattr(discovery, "_load_site", lambda *args: row)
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


def test_redirect_onto_a_disallowed_path_is_not_fetched() -> None:
    seen: list[str] = []

    def http(url: str):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if url.rstrip("/") == f"{HOST}/start":
            return 302, "", f"{HOST}/blocked"
        if url.rstrip("/") == f"{HOST}/blocked":
            raise AssertionError("fetched a robots-disallowed hop")
        return 404, ""

    token = discovery._ROBOTS.set({})
    blocked = discovery._ROBOTS_BLOCKED.set({"blocked": False})
    try:
        status, body = discovery._http(http, f"{HOST}/start")
    finally:
        discovery._ROBOTS.reset(token)
        discovery._ROBOTS_BLOCKED.reset(blocked)

    assert status == 0
    assert body == ""
    assert f"{HOST}/blocked" not in seen
    assert f"{HOST}/start" in seen


def test_stored_search_pattern_robots_refuse_is_not_used(monkeypatch) -> None:
    row = _site(search_url_pattern=f"{HOST}/search?q={{query}}")
    session = _mock(monkeypatch, row)
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "sitemap" in url:
            seen.append(url)
            return 404, ""
        raise AssertionError(f"requested {url}")

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_ROBOTS
    assert not any("/search?" in url for url in seen)
    assert any("sitemap" in url for url in seen)
    assert row.search_url_pattern == f"{HOST}/search?q={{query}}"


def test_discovered_search_pattern_robots_refuse_is_not_stored(monkeypatch) -> None:
    row = _site(search_url_pattern=None)
    session = _mock(monkeypatch, row)
    saved: list[dict] = []

    def capture_update(_session, _row, fields):
        saved.append(dict(fields))

    monkeypatch.setattr(discovery, "_safe_update", capture_update)
    origin = (
        '<form action="/search" method="get">'
        '<input type="search" name="q" />'
        "</form>"
    )

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if url.rstrip("/") == HOST or url == f"{HOST}/":
            return 200, origin
        if "sitemap" in url:
            return 404, ""
        raise AssertionError(f"requested {url}")

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_ROBOTS
    assert not any("search_url_pattern" in item for item in saved)


def test_refused_product_and_details_patterns_are_not_kept() -> None:
    def http(url: str):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        raise AssertionError(f"requested {url}")

    token = discovery._ROBOTS.set({})
    blocked = discovery._ROBOTS_BLOCKED.set({"blocked": False})
    try:
        kept = discovery._patterns_allowed(
            http,
            {
                "product_url_pattern": f"{HOST}/search?q={{page_id}}",
                "details_url_pattern": f"{HOST}/blocked/{{page_id}}",
                "page_id_pattern": "x",
            },
        )
        assert discovery._robots_were_blocked() is True
    finally:
        discovery._ROBOTS.reset(token)
        discovery._ROBOTS_BLOCKED.reset(blocked)

    assert "product_url_pattern" not in kept
    assert "details_url_pattern" not in kept
    assert kept["page_id_pattern"] == "x"


def test_spent_budget_on_robots_txt_is_not_reported_as_robots_block(monkeypatch) -> None:
    row = _site(search_url_pattern=f"{HOST}/search?q={{query}}", rate_limit_seconds=5)
    session = _mock(monkeypatch, row)
    clock = FakeClock()
    policy = FetchPolicy(
        store=MemorySitePauseStore(),
        clock=clock,
        sleep=clock.sleep,
        time_limit_seconds=3.0,
    )
    # A previous request on this site means the robots.txt hop must wait the spacing.
    # The wait is longer than the remaining budget, so robots.txt is never sent.
    policy.last_request_at[SITE_KEY] = clock.t

    def http(url: str, headers=None):
        raise AssertionError(f"requested {url}")

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=policy,
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_TIME_LIMIT
    assert site["fetch"]["stopped"] == "time_limit"


def test_empty_403_robots_answer_is_not_cached_as_allow_all() -> None:
    seen: list[str] = []

    def http(url: str):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 403, ""
        raise AssertionError(f"requested {url}")

    token = discovery._ROBOTS.set({})
    blocked = discovery._ROBOTS_BLOCKED.set({"blocked": False})
    try:
        status, body = discovery._http(http, f"{HOST}/start")
        cached = discovery._robots_cache().get("shop.example.test")
    finally:
        discovery._ROBOTS.reset(token)
        discovery._ROBOTS_BLOCKED.reset(blocked)

    assert status == 0
    assert body == ""
    assert f"{HOST}/start" not in seen
    assert cached is None


def test_robots_cache_does_not_survive_a_reset() -> None:
    def allow(_url: str):
        return 200, "User-agent: *\nAllow: /\n"

    def deny(_url: str):
        return 200, "User-agent: *\nDisallow: /\n"

    token = discovery._ROBOTS.set({})
    try:
        assert discovery._robots_for(allow, f"{HOST}/start").allowed(f"{HOST}/start")
    finally:
        discovery._ROBOTS.reset(token)

    token = discovery._ROBOTS.set({})
    try:
        assert not discovery._robots_for(deny, f"{HOST}/start").allowed(f"{HOST}/start")
    finally:
        discovery._ROBOTS.reset(token)


def test_sitemap_product_redirect_to_blocked_path_stays_robots_blocked(monkeypatch) -> None:
    row = _site(search_url_pattern=f"{HOST}/search?q={{query}}")
    session = _mock(monkeypatch, row)
    seen: list[str] = []
    robots = ROBOTS + "\nSitemap: https://shop.example.test/sitemap.xml\n"
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, robots
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.rstrip("/").endswith("/p/OTHER"):
            return 302, "", f"{HOST}/blocked"
        if url.rstrip("/").endswith("/blocked"):
            raise AssertionError("fetched a robots-disallowed hop")
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_ROBOTS
    assert not any(url.rstrip("/").endswith("/blocked") for url in seen)
    assert any(url.rstrip("/").endswith("/p/OTHER") for url in seen)


def test_readable_page_does_not_hide_a_product_redirect_onto_blocked(monkeypatch) -> None:
    row = _site(search_url_pattern=f"{HOST}/search?q={{query}}")
    session = _mock(monkeypatch, row)
    seen: list[str] = []
    robots = ROBOTS + "\nSitemap: https://shop.example.test/sitemap.xml\n"
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "<url><loc>https://shop.example.test/p/MAYBE</loc></url>"
        "</urlset>"
    )

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, robots
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.rstrip("/").endswith("/p/OTHER"):
            return 200, "<html><body>readable unmatched product page</body></html>"
        if url.rstrip("/").endswith("/p/MAYBE"):
            return 302, "", f"{HOST}/blocked"
        if url.rstrip("/").endswith("/blocked"):
            raise AssertionError("fetched a robots-disallowed hop")
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_ROBOTS
    assert not any(url.rstrip("/").endswith("/blocked") for url in seen)
    assert any(url.rstrip("/").endswith("/p/OTHER") for url in seen)
    assert any(url.rstrip("/").endswith("/p/MAYBE") for url in seen)
