"""Poll and Learn share the polite site gate. Fake DNS, clock and transport only."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services.listing_capture import discovery
from app.services.listing_capture import observation as obs_mod
from app.services.listing_capture.adapters import rest_buybox
from app.services.listing_capture.listing_transport import ListingTransport, site_http_get
from app.services.listing_capture.registry import poll_active_listings
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore, pause_site, paused_until
from tests.listing_site_fixtures import REST_API, REST_HOST, html_site, rest_site

HOST = "https://shop-a.example.test"
HOST_B = "https://shop-b.example.test"
PUBLIC = "8.8.8.8"
IN_STOCK = '{"price": 999.0, "availability": "in_stock"}'
SITE = html_site("shop-a", rate=2.0)
SITE_B = html_site("shop-b", rate=2.0)
REST = rest_site()


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class FakeHop:
    def __init__(self, pages: dict[str, tuple]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict | None]] = []

    def __call__(self, url: str, headers=None):
        self.calls.append((url, headers))
        value = self.pages.get(url, (404, "", None))
        if len(value) == 2:
            return value[0], value[1], None
        return value

    @property
    def urls(self) -> list[str]:
        return [url for url, _headers in self.calls]


def _policy(clock: FakeClock | None = None, store: MemorySitePauseStore | None = None) -> FetchPolicy:
    clock = clock or FakeClock()
    return FetchPolicy(
        store=store if store is not None else MemorySitePauseStore(),
        clock=clock,
        sleep=clock.sleep,
        time_limit_seconds=600.0,
    )


def _resolve_public(_host: str) -> list[str]:
    return [PUBLIC]


def _listing(lid: int = 1, url: str = f"{HOST}/p/1"):
    return SimpleNamespace(
        id=lid,
        url=url,
        marketplace="shop-a",
        status="active",
        status_observed_at=None,
        meta_json=None,
        product_id=None,
        external_id=None,
        customer_id=1,
    )


def _session(listings):
    session = MagicMock()
    session.scalars.return_value.all.return_value = list(listings)
    return session


def _live_get(hop: FakeHop, *, policy: FetchPolicy | None = None, resolve=None, **kw):
    return obs_mod.default_http_get(
        kw.pop("url", f"{HOST}/p/1"),
        policy=policy or _policy(),
        resolve=resolve or _resolve_public,
        raw_get=hop,
        **kw,
    )


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize("body", ["", "denied"])
def test_robots_refusal_stops_before_the_product(status: int, body: str) -> None:
    hop = FakeHop({f"{HOST}/robots.txt": (status, body, None), f"{HOST}/p/1": (200, IN_STOCK, None)})
    store = MemorySitePauseStore()
    policy = _policy(store=store)
    assert _live_get(hop, policy=policy, site_key="shop-a") == (status, "")
    assert hop.urls == [f"{HOST}/robots.txt"]
    assert paused_until(store, "shop-a", now=datetime.now(timezone.utc)) is not None


@pytest.mark.parametrize("status", [403, 429])
@pytest.mark.parametrize("body", ["", "denied"])
def test_redirected_robots_refusal_stops_before_the_product(status: int, body: str) -> None:
    moved = f"{HOST}/robots-moved.txt"
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (302, "", moved),
            moved: (status, body, None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    store = MemorySitePauseStore()
    assert _live_get(hop, policy=_policy(store=store), site_key="shop-a") == (status, "")
    assert hop.urls == [f"{HOST}/robots.txt", moved]
    assert f"{HOST}/p/1" not in hop.urls
    assert paused_until(store, "shop-a", now=datetime.now(timezone.utc)) is not None


def test_robots_404_still_fetches_the_product() -> None:
    hop = FakeHop({f"{HOST}/p/1": (200, IN_STOCK, None)})
    assert _live_get(hop, site_key="shop-a") == (200, IN_STOCK)
    assert hop.urls == [f"{HOST}/robots.txt", f"{HOST}/p/1"]


def test_reader_headers_stay_off_robots_txt() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    headers = {"Accept": "application/json"}
    assert _live_get(hop, site_key="shop-a", headers=headers) == (200, IN_STOCK)
    assert hop.calls[0] == (f"{HOST}/robots.txt", None)
    assert hop.calls[-1] == (f"{HOST}/p/1", headers)


def test_denied_redirect_host_is_not_requested() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (302, "", "https://evil.example.test/x"),
            "https://evil.example.test/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            "https://evil.example.test/x": (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (0, "")
    assert "https://evil.example.test/x" not in hop.urls
    assert "https://evil.example.test/robots.txt" not in hop.urls


def test_private_dns_sends_no_request() -> None:
    hop = FakeHop({f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None)})
    transport = ListingTransport(
        policy=_policy(),
        raw_get=hop,
        resolve=lambda _host: ["127.0.0.1"],
    )
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (0, "")
    assert hop.urls == []
    assert getter.last_refused == "private_address"


def test_empty_dns_sends_no_request() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=lambda _host: [])
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (0, "")
    assert hop.urls == []
    assert getter.last_refused == "private_address"


def test_redirected_empty_dns_sends_no_later_request() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (302, "", "/p/2"),
            f"{HOST}/p/2": (200, IN_STOCK, None),
        }
    )

    def resolve(_host: str) -> list[str]:
        return [] if f"{HOST}/p/1" in hop.urls else [PUBLIC]

    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=resolve)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (0, "")
    assert f"{HOST}/p/2" not in hop.urls
    assert getter.last_refused == "private_address"


def test_stale_public_dns_does_not_authorize_a_later_send() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    answers = {"public": True}

    def resolve(_host: str) -> list[str]:
        return [PUBLIC] if answers["public"] else ["10.0.0.5"]

    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=resolve)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (200, IN_STOCK)
    sent = list(hop.urls)
    answers["public"] = False
    assert getter(f"{HOST}/p/1") == (0, "")
    assert hop.urls == sent
    assert getter.last_refused == "private_address"


@pytest.mark.parametrize("later", [[], ["10.0.0.5"]])
def test_dns_is_rechecked_after_robots_before_the_product(later: list[str]) -> None:
    hop = FakeHop(
        {
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )

    def resolve(_host: str) -> list[str]:
        return [PUBLIC] if not hop.urls else later

    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=resolve)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (0, "")
    assert hop.urls == [f"{HOST}/robots.txt"]
    assert getter.last_refused == "private_address"


def test_dns_refusal_does_not_block_another_site_or_a_later_recovery() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
            f"{HOST_B}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST_B}/p/1": (200, IN_STOCK, None),
        }
    )
    state = {"recover": False}

    def resolve(host: str) -> list[str]:
        if (
            host == "shop-a.example.test"
            and f"{HOST}/robots.txt" in hop.urls
            and f"{HOST}/p/1" not in hop.urls
            and not state["recover"]
        ):
            return []
        return [PUBLIC]

    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=resolve)
    getter_b = site_http_get(transport, SITE_B, listing_url=f"{HOST_B}/p/1")
    getter_a = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter_b(f"{HOST_B}/p/1") == (200, IN_STOCK)
    assert hop.urls == [f"{HOST_B}/robots.txt", f"{HOST_B}/p/1"]
    assert getter_a(f"{HOST}/p/1") == (0, "")
    assert getter_a.last_refused == "private_address"
    assert hop.urls == [f"{HOST_B}/robots.txt", f"{HOST_B}/p/1", f"{HOST}/robots.txt"]
    assert getter_b(f"{HOST_B}/p/1") == (200, IN_STOCK)
    assert hop.urls[-1] == f"{HOST_B}/p/1"
    assert len(hop.urls) == 4
    state["recover"] = True
    assert getter_a(f"{HOST}/p/1") == (200, IN_STOCK)
    assert hop.urls[-1] == f"{HOST}/p/1"
    assert len(hop.urls) == 5


def test_cached_guarded_call_does_not_keep_a_previous_dns_refusal() -> None:
    from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache
    from app.services.listing_capture.web_discovery.polite import PoliteGetter

    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST_B}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
        }
    )
    state = {"recover": False}

    def resolve(host: str) -> list[str]:
        if host == "shop-a.example.test" and f"{HOST}/robots.txt" in hop.urls and not state["recover"]:
            return []
        return [PUBLIC]

    store = MemorySitePauseStore()
    getter = PoliteGetter(
        _policy(store=store),
        HttpCache(store),
        RobotsCache(store),
        raw_get=hop,
        resolve=resolve,
    )
    first_b = getter.guarded_call(
        f"{HOST_B}/api",
        lambda: (200, "b"),
        gate_key="shop-b",
        spacing=0.0,
    )
    assert first_b.refused is None and first_b.value == "b"
    failed_a = getter.guarded_call(
        f"{HOST}/api",
        lambda: (200, "a"),
        gate_key="shop-a",
        spacing=0.0,
    )
    assert failed_a.refused == "private_address"
    second_b = getter.guarded_call(
        f"{HOST_B}/api",
        lambda: (200, "b2"),
        gate_key="shop-b",
        spacing=0.0,
    )
    assert second_b.refused is None and second_b.value == "b2"
    state["recover"] = True
    recovered_a = getter.guarded_call(
        f"{HOST}/api",
        lambda: (200, "a2"),
        gate_key="shop-a",
        spacing=0.0,
    )
    assert recovered_a.refused is None and recovered_a.value == "a2"


def test_stable_public_dns_still_fetches_after_robots_404() -> None:
    hop = FakeHop({f"{HOST}/p/1": (200, IN_STOCK, None)})
    assert _live_get(hop, site_key="shop-a") == (200, IN_STOCK)
    assert hop.urls == [f"{HOST}/robots.txt", f"{HOST}/p/1"]


def test_reader_headers_stay_off_redirected_robots() -> None:
    moved = f"{HOST}/site-rules"
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (302, "", moved),
            moved: (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    headers = {"Accept": "application/json"}
    assert _live_get(hop, site_key="shop-a", headers=headers) == (200, IN_STOCK)
    assert hop.calls[0] == (f"{HOST}/robots.txt", None)
    assert hop.calls[1] == (moved, None)
    assert hop.calls[-1] == (f"{HOST}/p/1", headers)


def test_paused_site_sends_no_request() -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    store = MemorySitePauseStore()
    pause_site(store, "shop-a", http_status=429, now=datetime.now(timezone.utc))
    transport = ListingTransport(policy=_policy(store=store), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1")[0] in (0, 429)
    assert hop.urls == []


def test_permitted_hops_respect_spacing() -> None:
    clock = FakeClock()
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
        }
    )
    transport = ListingTransport(policy=_policy(clock), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, SITE, listing_url=f"{HOST}/p/1")
    assert getter(f"{HOST}/p/1") == (200, IN_STOCK)
    assert hop.urls == [f"{HOST}/robots.txt", f"{HOST}/p/1"]
    assert clock.sleeps == [2.0]


def test_details_refusal_does_not_search() -> None:
    calls: list[str] = []

    def http_get(url: str, headers=None):
        calls.append(url)
        return 403, "denied"

    status, body, flags = rest_buybox.fetch(
        REST,
        url=f"{REST_HOST}/ID233951759",
        http_get=http_get,
        ean="4711387767535",
    )
    assert status == 403 and body == ""
    assert flags.get("reason") == "site_paused"
    assert calls == [f"{REST_API}/rest/details/ID233951759?platform=desktop"]


def test_learn_transport_refusal_does_not_search() -> None:
    details = f"{REST_API}/rest/details/ID233951759?platform=desktop"
    hop = FakeHop(
        {
            f"{REST_HOST}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            f"{REST_API}/robots.txt": (200, "User-agent: *\nAllow: /\n", None),
            details: (429, "slow down", None),
            f"{REST_API}/rest/search?q=4711387767535": (200, "{}", None),
        }
    )
    transport = ListingTransport(policy=_policy(), raw_get=hop, resolve=_resolve_public)
    getter = site_http_get(transport, REST, listing_url=f"{REST_HOST}/ID233951759")
    status, body, flags = rest_buybox.fetch(
        REST,
        url=f"{REST_HOST}/ID233951759",
        http_get=getter,
        ean="4711387767535",
    )
    assert status == 429 and body == ""
    assert flags.get("reason") == "site_paused"
    assert f"{REST_API}/rest/search?q=4711387767535" not in hop.urls


def test_live_poll_robots_refusal_pauses_and_skips_the_next_listing(monkeypatch) -> None:
    hop = FakeHop(
        {
            f"{HOST}/robots.txt": (403, "denied", None),
            f"{HOST}/p/1": (200, IN_STOCK, None),
            f"{HOST}/p/2": (200, IN_STOCK, None),
        }
    )
    monkeypatch.setattr(obs_mod, "default_http_hop", hop)
    monkeypatch.setattr("app.services.listing_capture.listing_transport.dns_resolve", _resolve_public)
    store = MemorySitePauseStore()
    clock = FakeClock()
    listings = [_listing(1, f"{HOST}/p/1"), _listing(2, f"{HOST}/p/2")]
    result = poll_active_listings(
        _session(listings),
        http_get=None,
        pause_store=store,
        clock=clock,
        sleep=clock.sleep,
        site_for=lambda _listing: SITE,
    )
    assert hop.urls == [f"{HOST}/robots.txt"]
    assert result["outcomes"]["1"] == "refused"
    assert result["paused_sites"]["shop-a"]["paused_this_run"] is True
    assert result["paused_sites"]["shop-a"]["until"]
    assert paused_until(store, "shop-a", now=datetime.now(timezone.utc)) is not None
    assert result["skipped_paused"].get("shop-a") == 1


def test_discovery_robots_403_with_body_is_not_allow_all() -> None:
    seen: list[str] = []

    def hop(url: str):
        seen.append(url)
        if url.endswith("/robots.txt"):
            return 403, "denied", None
        raise AssertionError(f"fetched {url}")

    token = discovery._ROBOTS.set({})
    try:
        rules = discovery._robots_for(hop, f"{HOST}/p/1")
    finally:
        discovery._ROBOTS.reset(token)
    assert not rules.allowed(f"{HOST}/p/1")
    assert seen == [f"{HOST}/robots.txt"]
