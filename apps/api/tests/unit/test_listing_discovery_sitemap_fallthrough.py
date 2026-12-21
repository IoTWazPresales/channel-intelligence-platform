"""Blocked search falls through to sitemaps; gzip and DOCTYPE sitemaps still parse."""

from __future__ import annotations

import gzip
from unittest.mock import MagicMock

from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_site import ListingSite
from app.services.listing_capture import discovery
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore
from app.services.listing_capture.web_discovery.polite import decode_http_body
from app.services.listing_capture.web_discovery.sitemaps import sitemap_page_urls

HOST = "https://shop.example.test"
TENANT = "unit-tenant"
SITE_KEY = "shop-example"
ROBOTS = (
    "User-agent: *\n"
    "Disallow: /search?\n"
    "Sitemap: https://shop.example.test/sitemap-a.xml\n"
    "Sitemap: https://shop.example.test/sitemap-b.xml\n"
    "Sitemap: https://shop.example.test/sitemap-c.xml\n"
)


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
            "adapter_key": None,
            "is_active": True,
            "first_party_seller": "Counter",
            "sellers": [],
            "search_url_pattern": f"{HOST}/search?q={{query}}",
            **fields,
        }
    )


def _page() -> str:
    return (
        '<script type="application/ld+json">'
        '{"model":"MODEL1X","offers":{"priceCurrency":"ZAR","price":199,'
        '"availability":"https://schema.org/InStock","seller":{"name":"Counter"}}}'
        "</script>"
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
    monkeypatch.setattr(discovery, "_store_proposal", lambda *args, **kwargs: True)
    return session


def test_robots_blocked_search_falls_through_to_sitemap(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    seen: list[str] = []
    sitemap = (
        "<urlset><url><loc>https://shop.example.test/p/MODEL1X</loc></url></urlset>"
    )

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if url.endswith("/sitemap-c.xml"):
            return 200, sitemap
        if "sitemap" in url:
            return 200, "<urlset></urlset>"
        if url.endswith("/p/MODEL1X"):
            return 200, _page()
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
    assert site.get("proposed_listings") == 1
    assert not any("/search?" in url for url in seen)
    assert any(url.endswith("/sitemap-c.xml") for url in seen)
    assert any(url.endswith("/p/MODEL1X") for url in seen)


def test_gzip_body_is_decoded() -> None:
    raw = gzip.compress(b"<urlset><url><loc>https://shop.example.test/p/A</loc></url></urlset>")
    text = decode_http_body(raw)
    assert "<urlset>" in text
    assert "https://shop.example.test/p/A" in text


def test_corrupt_gzip_body_is_empty() -> None:
    assert decode_http_body(b"\x1f\x8bnot-a-gzip-stream") == ""


def test_truncated_gzip_body_is_empty() -> None:
    raw = gzip.compress(b"<urlset><url><loc>https://shop.example.test/p/A</loc></url></urlset>")
    assert decode_http_body(raw[:-4]) == ""


def test_oversized_gzip_body_is_capped() -> None:
    from app.services.listing_capture.web_discovery.polite import MAX_BODY_BYTES

    raw = gzip.compress(b"A" * (MAX_BODY_BYTES + 50))
    text = decode_http_body(raw)
    assert len(text) == MAX_BODY_BYTES
    assert text == "A" * MAX_BODY_BYTES


def test_discovered_robots_search_is_not_stored_and_sitemap_is_tried(monkeypatch) -> None:
    row = _site(search_url_pattern=None)
    session = _mock(monkeypatch, row)
    saved: list[dict] = []
    seen: list[str] = []

    def capture_update(_session, _row, fields):
        saved.append(dict(fields))

    monkeypatch.setattr(discovery, "_safe_update", capture_update)
    origin = (
        '<form action="/search" method="get">'
        '<input type="search" name="q" />'
        "</form>"
    )
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if url.rstrip("/") == HOST or url == f"{HOST}/":
            return 200, origin
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_NOT_FOUND
    assert not any("search_url_pattern" in item for item in saved)
    assert any("sitemap" in url for url in seen)
    assert not any("/search?" in url for url in seen)


def test_unclosed_doctype_spam_does_not_stall_the_parser() -> None:
    import time

    body = "<!DOCTYPE" * 4000 + "<urlset><url><loc>https://shop.example.test/p/A</loc></url></urlset>"

    def fetch(url: str) -> tuple[int, str]:
        return 200, body

    started = time.perf_counter()
    pages = sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2)
    assert time.perf_counter() - started < 1.0
    assert pages == []


def test_sitemap_with_doctype_still_yields_pages() -> None:
    body = (
        '<!DOCTYPE urlset SYSTEM "http://www.sitemaps.org/schemas/sitemap/0.9/sitemap.xsd">'
        "<urlset><url><loc>https://shop.example.test/p/A</loc></url></urlset>"
    )

    def fetch(url: str) -> tuple[int, str]:
        return 200, body

    assert sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2) == [
        "https://shop.example.test/p/A"
    ]


def test_truncated_sitemap_is_ignored() -> None:
    def fetch(url: str) -> tuple[int, str]:
        return 200, "<urlset><url><loc>https://shop.example.test/p/A</loc></url>"

    assert sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2) == []


def test_short_token_does_not_select_a_sitemap_url() -> None:
    locs = [
        "https://shop.example.test/help/AB-guide",
        "https://shop.example.test/p/ABCD",
    ]
    token = discovery._ROBOTS.set({})
    try:
        chosen = discovery._sitemap_urls(
            HOST,
            ["AB"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, "<urlset>" + "".join(f"<url><loc>{item}</loc></url>" for item in locs) + "</urlset>")
            if "sitemap" in url
            else (404, ""),
        )
    finally:
        discovery._ROBOTS.reset(token)
    assert "https://shop.example.test/help/AB-guide" not in chosen
    assert "https://shop.example.test/p/ABCD" in chosen


def test_family_model_is_not_a_prefix_match_inside_a_longer_code() -> None:
    assert discovery._token_in_url(
        "X1504VA",
        "https://shop.example.test/asus-x1504va-i58512bl0w/p/1",
    )
    assert not discovery._token_in_url(
        "X1504VA",
        "https://shop.example.test/asus-x1504vap-i58512s0w/p/1",
    )
    assert discovery._token_in_url(
        "E1504TA-N82B0W",
        "https://shop.example.test/asus-e1504ta-n82b0w-notebook/p/1",
    )
    product = DimProduct(
        id=1,
        tenant_id=TENANT,
        sku="sku-1",
        name="E1504TA-N82B0W",
        model_name="E1504TA",
        sales_model_name="E1504TA-N82B0W",
        part_number="90NB1542-M007D0",
        ean="4711636287296",
    )
    tokens = discovery._sitemap_hit_tokens(product)
    assert "E1504TA-N82B0W" in tokens
    assert "E1504TA" not in tokens
    assert "4711636287296" in tokens


def test_uncorroborated_sitemap_page_is_not_found(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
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
    assert site["reason"] == discovery.REASON_NOT_FOUND
    assert site.get("proposed_listings") == 0


def test_rss_sitemap_is_not_rejected_as_truncated() -> None:
    body = (
        '<?xml version="1.0"?>'
        '<rss version="2.0"><channel>'
        "<title>Shop</title><description>Pages</description>"
        "<item><title>A</title><link>https://shop.example.test/p/A</link></item>"
        "</channel></rss>"
    )

    def fetch(url: str) -> tuple[int, str]:
        return 200, body

    pages = sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2)
    assert "https://shop.example.test/p/A" in pages


def test_doctype_internal_subset_still_yields_pages() -> None:
    body = (
        "<!DOCTYPE urlset [<!ENTITY x \"y\">]>"
        "<urlset><url><loc>https://shop.example.test/p/A</loc></url></urlset>"
    )

    def fetch(url: str) -> tuple[int, str]:
        return 200, body

    assert sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2) == [
        "https://shop.example.test/p/A"
    ]


def test_sitemap_corroboration_stops_at_eight_urls() -> None:
    locs = [f"https://shop.example.test/p/ITEM{i:02d}" for i in range(12)]
    token = discovery._ROBOTS.set({})
    try:
        chosen = discovery._sitemap_urls(
            HOST,
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, "<urlset>" + "".join(f"<url><loc>{item}</loc></url>" for item in locs) + "</urlset>")
            if "sitemap" in url
            else (404, ""),
        )
    finally:
        discovery._ROBOTS.reset(token)
    assert len(chosen) == 8
    assert chosen == locs[:8]


def test_fallback_sitemap_pages_do_not_open_review_cases(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        return 404, ""

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    discovery.queue_case.assert_not_called()


def test_fallback_sitemap_pages_are_fetched_once_for_later_products(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2])
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"
    page_fetches = {"n": 0}

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            page_fetches["n"] += 1
            return 200, "<html>no identity</html>"
        return 404, ""

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert page_fetches["n"] == 1


def test_sitemap_document_fetches_stop_at_the_run_cap() -> None:
    seeds = "\n".join(
        f"Sitemap: https://shop.example.test/s{i}.xml" for i in range(40)
    )
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.endswith("/robots.txt"):
            return 200, f"User-agent: *\nAllow: /\n{seeds}\n"
        if "sitemap" in url or "/s" in url:
            return 200, "<urlset></urlset>"
        return 404, ""

    token = discovery._ROBOTS.set({})
    try:
        discovery._sitemap_urls(HOST, ["MODEL1X"], http)
    finally:
        discovery._ROBOTS.reset(token)
    sitemap_fetches = [url for url in seen if not url.endswith("/robots.txt")]
    assert len(sitemap_fetches) == discovery._SITEMAP_DOC_CAP


def test_short_token_in_fallback_url_does_not_open_review(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    product = DimProduct(
        id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X", ean="123"
    )
    session.get.side_effect = lambda model, pid: product if pid == 1 else None
    sitemap = "<urlset><url><loc>https://shop.example.test/p/item-123-box</loc></url></urlset>"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/item-123-box"):
            return 200, "<html>no identity</html>"
        return 404, ""

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    discovery.queue_case.assert_not_called()


def test_robots_refusal_is_not_cached_across_requests() -> None:
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nDisallow: /secret\n"
        return 200, "ok"

    token = discovery._ROBOTS.set({})
    blocked = discovery._ROBOTS_BLOCKED.set({"blocked": False})
    try:
        first = discovery._http(http, f"{HOST}/secret")
        discovery._ROBOTS_BLOCKED.get()["blocked"] = False
        second = discovery._http(http, f"{HOST}/secret")
        blocked_after = discovery._robots_were_blocked()
    finally:
        discovery._ROBOTS_BLOCKED.reset(blocked)
        discovery._ROBOTS.reset(token)
    assert first == (0, "")
    assert second == (0, "")
    assert seen.count(f"{HOST}/secret") == 0
    assert blocked_after is True


def test_plain_text_sitemap_counts_as_read() -> None:
    assert discovery._sitemap_body_complete(
        "https://shop.example.test/p/A\nhttps://shop.example.test/p/B\n"
    )


def test_truncated_rss_sitemap_is_ignored() -> None:
    def fetch(url: str) -> tuple[int, str]:
        return 200, "<rss version=\"2.0\"><channel><item><link>https://shop.example.test/p/A</link>"

    assert sitemap_page_urls(["https://shop.example.test/sitemap.xml"], fetch, max_children=2) == []


def test_sitemap_page_cache_survives_search_traffic(monkeypatch) -> None:
    row = _site(search_url_pattern=f"{HOST}/search?q={{query}}")
    session = _mock(monkeypatch, row)
    products = {
        pid: DimProduct(
            id=pid, tenant_id=TENANT, sku=f"sku-{pid}", name=f"MODEL{pid}X", model_name=f"MODEL{pid}X"
        )
        for pid in range(1, 70)
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: list(products))
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"
    page_fetches = {"n": 0}

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        if "/search?" in url:
            return 200, "<html>no matches</html>"
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            page_fetches["n"] += 1
            return 200, "<html>no identity</html>"
        return 404, ""

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        product_limit=69,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert page_fetches["n"] == 1


def test_two_corroborated_sitemap_pages_are_ambiguous(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/MODEL1X-a</loc></url>"
        "<url><loc>https://shop.example.test/p/MODEL1X-b</loc></url>"
        "</urlset>"
    )

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if "/p/MODEL1X-" in url:
            return 200, _page()
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    site = report["customers"][0]["sites"][0]
    assert site["reason"] == discovery.REASON_AMBIGUOUS
    discovery.queue_case.assert_called()


def test_urlset_close_tag_with_space_counts_as_read() -> None:
    assert discovery._sitemap_body_complete("<urlset></urlset >")


def test_blocked_search_time_limit_during_sitemap_rewinds_cursor(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2])
    store = MemorySitePauseStore()
    clock = FakeClock()
    policy = FetchPolicy(
        store=MemorySitePauseStore(),
        clock=clock,
        sleep=clock.sleep,
        time_limit_seconds=6.0,
    )

    def http(url: str, headers=None):
        clock.t += 4.0
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, "<urlset></urlset>"
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=True,
        run_store=store,
        fetch_policy=policy,
    )
    site = report["customers"][0]["sites"][0]
    cursor = store.get(f"discovery:{TENANT}:11:7") or {}
    assert (site.get("fetch") or {}).get("stopped") == "time_limit"
    assert int(cursor.get("after_product_id") or 0) == 0


def test_blocked_stored_search_still_finds_sitemap_origin(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    config = CustomerReportConfig(
        customer_id=11,
        reports_expected=True,
        feed_profile_json={"listing_seed": {"marketplace": row.site_key}},
    )
    customer = DimCustomer(id=11, tenant_id=TENANT, name="Counter")
    monkeypatch.setattr(discovery, "_reporting_customers", lambda *args: [(config, customer)])
    seen: list[str] = []
    sitemap = "<urlset><url><loc>https://shop.example.test/p/MODEL1X</loc></url></urlset>"

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/MODEL1X"):
            return 200, _page()
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert report["customers"][0]["sites"][0].get("proposed_listings") == 1
    assert any("sitemap" in url for url in seen)


def test_fallback_window_rotates_by_product_id() -> None:
    locs = [f"https://shop.example.test/p/ITEM{i:02d}" for i in range(12)]
    token = discovery._ROBOTS.set({})
    try:
        first = discovery._sitemap_urls(
            HOST,
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, "<urlset>" + "".join(f"<url><loc>{item}</loc></url>" for item in locs) + "</urlset>")
            if "sitemap" in url
            else (404, ""),
            product_id=1,
        )
        second = discovery._sitemap_urls(
            HOST,
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, "<urlset>" + "".join(f"<url><loc>{item}</loc></url>" for item in locs) + "</urlset>")
            if "sitemap" in url
            else (404, ""),
            product_id=2,
        )
    finally:
        discovery._ROBOTS.reset(token)
    assert first != second
    assert first[0] == locs[1]
    assert second[0] == locs[2]


def test_truncated_plain_text_sitemap_is_not_read() -> None:
    from app.services.listing_capture.web_discovery.sitemaps import MAX_SITEMAP_CHARS

    line = "https://shop.example.test/p/A\n"
    body = (line * ((MAX_SITEMAP_CHARS // len(line)) + 2))[:MAX_SITEMAP_CHARS]
    assert discovery._sitemap_body_complete(body) is False


def test_www_sitemap_loc_matches_apex_origin() -> None:
    sitemap = (
        "<urlset><url><loc>https://www.shop.example.test/p/model1x-notebook</loc></url></urlset>"
    )
    token = discovery._ROBOTS.set({})
    cache = discovery._SITEMAP_CACHE.set({})
    try:
        found = discovery._sitemap_urls(
            "https://shop.example.test",
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\nSitemap: https://www.shop.example.test/sitemap.xml\n")
            if url.endswith("/robots.txt")
            else (200, sitemap)
            if "sitemap" in url
            else (404, ""),
        )
    finally:
        discovery._SITEMAP_CACHE.reset(cache)
        discovery._ROBOTS.reset(token)
    assert found == ["https://www.shop.example.test/p/model1x-notebook"]


def test_sitemap_token_match_ignores_case() -> None:
    sitemap = "<urlset><url><loc>https://shop.example.test/asus-mb169ck-monitor</loc></url></urlset>"
    token = discovery._ROBOTS.set({})
    cache = discovery._SITEMAP_CACHE.set({})
    try:
        found = discovery._sitemap_urls(
            HOST,
            ["MB169CK"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, sitemap)
            if "sitemap" in url
            else (404, ""),
        )
    finally:
        discovery._SITEMAP_CACHE.reset(cache)
        discovery._ROBOTS.reset(token)
    assert found == ["https://shop.example.test/asus-mb169ck-monitor"]


def test_product_sitemap_seed_is_fetched_before_browse_sitemaps() -> None:
    robots = (
        "User-agent: *\nAllow: /\n"
        "Sitemap: https://shop.example.test/sitemap-browse-a.xml\n"
        "Sitemap: https://shop.example.test/sitemap-browse-b.xml\n"
        "Sitemap: https://shop.example.test/sitemap-product.xml\n"
    )
    product = "<urlset><url><loc>https://shop.example.test/p/MODEL1X</loc></url></urlset>"
    browse = "<urlset><url><loc>https://shop.example.test/browse/a</loc></url></urlset>"
    seen: list[str] = []

    def http(url: str) -> tuple[int, str]:
        seen.append(url)
        if url.endswith("/robots.txt"):
            return 200, robots
        if url.endswith("sitemap-product.xml"):
            return 200, product
        if "sitemap" in url:
            return 200, browse
        return 404, ""

    token = discovery._ROBOTS.set({})
    cache = discovery._SITEMAP_CACHE.set({})
    try:
        found = discovery._sitemap_urls(HOST, ["MODEL1X"], http)
    finally:
        discovery._SITEMAP_CACHE.reset(cache)
        discovery._ROBOTS.reset(token)
    sitemap_fetches = [url for url in seen if "sitemap" in url]
    assert sitemap_fetches[0].endswith("sitemap-product.xml")
    assert found[0] == "https://shop.example.test/p/MODEL1X"


def test_category_products_path_is_not_a_product_page() -> None:
    assert discovery._product_like_url("https://shop.example.test/products/blue-widget", None)
    assert not discovery._product_like_url(
        "https://shop.example.test/products/office-appliances/kettles", None
    )
    assert discovery._product_like_url("https://shop.example.test/p/123", None)
    assert discovery._product_like_url("https://shop.example.test/asus-mb169ck-monitor", None)


def test_token_hit_does_not_add_fallback_sitemap_pages() -> None:
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/MODEL1X</loc></url>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "</urlset>"
    )
    token = discovery._ROBOTS.set({})
    cache = discovery._SITEMAP_CACHE.set({})
    try:
        found = discovery._sitemap_urls(
            HOST,
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, sitemap)
            if "sitemap" in url
            else (404, ""),
        )
    finally:
        discovery._SITEMAP_CACHE.reset(cache)
        discovery._ROBOTS.reset(token)
    assert found == ["https://shop.example.test/p/MODEL1X"]


def test_later_sitemap_token_hit_skips_fallback_after_sitemap_is_read(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
        3: DimProduct(id=3, tenant_id=TENANT, sku="sku-3", name="MODEL3X", model_name="MODEL3X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2, 3])
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "<url><loc>https://shop.example.test/p/MODEL3X</loc></url>"
        "</urlset>"
    )
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        if url.endswith("/p/MODEL3X"):
            return 200, (
                '<script type="application/ld+json">'
                '{"model":"MODEL3X","offers":{"priceCurrency":"ZAR","price":199,'
                '"availability":"https://schema.org/InStock","seller":{"name":"Counter"}}}'
                "</script>"
            )
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert report["customers"][0]["sites"][0].get("proposed_listings") == 1
    assert any(url.endswith("/p/MODEL3X") for url in seen)
    # Product 1 may read the fallback page once. Product 2 must not, because
    # product 3 still has a sitemap token hit waiting.
    assert seen.count("https://shop.example.test/p/OTHER") == 1


def test_already_proposed_token_hit_does_not_block_fallback(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
        3: DimProduct(id=3, tenant_id=TENANT, sku="sku-3", name="MODEL3X", model_name="MODEL3X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2, 3])

    class Proposed:
        raw_json = {"url": "https://shop.example.test/p/MODEL3X"}

    monkeypatch.setattr(
        discovery,
        "_proposed_seed",
        lambda *args, **kwargs: Proposed() if kwargs.get("product_id") == 3 else None,
    )
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "<url><loc>https://shop.example.test/p/MODEL3X</loc></url>"
        "</urlset>"
    )
    fallback_calls: list[tuple[int | None, bool]] = []
    real_sitemap_urls = discovery._sitemap_urls

    def sitemap_urls(*args, **kwargs):
        fallback_calls.append((kwargs.get("product_id"), bool(kwargs.get("allow_fallback", True))))
        return real_sitemap_urls(*args, **kwargs)

    monkeypatch.setattr(discovery, "_sitemap_urls", sitemap_urls)

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        if url.endswith("/p/MODEL3X"):
            return 200, (
                '<script type="application/ld+json">'
                '{"model":"MODEL3X","offers":{"priceCurrency":"ZAR","price":199,'
                '"availability":"https://schema.org/InStock","seller":{"name":"Counter"}}}'
                "</script>"
            )
        return 404, ""

    discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    # Product 3 is already proposed, so product 2 may still use sitemap fallback.
    assert (2, True) in fallback_calls


def test_cached_sitemap_page_can_propose_another_product(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2])
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "<url><loc>https://shop.example.test/p/PAGE2</loc></url>"
        "</urlset>"
    )
    seen: list[str] = []

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        if url.endswith("/p/PAGE2"):
            return 200, (
                '<script type="application/ld+json">'
                '{"model":"MODEL2X","offers":{"priceCurrency":"ZAR","price":249,'
                '"availability":"https://schema.org/InStock","seller":{"name":"Counter"}}}'
                "</script>"
            )
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        product_limit=1,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert report["customers"][0]["sites"][0].get("proposed_listings") == 1
    assert seen.count("https://shop.example.test/p/PAGE2") == 1


def test_large_cached_sitemap_page_can_propose_another_product(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    products = {
        1: DimProduct(id=1, tenant_id=TENANT, sku="sku-1", name="MODEL1X", model_name="MODEL1X"),
        2: DimProduct(id=2, tenant_id=TENANT, sku="sku-2", name="MODEL2X", model_name="MODEL2X"),
    }
    session.get.side_effect = lambda model, pid: products.get(pid)
    monkeypatch.setattr(discovery, "_catalogue_product_ids", lambda *args, **kwargs: [1, 2])
    sitemap = (
        "<urlset>"
        "<url><loc>https://shop.example.test/p/OTHER</loc></url>"
        "<url><loc>https://shop.example.test/p/PAGE2</loc></url>"
        "</urlset>"
    )
    seen: list[str] = []
    large_page = (
        '<script type="application/ld+json">'
        '{"model":"MODEL2X","offers":{"priceCurrency":"ZAR","price":249,'
        '"availability":"https://schema.org/InStock","seller":{"name":"Counter"}}}'
        "</script>"
        + ("<!-- pad -->" * 50_000)
    )
    assert len(large_page) > 512_000

    def http(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, "<html>no identity</html>"
        if url.endswith("/p/PAGE2"):
            return 200, large_page
        return 404, ""

    report = discovery.discover_reporting_customers(
        session,
        tenant_id=TENANT,
        http_get=http,
        apply=False,
        product_limit=1,
        run_store=MemorySitePauseStore(),
        fetch_policy=_policy(),
    )
    assert report["customers"][0]["sites"][0].get("proposed_listings") == 1
    assert seen.count("https://shop.example.test/p/PAGE2") == 1


def test_known_page_slug_prefers_the_same_sitemap_family() -> None:
    fallback = [
        "https://shop.example.test/brand-alpha-laptop-one",
        "https://shop.example.test/other-fridge",
        "https://shop.example.test/brand-alpha-laptop-two",
        "https://shop.example.test/brand-alpha-credit",
        "https://shop.example.test/random-cable",
    ]
    preferred = discovery._preferred_fallback_urls(
        fallback,
        ["https://shop.example.test/brand-alpha-monitor-mb169"],
    )
    assert preferred == [
        "https://shop.example.test/brand-alpha-laptop-one",
        "https://shop.example.test/brand-alpha-laptop-two",
        "https://shop.example.test/brand-alpha-credit",
    ]


def test_fallback_uses_known_page_family_before_the_whole_sitemap() -> None:
    locs = [
        "https://shop.example.test/other-fridge",
        "https://shop.example.test/brand-alpha-laptop-one",
        "https://shop.example.test/random-cable",
        "https://shop.example.test/brand-alpha-laptop-two",
        "https://shop.example.test/brand-alpha-credit",
    ]
    token = discovery._ROBOTS.set({})
    try:
        found = discovery._sitemap_urls(
            HOST,
            ["MODEL1X"],
            lambda url: (200, "User-agent: *\nAllow: /\n")
            if url.endswith("/robots.txt")
            else (200, "<urlset>" + "".join(f"<url><loc>{item}</loc></url>" for item in locs) + "</urlset>")
            if "sitemap" in url
            else (404, ""),
            product_id=1,
            known_urls=["https://shop.example.test/brand-alpha-monitor-mb169"],
        )
    finally:
        discovery._ROBOTS.reset(token)
    assert found
    assert all("brand-alpha-" in url for url in found)
    assert "https://shop.example.test/other-fridge" not in found


def _shell_page() -> str:
    return (
        "<html><head><title>Shop</title>"
        "<script src='/a.js'></script>"
        "<script src='/b.js'></script>"
        "<script src='/c.js'></script>"
        "</head><body><div id='root'></div></body></html>"
    )


def _human_check_page() -> str:
    return "<html><body>Are you a human? Press and hold to continue.</body></html>"


def test_script_shell_product_page_is_not_reported_as_missing(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, _shell_page()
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
    assert site["reason"] == discovery.REASON_SCRIPT_PAGE
    assert site.get("proposed_listings") == 0


def test_human_check_search_is_stored_when_product_pages_are_shells(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"
    robots = "User-agent: *\nAllow: /\nSitemap: https://shop.example.test/sitemap.xml\n"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, robots
        if "/search?" in url:
            return 200, _human_check_page()
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, _shell_page()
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
    assert site["reason"] == discovery.REASON_BOT_CHECK
    assert site.get("proposed_listings") == 0


def test_readable_unmatched_page_stays_not_found(monkeypatch) -> None:
    row = _site()
    session = _mock(monkeypatch, row)
    sitemap = "<urlset><url><loc>https://shop.example.test/p/OTHER</loc></url></urlset>"

    def http(url: str, headers=None):
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, ROBOTS
        if "/search?" in url:
            raise AssertionError("fetched a robots-disallowed search")
        if "sitemap" in url:
            return 200, sitemap
        if url.endswith("/p/OTHER"):
            return 200, (
                "<html><body><h1>Other fridge</h1>"
                "<p>Price 199. In stock. Sold by Counter.</p>"
                "<script type='application/ld+json'>"
                '{"model":"OTHER99","offers":{"price":199}}'
                "</script></body></html>"
            )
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
    assert site["reason"] == discovery.REASON_NOT_FOUND


def test_gzip_sitemap_larger_than_five_mib_still_decodes() -> None:
    from app.services.listing_capture.web_discovery.polite import MAX_BODY_BYTES, decode_http_body

    payload = b"<urlset>" + (b"A" * (5 * 1024 * 1024 + 100)) + b"</urlset>"
    assert len(payload) < MAX_BODY_BYTES
    text = decode_http_body(gzip.compress(payload))
    assert text.startswith("<urlset>")
    assert text.endswith("</urlset>")
    assert len(text) == len(payload)
