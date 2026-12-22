"""Shared guarded HTTP for listing poll, Learn, and live ``default_http_get``.

Every request goes through ``PoliteGetter`` and ``SiteFetchGate``: scheme, authorized
host, public DNS, robots, pause and spacing on every hop, including robots redirects.
Reader headers stay off robots.txt. Product pages are not served from the discovery
HTTP cache, so a poll still reads the live price.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.services.listing_capture.site_fetch import FetchPolicy, default_fetch_policy, site_spacing_seconds
from app.services.listing_capture.site_pause import MemorySitePauseStore
from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache
from app.services.listing_capture.web_discovery.polite import Fetched, PoliteGetter, dns_resolve


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def allowed_hosts_for_site(site: Any, *, extra_urls: tuple[str, ...] = ()) -> frozenset[str]:
    """Hosts this site may contact: pattern hosts plus any extra listing URLs."""
    hosts: set[str] = set()
    for pattern in (
        getattr(site, "product_url_pattern", None),
        getattr(site, "search_url_pattern", None),
        getattr(site, "details_url_pattern", None),
    ):
        host = host_of(str(pattern or ""))
        if host:
            hosts.add(host)
    for url in extra_urls:
        host = host_of(str(url or ""))
        if host:
            hosts.add(host)
    return frozenset(hosts)


def is_live_http_get(http_get: Any) -> bool:
    """True when the caller asked for the production live getter, not a test fake."""
    if http_get is None:
        return True
    return (
        getattr(http_get, "__module__", "") == "app.services.listing_capture.observation"
        and getattr(http_get, "__name__", "") == "default_http_get"
    )


class _UncachedHttp(HttpCache):
    """Poll and Learn must observe the live page, not a discovery cache hit."""

    def get_response(self, url: str) -> tuple[int, str, str] | None:
        return None

    def put_response(self, url: str, status: int, body: str, final_url: str) -> bool:
        return False


def _default_raw(url: str, headers: dict[str, str] | None = None) -> tuple[int, str, str | None]:
    from app.services.listing_capture.observation import default_http_hop

    return default_http_hop(url, headers=headers)


class ListingTransport:
    """One polite getter for a poll or Learn run."""

    def __init__(
        self,
        *,
        policy: FetchPolicy | None = None,
        raw_get: Any = None,
        resolve: Any = None,
    ) -> None:
        self.policy = policy if policy is not None else default_fetch_policy()
        self._raw_get = raw_get if raw_get is not None else _default_raw
        robots_store = self.policy.store if isinstance(self.policy.store, MemorySitePauseStore) else None
        self.polite = PoliteGetter(
            self.policy,
            _UncachedHttp(),
            RobotsCache(robots_store) if robots_store is not None else RobotsCache(),
            raw_get=self._raw,
            resolve=resolve if resolve is not None else dns_resolve,
        )
        self._headers: dict[str, str] | None = None

    def _raw(self, url: str) -> tuple[int, str, str | None]:
        # Robots context follows redirects, including a rules URL whose path is not robots.txt.
        headers = None if self.polite.robots_request else self._headers
        hop = self._raw_get
        try:
            result = hop(url, headers=headers) if headers else hop(url)
        except TypeError:
            result = hop(url)
        if not isinstance(result, tuple) or len(result) < 2:
            return 0, "", None
        status, body = result[0], result[1]
        location = result[2] if len(result) > 2 else None
        return int(status or 0), str(body or ""), (str(location) if location else None)

    def fetch(
        self,
        url: str,
        *,
        site_key: str,
        allowed_hosts: frozenset[str],
        spacing: float,
        headers: dict[str, str] | None = None,
    ) -> Fetched:
        previous = self._headers
        self._headers = dict(headers) if headers else None
        try:
            return self.polite.get(
                url,
                gate_key=site_key,
                spacing=spacing,
                allowed_hosts=allowed_hosts,
            )
        finally:
            self._headers = previous

    def get(
        self,
        url: str,
        *,
        site_key: str,
        allowed_hosts: frozenset[str],
        spacing: float,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        fetched = self.fetch(
            url,
            site_key=site_key,
            allowed_hosts=allowed_hosts,
            spacing=spacing,
            headers=headers,
        )
        if fetched.refused:
            return int(fetched.status or 0), ""
        return int(fetched.status or 0), str(fetched.body or "")


def site_http_get(
    transport: ListingTransport,
    site: Any,
    *,
    listing_url: str | None = None,
    headers: dict[str, str] | None = None,
):
    """``http_get`` bound to one site's pause key, hosts, spacing and reader headers."""
    extra = (listing_url,) if listing_url else ()
    allowed = allowed_hosts_for_site(site, extra_urls=extra)
    spacing = site_spacing_seconds(getattr(site, "rate_limit_seconds", None))
    site_key = str(getattr(site, "site_key", "") or "").strip().lower()
    default_headers = dict(headers) if headers else None

    def getter(url: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
        fetched = transport.fetch(
            url,
            site_key=site_key,
            allowed_hosts=allowed,
            spacing=spacing,
            headers=headers or default_headers,
        )
        getter.last_refused = fetched.refused
        getter.last_status = int(fetched.status or 0)
        getter.last_final_url = fetched.final_url or url
        getter.last_redirected = bool(fetched.redirected or (fetched.final_url and fetched.final_url != url))
        getter.last_permanent_redirect = bool(fetched.permanent_redirect)
        if fetched.refused:
            return int(fetched.status or 0), ""
        return int(fetched.status or 0), str(fetched.body or "")

    getter.last_refused = None
    getter.last_status = 0
    getter.last_final_url = None
    getter.last_redirected = False
    getter.last_permanent_redirect = False
    return getter
