"""The polite getter: every discovery request goes through it.

For each request it:

1. refuses a host outside the caller's allow-list, before the cache is read,
2. checks the 24 h HTTP cache (a hit sends nothing) and withholds a cached
   body whose final host is outside that allow-list,
3. checks robots.txt for the host (a disallowed URL sends no request),
4. sends through the shared ``SiteFetchGate`` under a gate key,
5. follows redirects itself, checking the allow-list, robots and the gate on every hop.

``guarded_call`` applies the same robots, spacing, pause and time-budget policy once at a
third-party client's call boundary. Such a client owns its internal HTTP requests; those
requests are not individually intercepted or cached here.

A host that resolves to a private, loopback or link-local address is refused, so a search
result or a guessed name cannot point the worker at an internal service.

``raw_get`` sends ONE request without following redirects and returns ``(status, body,
location)``. Tests inject a fake with that shape.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

from app.services.listing_capture.observation import (
    DEFAULT_RATE_LIMIT_SECONDS,
    LISTING_CAPTURE_ACCEPT_LANGUAGE,
    LISTING_CAPTURE_HTTP_TIMEOUT_SECONDS,
    LISTING_CAPTURE_USER_AGENT,
)
from app.services.listing_capture.site_fetch import STOP_PAUSED, FetchPolicy, SiteFetchGate
from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache
from app.services.listing_capture.web_discovery.robots import (
    MODE_DISALLOW_ALL,
    RobotsRules,
    rules_from_response,
)

DEFAULT_SPACING_SECONDS = float(DEFAULT_RATE_LIMIT_SECONDS)
MAX_REDIRECT_HOPS = 5
MAX_BODY_BYTES = 8 * 1024 * 1024
DNS_TIMEOUT_SECONDS = 3.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_ALLOWED_PORTS = frozenset({None, 80, 443})

REFUSED_ROBOTS = "robots"
REFUSED_ROBOTS_REDIRECT = "robots_after_redirect"
REFUSED_PRIVATE = "private_address"
REFUSED_BAD_URL = "bad_url"
REFUSED_REDIRECTS = "too_many_redirects"
REFUSED_HOST = "host_not_allowed"

RawGet = Callable[[str], tuple[int, str, str | None]]
Resolve = Callable[[str], list[str]]


@dataclass(frozen=True)
class Fetched:
    status: int
    body: str
    final_url: str
    # Why nothing was sent or the answer was withheld.
    refused: str | None = None
    from_cache: bool = False
    redirected: bool = False
    permanent_redirect: bool = False


@dataclass(frozen=True)
class GuardedCall:
    status: int
    value: Any = None
    refused: str | None = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def decode_http_body(raw: bytes) -> str:
    """Decode a response body. Gzip payloads are expanded before UTF-8 decode."""
    blob = raw or b""
    if blob[:2] == b"\x1f\x8b":
        try:
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            blob = decoder.decompress(blob, MAX_BODY_BYTES + 1)
        except zlib.error:
            return ""
        if len(blob) > MAX_BODY_BYTES:
            blob = blob[:MAX_BODY_BYTES]
        elif not decoder.eof:
            return ""
    return blob.decode("utf-8", errors="replace")


def fetch_hop(url: str, *, headers: dict[str, str] | None = None) -> tuple[int, str, str | None]:
    """One GET with the shared User-Agent, no redirect following and an 8 MB body cap."""
    sent = {
        "User-Agent": LISTING_CAPTURE_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": LISTING_CAPTURE_ACCEPT_LANGUAGE,
        "Accept-Encoding": "gzip",
        **(headers or {}),
    }
    request = urllib.request.Request(url, headers=sent)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=LISTING_CAPTURE_HTTP_TIMEOUT_SECONDS) as response:
            status = int(getattr(response, "status", None) or response.getcode())
            raw = response.read(MAX_BODY_BYTES + 1)[:MAX_BODY_BYTES]
            return status, decode_http_body(raw), None
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers is not None else None
        try:
            raw = exc.read(MAX_BODY_BYTES) if exc.fp else b""
        except Exception:  # noqa: BLE001
            raw = b""
        return int(exc.code), decode_http_body(raw), location
    except (urllib.error.URLError, OSError, ValueError):
        return 0, "", None


def dns_resolve(host: str) -> list[str]:
    """The IP addresses ``host`` resolves to, within 3 seconds."""
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(socket.getaddrinfo, host, None)
        try:
            infos = future.result(timeout=DNS_TIMEOUT_SECONDS)
        except (FutureTimeoutError, OSError, UnicodeError):
            return []
    finally:
        executor.shutdown(wait=False)
    out: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in out:
            out.append(address)
    return out


def is_public_address(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.split("%", 1)[0]).is_global
    except ValueError:
        return False


class PoliteGetter:
    """Discovery HTTP and library calls under robots, spacing and the shared pause policy."""

    def __init__(
        self,
        policy: FetchPolicy,
        cache: HttpCache | None = None,
        robots: RobotsCache | None = None,
        raw_get: RawGet = fetch_hop,
        resolve: Resolve = dns_resolve,
    ) -> None:
        self.policy = policy
        self.cache = cache if cache is not None else HttpCache()
        self.robots_cache = robots if robots is not None else RobotsCache()
        self._raw_get = raw_get
        self._resolve = resolve
        self._gates: dict[str, SiteFetchGate] = {}
        self._run_rules: dict[str, RobotsRules] = {}
        self.robots_request = False
        self._send_refused: str | None = None
        self.requests = 0

    # ------------------------------------------------------------------ gates

    def gate(self, gate_key: str, spacing: float | None = None) -> SiteFetchGate:
        key = (gate_key or "").strip().lower()
        gate = self._gates.get(key)
        if gate is None:
            gate = SiteFetchGate(
                site_key=key,
                spacing_seconds=float(DEFAULT_SPACING_SECONDS if spacing is None else spacing),
                policy=self.policy,
            )
            self._gates[key] = gate
        elif spacing is not None and float(spacing) > gate.spacing_seconds:
            gate.spacing_seconds = float(spacing)
        return gate

    def gate_summary(self, gate_key: str) -> dict[str, Any] | None:
        gate = self._gates.get((gate_key or "").strip().lower())
        return gate.summary() if gate is not None else None

    def paused(self, gate_key: str) -> bool:
        """True when this key is paused by an earlier run or this one."""
        gate = self.gate(gate_key)
        return gate.check_pause() or gate.stopped == STOP_PAUSED

    # ------------------------------------------------------------------ public API

    def guarded_call(
        self,
        url: str,
        operation: Callable[[], tuple[int, Any]],
        *,
        gate_key: str,
        spacing: float,
    ) -> GuardedCall:
        """Run one library operation under the existing gate.

        ``url`` is the actual backend endpoint used for the robots check. The operation
        returns a status and a value; exceptions propagate to the provider adapter, which
        records a search pause even when the library does not expose an HTTP status.
        SiteFetchGate records completion time in its finally block for errors as well.
        """
        self._send_refused = None
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            port = parts.port
        except ValueError:
            return GuardedCall(0, refused=REFUSED_BAD_URL)
        if (
            parts.scheme not in ("http", "https")
            or not host
            or port not in _ALLOWED_PORTS
            or parts.username is not None
            or parts.password is not None
        ):
            return GuardedCall(0, refused=REFUSED_BAD_URL)
        gate = self.gate(gate_key, spacing)
        if not gate.can_send():
            return GuardedCall(int(gate.refused_status or 0), refused=gate.stopped)
        if not self._host_is_public(host):
            return GuardedCall(0, refused=REFUSED_PRIVATE)
        rules = self._rules_for(parts.scheme, parts.netloc, host, gate)
        if gate.stopped is not None:
            return GuardedCall(int(gate.refused_status or 0), refused=gate.stopped)
        if self._send_refused:
            return GuardedCall(0, refused=self._send_refused)
        if not rules.allowed(url):
            return GuardedCall(0, refused=REFUSED_ROBOTS)
        if not self._host_is_public(host):
            return GuardedCall(0, refused=REFUSED_PRIVATE)
        self.requests += 1

        def checked_operation():
            if not self._host_is_public(host):
                self._send_refused = REFUSED_PRIVATE
                return 0, None
            return operation()

        self._send_refused = None
        status, value = gate.get(lambda _url: checked_operation(), url)
        if self._send_refused:
            return GuardedCall(0, refused=self._send_refused)
        if gate.stopped is not None:
            return GuardedCall(int(status or 0), refused=gate.stopped)
        return GuardedCall(int(status or 0), value)

    def get(
        self,
        url: str,
        *,
        gate_key: str,
        spacing: float | None = None,
        allowed_hosts: frozenset[str] | None = None,
    ) -> Fetched:
        self._send_refused = None
        requested = (urlsplit(url).hostname or "").lower()
        if allowed_hosts is not None and requested not in allowed_hosts:
            return Fetched(0, "", url, refused=REFUSED_HOST)
        cached = self.cache.get_response(url)
        if cached is not None:
            status, body, final_url = cached
            final_host = (urlsplit(final_url).hostname or "").lower()
            if allowed_hosts is not None and final_host not in allowed_hosts:
                return Fetched(0, "", final_url or url, refused=REFUSED_HOST)
            redirected = (final_url or url) != url
            return Fetched(status, body, final_url, from_cache=True, redirected=redirected)
        first_host = (urlsplit(url).hostname or "").lower()
        current = url
        hops = 0
        saw_redirect = False
        only_permanent = True
        while True:
            parts = urlsplit(current)
            host = (parts.hostname or "").lower()
            try:
                port = parts.port
            except ValueError:
                port = -1
            if parts.scheme not in ("http", "https") or not host or port not in _ALLOWED_PORTS:
                return Fetched(0, "", current, refused=REFUSED_BAD_URL)
            if allowed_hosts is not None and host not in allowed_hosts:
                return Fetched(0, "", current, refused=REFUSED_HOST)
            # A caller that named the authorized hosts is one site: keep that pause
            # and spacing key on every allowed hop, including a details API host.
            key = gate_key if allowed_hosts is not None or host == first_host else f"host:{host}"
            if not self._host_is_public(host):
                return Fetched(0, "", current, refused=REFUSED_PRIVATE)
            gate = self.gate(key, spacing)
            rules = self._rules_for(parts.scheme, parts.netloc, host, gate, allowed_hosts=allowed_hosts)
            if self._send_refused:
                return Fetched(0, "", current, refused=self._send_refused)
            if gate.stopped is not None:
                return Fetched(int(gate.refused_status or 0), "", current, refused=gate.stopped)
            if not rules.allowed(current):
                # After a redirect the page asked for was allowed; the site sent the check to a
                # URL its robots.txt disallows. Nothing is fetched there, and the cause says so.
                return Fetched(
                    0, "", current, refused=REFUSED_ROBOTS_REDIRECT if hops else REFUSED_ROBOTS
                )
            status, body, location = self._send(gate, current)
            if self._send_refused:
                return Fetched(0, "", current, refused=self._send_refused)
            if gate.stopped is not None:
                return Fetched(status, "", current, refused=gate.stopped)
            if status in _REDIRECT_STATUSES and location:
                hops += 1
                saw_redirect = True
                if status not in {301, 308}:
                    only_permanent = False
                if hops > MAX_REDIRECT_HOPS:
                    return Fetched(status, "", current, refused=REFUSED_REDIRECTS)
                current = urljoin(current, location)
                continue
            break
        self.cache.put_response(url, status, body, current)
        return Fetched(
            status,
            body,
            current,
            redirected=saw_redirect or current != url,
            permanent_redirect=saw_redirect and only_permanent,
        )

    # ------------------------------------------------------------------ internals

    def _host_is_public(self, host: str) -> bool:
        # Resolve on every connection. An empty or failed lookup is unverified, not public,
        # and a previous public answer must not authorize a later send.
        addresses = self._resolve(host)
        return bool(addresses) and all(is_public_address(address) for address in addresses)

    def _send(self, gate: SiteFetchGate, url: str) -> tuple[int, str, str | None]:
        self._send_refused = None
        self.requests += 1

        def checked_raw(target: str, headers: dict[str, str] | None = None):
            # Recheck after robots and the spacing wait, immediately before the hop.
            target_host = (urlsplit(target).hostname or "").lower()
            if not target_host or not self._host_is_public(target_host):
                self._send_refused = REFUSED_PRIVATE
                return 0, "", None
            raw = self._raw_get
            try:
                return raw(target, headers=headers) if headers else raw(target)
            except TypeError:
                return raw(target)

        result = gate.get(checked_raw, url)
        try:
            status = int(result[0] or 0)
        except (TypeError, ValueError, IndexError):
            status = 0
        body = result[1] if len(result) > 1 else ""
        location = result[2] if len(result) > 2 else None
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        return status, str(body or ""), (str(location) if location else None)

    def _rules_for(
        self,
        scheme: str,
        netloc: str,
        host: str,
        gate: SiteFetchGate,
        *,
        allowed_hosts: frozenset[str] | None = None,
    ) -> RobotsRules:
        known = self._run_rules.get(host)
        if known is not None:
            gate.spacing_seconds = max(gate.spacing_seconds, known.spacing_floor())
            return known
        rules = self.robots_cache.get_rules(host)
        if rules is None:
            status, body = self._fetch_robots(scheme, netloc, gate, allowed_hosts=allowed_hosts)
            if self._send_refused:
                return RobotsRules(mode=MODE_DISALLOW_ALL)
            if gate.stopped is not None:
                return RobotsRules(mode=MODE_DISALLOW_ALL)
            # 403/429 is a site refusal, never robots "4xx means allow everything".
            if int(status or 0) in (403, 429):
                return RobotsRules(mode=MODE_DISALLOW_ALL)
            rules = rules_from_response(status, body)
            if rules.mode != MODE_DISALLOW_ALL:
                self.robots_cache.put_rules(host, rules)
        self._run_rules[host] = rules
        gate.spacing_seconds = max(gate.spacing_seconds, rules.spacing_floor())
        return rules

    def _fetch_robots(
        self,
        scheme: str,
        netloc: str,
        gate: SiteFetchGate,
        *,
        allowed_hosts: frozenset[str] | None = None,
    ) -> tuple[int, str]:
        url = f"{scheme}://{netloc}/robots.txt"
        previous = self.robots_request
        self.robots_request = True
        try:
            return self._fetch_robots_hops(url, gate, allowed_hosts=allowed_hosts)
        finally:
            self.robots_request = previous

    def _fetch_robots_hops(
        self,
        url: str,
        gate: SiteFetchGate,
        *,
        allowed_hosts: frozenset[str] | None = None,
    ) -> tuple[int, str]:
        for _ in range(MAX_REDIRECT_HOPS + 1):
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            try:
                port = parts.port
            except ValueError:
                return 0, ""
            if (
                parts.scheme not in ("http", "https")
                or not host
                or port not in _ALLOWED_PORTS
                or not self._host_is_public(host)
                or (allowed_hosts is not None and host not in allowed_hosts)
            ):
                return 0, ""
            status, body, location = self._send(gate, url)
            if self._send_refused:
                return 0, ""
            if gate.stopped is not None:
                return status, ""
            if int(status or 0) in (403, 429):
                return int(status), ""
            if status in _REDIRECT_STATUSES and location:
                url = urljoin(url, location)
                continue
            return status, body
        return 0, ""
