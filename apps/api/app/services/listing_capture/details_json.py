"""Learn a details JSON URL pattern from one rendered listing.

The raw HTML probe reads the stored listing URL. When that page carries no barcode
or model, autoconfigure renders that one listing and looks at the JSON the page
fetched. A details pattern is kept only when:

- the captured URL contains the listing's page id once, so ``{page_id}`` can replace it,
- the existing buy-box JSON reader can parse the document,
- that document corroborates the product by barcode or model,
- a second listing's filled details URL does the same on a fresh GET.

Nothing here names a host, a path, or a field. The buy-box reader and the identity
reader already own those contracts. A rendered HTML page that matches, with no
readable JSON, is reported and not configured: polling would then need a browser
on every read.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from app.services.listing_capture.adapters import SiteConfig
from app.services.listing_capture.adapters.rest_buybox import parse as parse_buybox
from app.services.listing_capture.identity import corroboration, page_facts_from_json
from app.services.listing_capture.sites import _validate_pattern
from app.services.listing_capture.url_pattern import ListingUrlPattern, derive_listing_url_pattern

_HttpGet = Callable[[str], tuple[int, str]]

REASON_RENDERED_ONLY = "rendered_page_only"
REASON_UNREADABLE = "details_json_unreadable"
REASON_NOT_TWO = "details_json_not_on_two_listings"
REASON_NEEDS_BROWSER = "needs_browser"
REASON_AMBIGUOUS = "details_json_ambiguous"


def listing_urls(listings: list[Any]) -> list[str]:
    return [str(row.url).strip() for row in listings if str(getattr(row, "url", "") or "").strip()]


def derived_pattern(listings: list[Any]) -> ListingUrlPattern | None:
    urls = listing_urls(listings)
    return derive_listing_url_pattern(urls) if len(urls) >= 2 else None


def listings_sharing_page_ids(
    listings: list[Any],
    stored_page_id_pattern: str | None = None,
) -> tuple[list[Any], ListingUrlPattern | None]:
    """Listings whose URLs share one page-id pattern.

    Confirmed URLs can mix shapes (a slug path and a bare id path). The site-wide
    deriver then returns nothing. The details learner still needs two listings
    whose page ids can be read, from the stored pattern or from the largest
    group that does share one shape.
    """
    linked = [
        row
        for row in listings
        if getattr(row, "product_id", None) and str(getattr(row, "url", "") or "").strip()
    ]
    derived = derived_pattern(linked)
    if derived is not None:
        usable = [
            row
            for row in linked
            if page_id_for(str(row.url), derived, stored_page_id_pattern)
        ]
        return usable, derived
    stored = (stored_page_id_pattern or "").strip() or None
    if stored:
        matching = [row for row in linked if page_id_for(str(row.url), None, stored)]
        if len(matching) >= 2:
            return matching, derived_pattern(matching)
    groups: dict[tuple[str, str, int], list[Any]] = {}
    for row in linked:
        parts = urlsplit(str(row.url).strip())
        segments = tuple(segment for segment in parts.path.split("/") if segment)
        groups.setdefault((parts.scheme, parts.netloc.lower(), len(segments)), []).append(row)
    best: list[Any] = []
    best_derived: ListingUrlPattern | None = None
    for group in groups.values():
        candidate = derived_pattern(group)
        if candidate is not None and len(group) > len(best):
            best = group
            best_derived = candidate
    if len(best) >= 2:
        return best, best_derived
    return linked, None


def page_id_for(url: str, derived: ListingUrlPattern | None, stored_pattern: str | None) -> str | None:
    if derived is not None:
        found = derived.page_id(url)
        if found:
            return found
    pattern = (stored_pattern or "").strip()
    if not pattern:
        return None
    try:
        match = re.search(pattern, url)
    except re.error:
        return None
    if not match:
        return None
    value = match.group(1) if match.groups() else match.group(0)
    return (value or "").strip() or None


def details_pattern_from_url(url: str, page_id: str) -> str | None:
    """Replace the one page-id token in ``url`` with ``{page_id}``."""
    token = str(page_id or "").strip()
    text = str(url or "").strip()
    if not token or not text or text.count(token) != 1:
        return None
    pattern = text.replace(token, "{page_id}", 1)
    try:
        _validate_pattern("details_url_pattern", pattern, placeholder="{page_id}")
    except ValueError:
        return None
    return pattern


def fill_details_url(pattern: str, page_id: str) -> str:
    return pattern.replace("{page_id}", quote(str(page_id), safe=""))


def buybox_can_read(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    site = SiteConfig(site_key="probe", display_name="probe")
    parsed = parse_buybox(json.dumps(payload), site=site, parser_version="autoconfig")
    return parsed.parse_status == "ok"


def json_corroborates(payload: Any, product: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    return corroboration(page_facts_from_json(payload), product) in {"barcode", "model"}


def learn_details_pattern(
    captures: tuple[tuple[str, Any], ...] | list[tuple[str, Any]],
    *,
    page_id: str,
    product: Any,
) -> dict[str, Any]:
    """Pick one details pattern from the JSON a rendered listing fetched.

    ``unreadable`` means a document named this page id and matched the product, but
    the buy-box reader cannot parse it. ``ambiguous`` means two different patterns
    both matched.
    """
    readable: list[str] = []
    saw_unreadable_match = False
    for url, payload in captures:
        if page_id not in str(url):
            continue
        pattern = details_pattern_from_url(str(url), page_id)
        if pattern is None:
            continue
        matched = json_corroborates(payload, product)
        readable_ok = buybox_can_read(payload)
        if matched and not readable_ok:
            saw_unreadable_match = True
            continue
        if matched and readable_ok:
            readable.append(pattern)
    unique = list(dict.fromkeys(readable))
    if len(unique) > 1:
        return {"pattern": None, "reason": REASON_AMBIGUOUS}
    if len(unique) == 1:
        return {"pattern": unique[0], "reason": None}
    if saw_unreadable_match:
        return {"pattern": None, "reason": REASON_UNREADABLE}
    return {"pattern": None, "reason": None}


def parse_details_body(body: str) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def details_body_ok(body: str, product: Any) -> bool:
    data = parse_details_body(body)
    return bool(data) and buybox_can_read(data) and json_corroborates(data, product)
