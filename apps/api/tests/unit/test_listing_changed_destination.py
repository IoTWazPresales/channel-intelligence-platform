"""Redirect evidence stays on the guarded poll getter. No network."""

from __future__ import annotations

from app.services.listing_capture.adapters import html_page
from app.services.listing_capture.listing_transport import ListingTransport, site_http_get
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore
from tests.listing_site_fixtures import html_site
from tests.unit.test_listing_poll_learn_transport import (
    HOST,
    IN_STOCK,
    FakeClock,
    FakeHop,
    _resolve_public,
)

SITE = html_site("shop-a", rate=0.0)
NEW = f"{HOST}/p/widget-1"


def _policy() -> FetchPolicy:
    clock = FakeClock()
    return FetchPolicy(
        store=MemorySitePauseStore(),
        clock=clock,
        sleep=clock.sleep,
        time_limit_seconds=600.0,
    )


def test_permanent_redirect_final_url_reaches_html_reader() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (301, "", NEW),
            NEW: (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    status, body, flags = html_page.fetch(SITE, url=f"{HOST}/p/1", http_get=getter)
    assert status == 200
    assert body == IN_STOCK
    assert flags["final_url"] == NEW
    assert flags["redirected"] is True
    assert flags["permanent_redirect"] is True
    assert getter.last_final_url == NEW


def test_temporary_redirect_is_not_marked_permanent() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (302, "", NEW),
            NEW: (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    _status, _body, flags = html_page.fetch(SITE, url=f"{HOST}/p/1", http_get=getter)
    assert flags["final_url"] == NEW
    assert flags["redirected"] is True
    assert flags["permanent_redirect"] is False


def test_blocked_redirect_does_not_return_the_foreign_page() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (301, "", "https://other.example.test/p/1"),
            "https://other.example.test/p/1": (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    status, body, flags = html_page.fetch(SITE, url=f"{HOST}/p/1", http_get=getter)
    assert body == ""
    assert getter.last_refused
    assert "https://other.example.test/p/1" not in hop.urls
    assert flags["permanent_redirect"] is False
