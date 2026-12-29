"""Observation snapshot compress/parse + rate-limit helpers (mocked HTTP in tests)."""

from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from lxml import etree
from lxml import html as lxml_html

from app.services.listing_capture.marketplace_vocab import PARSER_VERSION

# D-0063 (Warren, 2026-10-07): fetch every site with an ordinary desktop browser
# User-Agent. Politeness comes from per-site spacing, the per-site 403/429 pause and
# the run time limit — never from CAPTCHA solving, proxy/IP rotation or evasion.
# Refresh the Chrome major version now and then so it stays a mainstream string.
LISTING_CAPTURE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
LISTING_CAPTURE_ACCEPT_LANGUAGE = "en-ZA,en;q=0.9"
LISTING_CAPTURE_HTTP_TIMEOUT_SECONDS = 20

# Seconds between fetches to the same site when its ``listing_site.rate_limit_seconds`` is
# empty (N-0085 design: 5 s).
DEFAULT_RATE_LIMIT_SECONDS = 5.0

# Dead-link backoff: after N consecutive 404/410, wait this many hours before retry.
DEAD_LINK_BACKOFF_HOURS = 24
DEAD_LINK_CONSECUTIVE_THRESHOLD = 3

# Site refusal (D-0063): a 403 or 429 pauses that site — 1 h, doubling up to 24 h.
SITE_PAUSE_HTTP_STATUSES: frozenset[int] = frozenset({403, 429})
SITE_PAUSE_BASE_HOURS = 1
SITE_PAUSE_MAX_HOURS = 24

# Each poll run stops after this long (beat runs every 30 min on a single worker).
POLL_RUN_TIME_LIMIT_SECONDS = 600.0
# The currency the schema.org Offer price reader accepts (``parse_listing_price``). The
# JSON-LD seller matcher uses it too, so a same-amount offer in another currency is not
# mistaken for the priced offer (Codex review of PR #104, round 3 B3).
PARSED_PRICE_CURRENCY = "ZAR"


def compress_snapshot(raw: str | bytes) -> bytes:
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return gzip.compress(raw)


def decompress_snapshot(blob: bytes | None) -> str:
    if not blob:
        return ""
    return gzip.decompress(blob).decode("utf-8", errors="replace")


@dataclass
class ParseResult:
    parse_status: str
    price: float | None = None
    availability: str | None = None
    promo_badge: str | None = None
    flags: dict[str, Any] | None = None
    offers: list[dict[str, Any]] | None = None


def parse_snapshot_text(
    text: str,
    *,
    marketplace: str,
    parser_version: str = PARSER_VERSION,
    preferred_sku: str | None = None,
) -> ParseResult:
    """JSON envelope, JSON-LD, then the price a visitor sees. FLAG on failure.

    The generic page parser (``html_page`` reader). Readers with their own document shape
    parse in their adapter module.
    """
    flags: dict[str, Any] = {"parser_version": parser_version, "marketplace": marketplace}
    if not text.strip():
        return ParseResult(parse_status="parse_failed", flags={**flags, "reason": "empty_snapshot"})

    # Try JSON envelope first
    try:
        data = json.loads(text)
        if isinstance(data, dict) and "price" in data:
            price = data.get("price")
            return ParseResult(
                parse_status="ok",
                price=float(price) if price is not None else None,
                availability=str(data.get("availability") or "") or None,
                promo_badge=str(data.get("promo_badge") or "") or None,
                flags=flags,
            )
        if isinstance(data, dict):
            return ParseResult(
                parse_status="parse_failed",
                flags={**flags, "reason": "json_no_price"},
            )
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    # Generic reader: schema.org structured data (JSON-LD, microdata, OpenGraph) read by
    # extruct, the price string read by price-parser. The regex readers below stay as the
    # fallback for pages without structured offer data.
    structured = _structured_offer(text, flags)
    if structured is not None:
        return structured

    # JSON-LD / embedded schema.org Offer price (common on product pages).
    # Prefer currency-tagged Offer blocks; ignore tiny noise values (< 50).
    offer_m = re.search(
        r'"priceCurrency"\s*:\s*"' + PARSED_PRICE_CURRENCY + r'"\s*,\s*"price"\s*:\s*(\d+(?:\.\d+)?)',
        text,
        flags=re.IGNORECASE,
    )
    if not offer_m:
        offer_m = re.search(
            r'"price"\s*:\s*(\d+(?:\.\d+)?)\s*,\s*"priceCurrency"\s*:\s*"' + PARSED_PRICE_CURRENCY + r'"',
            text,
            flags=re.IGNORECASE,
        )
    if offer_m:
        try:
            price_val = float(offer_m.group(1))
            if price_val >= 50:
                avail = None
                if re.search(r"OutOfStock|out of stock", text, flags=re.IGNORECASE):
                    avail = "out_of_stock"
                elif re.search(r"InStock|in stock", text, flags=re.IGNORECASE):
                    avail = "in_stock"
                return ParseResult(
                    parse_status="ok",
                    price=price_val,
                    availability=avail or "unknown",
                    flags={**flags, "method": "json_ld_price"},
                )
        except ValueError:
            pass

    price_val, method = _visible_price(text)
    if price_val is not None:
        return ParseResult(
            parse_status="ok", price=price_val, availability="unknown", flags={**flags, "method": method}
        )

    return ParseResult(parse_status="parse_failed", flags={**flags, "reason": "no_price_found"})


# "R 12,999", "R12 999.00", "R599". Not "R5-7520U", "/under-r4000" or "_SR165,165_".
_RAND_AMOUNT = re.compile(
    r"(?<![A-Za-z0-9_\-/+%.=])R\s*(\d{1,3}(?:[\s,]\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?)(?![\w%\-])"
)
_BARE_AMOUNT = re.compile(r"(?<![\w.,\-/])(\d{1,3}(?:[\s,]\d{3})+[.,]\d{2}|\d+[.,]\d{2})(?![\w.%])")
_NOT_SHOWN = "//script|//style|//noscript|//template|//comment()|//head"
_PRICE_BLOCKS = "//*[contains(translate(@id, 'PRICE', 'price'), 'price')]"
# Smaller amounts are parts of names and codes, or instalments.
LOWEST_PRICE = 50


def _amounts(text: str, pattern: re.Pattern[str]) -> list[float]:
    found = (re.sub(r"[\s,](?=\d{3}(?:\D|$))", "", m) for m in pattern.findall(" ".join(text.split())))
    return [a for a in (float(f.replace(",", ".")) for f in found) if a >= LOWEST_PRICE]


def _first(amounts: list[float]) -> float | None:
    """The first amount, with its cents when the page shows them apart ("R1 696" and "R1 696.75")."""
    if not amounts:
        return None
    return next((a for a in amounts if int(a) == amounts[0] and a != amounts[0]), amounts[0])


def _visible_price(page: str) -> tuple[float | None, str | None]:
    """(price, method) of the first amount a visitor sees as this page's own price.

    Only shown text counts: addresses, scripts and attributes are full of digits after an "R". Text in
    a link is about another page. A page that marks its own price blocks (an ``id`` with "price") has its
    price there; when they are empty the product has no price, whatever other amounts the page shows.
    """
    try:
        tree = lxml_html.fromstring(page.encode("utf-8"), parser=lxml_html.HTMLParser(encoding="utf-8"))
    except (etree.LxmlError, ValueError):
        return None, None
    for node in tree.xpath(f"{_NOT_SHOWN}|//a"):
        if node.getparent() is not None:
            node.drop_tree()
    blocks = tree.xpath(_PRICE_BLOCKS)
    if blocks:
        return _first([a for b in blocks for a in _amounts(b.text_content(), _RAND_AMOUNT)]), "html_zar"
    shown = " ".join(tree.itertext())
    price = _first(_amounts(shown, _RAND_AMOUNT))
    if price is not None:
        return price, "html_zar"
    return _first(_amounts(shown, _BARE_AMOUNT)), "html_regex"


_SCHEMA_AVAILABILITY = {"instock": "in_stock", "outofstock": "out_of_stock"}


def _availability_from_text(text: str) -> str:
    if re.search(r"OutOfStock|out of stock", text, flags=re.IGNORECASE):
        return "out_of_stock"
    if re.search(r"InStock|in stock", text, flags=re.IGNORECASE):
        return "in_stock"
    return "unknown"


def _structured_offer(text: str, flags: dict[str, Any]) -> ParseResult | None:
    """Price and stock from the page's structured Product/Offer data, else None."""
    try:
        from app.services.listing_capture.web_discovery.page_facts import page_facts_from_html

        facts = page_facts_from_html(text)
    except Exception:  # noqa: BLE001 - unreadable markup falls through to the old readers
        return None
    amount = facts.price_amount
    if amount is None or (facts.price_currency or "").upper() != PARSED_PRICE_CURRENCY:
        return None
    price_val = float(amount)
    if price_val < 50:
        return None
    raw = str(facts.availability or "").rstrip("/").rsplit("/", 1)[-1].lower()
    availability = _SCHEMA_AVAILABILITY.get(raw) or _availability_from_text(text)
    return ParseResult(
        parse_status="ok",
        price=price_val,
        availability=availability,
        flags={**flags, "method": "structured_data"},
    )


def should_backoff_dead_link(
    *,
    consecutive_dead: int,
    last_fetch_at: datetime | None,
    now: datetime | None = None,
) -> bool:
    if consecutive_dead < DEAD_LINK_CONSECUTIVE_THRESHOLD:
        return False
    if last_fetch_at is None:
        return False
    now = now or datetime.now(timezone.utc)
    return now < last_fetch_at + timedelta(hours=DEAD_LINK_BACKOFF_HOURS)


def listing_live_fetch_enabled() -> bool:
    """Live HTTP for listing capture and Discovery. Default off.

    Truthy ``CIP_LISTING_LIVE_FETCH`` in ``os.environ`` (supervisor worker) **or** truthy
    ``cip_listing_live_fetch`` on API ``Settings`` (``apps/api/.env``) enables live fetch.
    D-0061 (2026-11-24): the API process may fetch live pages so Discover works from the screen.
    """
    import os

    if os.environ.get("CIP_LISTING_LIVE_FETCH", "").strip().lower() in ("1", "true", "on"):
        return True
    from app.core.config import get_settings

    return bool(get_settings().cip_listing_live_fetch)


def default_http_hop(
    url: str, *, headers: dict[str, str] | None = None
) -> tuple[int, str, str | None]:
    """One live GET that does not follow redirects.

    Discovery, autoconfigure, Learn and the listing poll use this so each hop can
    be checked against robots.txt before the next URL is requested.
    """
    from app.services.listing_capture.web_discovery.polite import fetch_hop

    return fetch_hop(url, headers=headers)


def default_http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    policy=None,
    resolve=None,
    raw_get=None,
    site_key: str | None = None,
    allowed_hosts: frozenset[str] | None = None,
    spacing: float | None = None,
) -> tuple[int, str]:
    """Live HTTP fetch — only invoked when the caller explicitly enables live fetch (P5).

    Uses the shared polite getter: scheme, authorized host, public DNS, robots,
    pause and spacing on every hop, including robots redirects. ``headers`` come
    from the site's page reader (e.g. a JSON ``Accept``). robots.txt is requested
    without those reader headers.
    """
    from app.services.listing_capture.listing_transport import ListingTransport, host_of

    host = host_of(url)
    transport = ListingTransport(policy=policy, raw_get=raw_get, resolve=resolve)
    allowed = allowed_hosts if allowed_hosts is not None else (frozenset({host}) if host else frozenset())
    key = (site_key or (f"host:{host}" if host else "host:")).strip().lower()
    return transport.get(
        url,
        site_key=key,
        allowed_hosts=allowed,
        spacing=float(DEFAULT_RATE_LIMIT_SECONDS if spacing is None else spacing),
        headers=headers,
    )


def fetch_url_text(
    url: str,
    *,
    http_get: Callable[[str], tuple[int, str]] | None = None,
) -> tuple[int, str]:
    """Fetch listing page. Production path injects http_get; default raises (no live HTTP in unit)."""
    if http_get is None:
        raise RuntimeError("Live HTTP disabled in LC-U1 — inject http_get mock")
    return http_get(url)
