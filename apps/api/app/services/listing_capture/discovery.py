"""Find catalogue product pages for customers and propose listings.

A reporting customer is ``customer_report_config.reports_expected`` and not merged away
(``app.services.customer_reporting``). The site comes from that customer's
``feed_profile_json.listing_seed`` (a marketplace key, site patterns, or a domain / origin
URL), plus the web sites confirmed for the customer. Nothing here names a retailer.

For each product with ``reported_soh`` > 0 in the customer's latest reported period
(the newest period that has a stock figure, including zero),
and with no listing on that site and no open queue row, discovery searches in order:
barcode, then model, using the site's search URL, then a search form on the site
origin, then the origin sitemap. A page is kept only when its barcode or model matches
the product. One match proposes a ``cst_listing_seed`` row (status ``proposed``) and
remembers the URL. It does not create a ``customer_listing``.
URL-less feed proposals are enriched in place. Each run searches at most 25 products
per customer/site and keeps its last product id in the shared run-state store; the
next run resumes there, wrapping after the catalogue has been visited.

Every request goes through the shared per-site fetch policy (``site_fetch``), the same
rules the listing poll uses: the site's ``rate_limit_seconds`` spacing (default 5 s), no
request to a site paused by an earlier 403/429, a 403/429 pauses the site and ends its
search for this run (the product being searched is rolled back and searched again next
run), and a run stops starting requests after the shared time budget.

A bulk run gives each (customer, site) pair a share of the discovery budget, keeping a
search floor for every later pair, so one slow pair cannot leave a later pair with no
time. The pairs still form one fixed cycle (customer id, then the customer's site
order). A pair whose share was below its floor, or that got no request, is the next
run's start; otherwise the first pair the budget cut short. When that start is the pair
this run began with, the next run moves on one pair, so a pair cut short every time
cannot keep first place (``discovery:<tenant>:rotation`` in the run-state store). A dry
run (``apply=False``) does not move the rotation. ``autoconfigure_sites`` rotates the
tenants of a scheduled run the same way. A confirm run names one customer and one site
and gives that pair the whole budget.

An empty adapter is set to the general HTML reader after a corroborated page. Price,
stock, the page seller, and the buy box are stored on the proposal for the steward.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar
from hashlib import sha256
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.cst_listing_seed import CstListingSeed
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.listing_capture import CustomerListing
from app.models.listing_link import (
    LINK_CONFIRMED,
    LINK_REJECTED,
    QUEUE_OPEN,
    ListingLink,
    ListingLinkQueue,
)
from app.models.listing_site import ListingSite
from app.services.customer_reporting import reporting_customer_clauses
from app.services.listing_capture.adapters import configured_adapter
from app.services.listing_capture.adapters.html_page import ADAPTER_KEY as HTML_PAGE_ADAPTER
from app.services.listing_capture.adapters.html_page import parse as parse_html
from app.services.listing_capture.adapters.html_page import seller_or_first_party
from app.services.listing_capture.identity import (
    barcode_key,
    catalogue_corroboration,
    corroboration,
    model_key,
    page_facts_from_html,
    page_facts_from_json,
    product_barcodes,
    product_models,
)
from app.services.listing_capture.links import confirmed_link, queue_case, remember_link
from app.services.listing_capture.site_fetch import (
    STOP_TIME_LIMIT,
    FetchPolicy,
    SiteFetchGate,
    default_fetch_policy,
    site_spacing_seconds,
)
from app.services.listing_capture.site_pause import load_run_state, save_run_state
from app.services.listing_capture.sites import (
    SITE_KEY_RE,
    create_site,
    site_config_from_row,
    update_site,
)
from app.services.listing_capture.web_discovery.matching import HOW_ARTICLE_CODE, ArticleCodeIndex

ACTOR = "listing-discovery"
REASON_NO_SITE_KEY = "no_site_key"
REASON_NO_CATALOGUE = "no_catalogue_products"
REASON_NO_FETCH = "no_live_fetch"
REASON_NO_SEARCH = "no_search_url"
REASON_NOT_FOUND = "not_found_on_site"
REASON_AMBIGUOUS = "ambiguous"
REASON_READER = "reader_not_configured"
REASON_NO_IDENTITY = "no_barcode_or_model"
REASON_PAUSED = "site_paused"
REASON_TIME_LIMIT = "time_limit"
REASON_ROBOTS = "robots_blocked"
REASON_BOT_CHECK = "bot_check"
REASON_SCRIPT_PAGE = "script_page"
_PATTERN_FIELDS = ("search_url_pattern", "product_url_pattern", "details_url_pattern")
_HUMAN_CHECK_MARKERS = (
    "are you a human",
    "press and hold",
    "anomaly-modal",
    "challenge-form",
    "anomaly.js",
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_REDIRECT_HOPS = 5
# One product search needs a few spaced requests. A bulk share below this cannot
# finish a product, so the cursor never moves.
_PAIR_SEARCH_FLOOR_SECONDS = 8.0

_HttpGet = Callable[[str], tuple[int, str]]
_SELLER_NAME = re.compile(
    r'"seller"\s*:\s*\{[^{}]*?"(?:name|display_name)"\s*:\s*"((?:\\.|[^"\\])*)"',
    re.IGNORECASE,
)
_SEED_URL_KEYS = ("origin", "domain", "website", "homepage")
_COPY_FIELDS = (
    "display_name",
    "adapter_key",
    "product_url_pattern",
    "page_id_pattern",
    "search_url_pattern",
    "details_url_pattern",
    "first_party_seller",
    "rate_limit_seconds",
)
# Tenant locale for Babel prices, and robots rules for the run. Unset locale keeps price-parser.
_PRICE_LOCALE: ContextVar[str | None] = ContextVar("cip_discovery_price_locale", default=None)
_ROBOTS: ContextVar[dict[str, Any] | None] = ContextVar("cip_discovery_robots", default=None)
# Set when a fetch is refused before it is sent (time budget). A 403/429 is sent, so it does not set this.
# A mutable box, not a bool: the page fetch runs in a worker thread whose context is a copy,
# so assigning the ContextVar there never reaches this thread. Mutating the box does.
_FETCH_CUT_SHORT: ContextVar[dict[str, bool] | None] = ContextVar(
    "cip_discovery_fetch_cut", default=None
)
# Identity queries (barcode, then model) all ran. A later sitemap fetch may still be cut short.
_IDENTITY_SEARCH_DONE: ContextVar[bool] = ContextVar("cip_discovery_identity_done", default=False)
# Sitemap pages corroborated per product after identity search finds nothing.
_SITEMAP_CORROBORATE = 8
_SITEMAP_TOKEN_MIN = 4
_SITEMAP_CHILD_CAP = 16
_SITEMAP_DOC_CAP = 24
_PRODUCT_PATH = re.compile(r"/(?:p|products?|dp|items?)/", re.IGNORECASE)
# Set when a hop or a stored pattern is refused by robots.txt. A mutable box, same reason
# as ``_FETCH_CUT_SHORT``: the page fetch can run in a worker thread.
_ROBOTS_BLOCKED: ContextVar[dict[str, bool] | None] = ContextVar(
    "cip_discovery_robots_blocked", default=None
)
# True when a sitemap response parsed as a sitemap document during this product search.
_SITEMAP_READ: ContextVar[dict[str, bool] | None] = ContextVar(
    "cip_discovery_sitemap_read", default=None
)
# Parsed sitemap page URLs keyed by origin, reused for later products on the same site.
_SITEMAP_CACHE: ContextVar[dict[str, tuple[list[str], bool]] | None] = ContextVar(
    "cip_discovery_sitemap_cache", default=None
)
# Sitemap candidate pages kept so later products reuse them.
_SITEMAP_PAGE_CACHE: ContextVar[OrderedDict[str, tuple[int, str]] | None] = ContextVar(
    "cip_discovery_sitemap_page_cache", default=None
)
_SITEMAP_PAGE_CACHE_CAP = 32
# Search and product bodies that CIP cannot read. A mutable box, same reason as
# ``_FETCH_CUT_SHORT``: the page fetch can run in a worker thread.
_UNREAD_PAGES: ContextVar[dict[str, int | bool] | None] = ContextVar(
    "cip_discovery_unread_pages", default=None
)


def discover_reporting_customers(
    session: Session,
    *,
    tenant_id: str | None = None,
    http_get: _HttpGet | None = None,
    apply: bool = True,
    product_limit: int = 25,
    run_store=None,
    fetch_policy: FetchPolicy | None = None,
    only_customer_id: int | None = None,
    only_site_key: str | None = None,
) -> dict[str, Any]:
    """Propose listings for reporting customers. ``apply=False`` does not write.

    ``fetch_policy`` carries the pause store, clock, sleep and time budget for this run
    (default: the app pause store, real time, 10 min). A bulk run splits that budget
    across pairs. ``only_customer_id`` and ``only_site_key`` limit the run to one pair.
    """
    if product_limit < 1:
        raise ValueError("product_limit must be positive")
    policy = None
    if http_get is not None:
        policy = fetch_policy if fetch_policy is not None else default_fetch_policy()
    entries: list[dict[str, Any]] = []
    for tid in _tenant_ids(session, tenant_id):
        locale_token = _PRICE_LOCALE.set(_configured_locale(session, tid))
        robots_token = _ROBOTS.set({})
        sitemap_cache_token = _SITEMAP_CACHE.set({})
        sitemap_page_token = _SITEMAP_PAGE_CACHE.set(OrderedDict())
        try:
            _discover_tenant(
                session,
                tid,
                entries,
                http_get=http_get,
                apply=apply,
                product_limit=product_limit,
                run_store=run_store,
                policy=policy,
                only_customer_id=only_customer_id,
                only_site_key=only_site_key,
            )
        finally:
            _PRICE_LOCALE.reset(locale_token)
            _ROBOTS.reset(robots_token)
            _SITEMAP_CACHE.reset(sitemap_cache_token)
            _SITEMAP_PAGE_CACHE.reset(sitemap_page_token)
    return {"customers": entries}


def _discover_tenant(
    session: Session,
    tid: str,
    entries: list[dict[str, Any]],
    *,
    http_get: _HttpGet | None,
    apply: bool,
    product_limit: int,
    run_store: Any,
    policy: FetchPolicy | None,
    only_customer_id: int | None = None,
    only_site_key: str | None = None,
) -> None:
    pairs = [
        (config, customer)
        for config, customer in _reporting_customers(session, tid)
        if str(customer.tenant_id) == tid
    ]
    pairs.extend(
        _matrix_extra_pairs(session, tid, {int(customer.id) for _config, customer in pairs})
    )
    if only_customer_id is not None:
        pairs = [
            (config, customer)
            for config, customer in pairs
            if int(customer.id) == int(only_customer_id)
        ]
    scoped = only_customer_id is not None or bool(only_site_key)
    rotate = apply and policy is not None and not scoped
    rotation_key = f"discovery:{tid}:rotation"
    plans: list[dict[str, Any]] = []
    units: list[tuple[int, str]] = []
    for config, customer in pairs:
        seed = _seed(config)
        plan: dict[str, Any] = {
            "customer": customer,
            "seed": seed,
            "keys": [],
            "sites": {},
            "entry": None,
        }
        try:
            keys = _site_keys(
                session, tenant_id=tid, customer_id=int(customer.id), seed=seed
            )
            if only_site_key:
                keys = [key for key in keys if key == only_site_key]
            plan["keys"] = keys
        except Exception as exc:
            plan["entry"] = _failed_entry(customer, tid, exc)
        if plan["entry"] is None and not plan["keys"]:
            plan["entry"] = _entry(
                customer_id=int(customer.id),
                tenant_id=tid,
                site_key=None,
                reason=REASON_NO_SITE_KEY,
            )
        plan["own_site"] = bool(_seed_origin(seed)) and not bool(
            str(seed.get("marketplace") or "").strip()
        )
        plans.append(plan)
        units.extend((len(plans) - 1, key) for key in plan["keys"])
    if rotate:
        units = _rotated_units(units, plans, load_run_state(rotation_key, store=run_store) or {})
    cut_short: dict[str, Any] | None = None
    unreached: dict[str, Any] | None = None
    started: tuple[int, str] | None = None
    for position, (index, key) in enumerate(units):
        plan = plans[index]
        if plan["entry"] is not None:
            continue
        customer = plan["customer"]
        if started is None:
            started = (int(customer.id), key)
        pair_policy = policy
        share = None
        floor = None
        if policy is not None and not scoped:
            remaining_keys = [
                later_key
                for later_index, later_key in units[position:]
                if plans[later_index]["entry"] is None
            ]
            share = _pair_share_seconds(
                policy, remaining_keys=remaining_keys, session=session, tenant_id=tid
            )
            floor = _pair_floor_seconds(session, tid, key)
            pair_policy = policy.fork()
            pair_policy.time_limit_seconds = share
        if share is not None and share <= 0:
            site_row = _site_entry(
                key,
                reason=REASON_TIME_LIMIT,
                fetch={"stopped": REASON_TIME_LIMIT, "requests": 0},
            )
        else:
            try:
                with session.begin_nested():
                    site_row = _discover_site(
                        session,
                        customer=customer,
                        site_key=key,
                        seed=plan["seed"],
                        own_site=plan["own_site"],
                        http_get=http_get,
                        apply=apply,
                        product_limit=product_limit,
                        run_store=run_store,
                        policy=pair_policy,
                    )
            except Exception as exc:
                plan["entry"] = _failed_entry(customer, tid, exc)
                continue
        plan["sites"][key] = site_row
        requests = int(((site_row.get("fetch") or {}).get("requests") or 0))
        underserved = share is not None and floor is not None and share < floor
        if unreached is None and (
            underserved or (_site_time_limited(site_row) and requests == 0)
        ):
            unreached = {"customer_id": int(customer.id), "site_key": key}
        elif cut_short is None and _site_time_limited(site_row):
            cut_short = {"customer_id": int(customer.id), "site_key": key}
    if rotate:
        save_run_state(
            rotation_key,
            _next_rotation_pair(units, plans, started, unreached, cut_short),
            store=run_store,
        )
    for plan in plans:
        if plan["entry"] is None:
            plan["entry"] = _customer_entry(
                plan["customer"], [plan["sites"][k] for k in plan["keys"]]
            )
        entries.append(plan["entry"])


def _failed_entry(customer: DimCustomer, tenant_id: str, exc: Exception) -> dict[str, Any]:
    return _entry(
        customer_id=int(customer.id),
        tenant_id=tenant_id,
        site_key=None,
        reason="discovery_failed",
        detail=type(exc).__name__,
    )


def _pair_floor_seconds(session: Session, tenant_id: str, site_key: str) -> float:
    row = _load_site(session, tenant_id, site_key)
    spacing = site_spacing_seconds(
        getattr(row, "rate_limit_seconds", None) if row is not None else None
    )
    return max(spacing * 4.0, _PAIR_SEARCH_FLOOR_SECONDS)


def _pair_share_seconds(
    policy: FetchPolicy,
    *,
    remaining_keys: list[str],
    session: Session,
    tenant_id: str,
) -> float:
    """Unused time carries forward. Each remaining pair keeps its own search floor."""
    left = max(float(policy.time_left()), 0.0)
    if len(remaining_keys) <= 1:
        return left
    floors = [_pair_floor_seconds(session, tenant_id, key) for key in remaining_keys]
    my_floor = floors[0]
    reserve = sum(floors[1:])
    if left >= my_floor + reserve:
        fair = left / len(floors)
        return min(max(fair, my_floor), left - reserve)
    if left >= my_floor:
        return my_floor
    return left


def _next_rotation_pair(
    units: list[tuple[int, str]],
    plans: list[dict[str, Any]],
    started: tuple[int, str] | None,
    unreached: dict[str, Any] | None,
    cut_short: dict[str, Any] | None,
) -> dict[str, Any]:
    """The pair the next bulk run starts at.

    Prefer a pair that got no search floor. When that pair is the one this run started
    with, move on one pair so it cannot keep first place.
    """
    chosen = unreached or cut_short
    if chosen is None or started is None:
        return {"customer_id": 0, "site_key": ""}
    if (
        int(chosen["customer_id"]) == started[0]
        and str(chosen["site_key"]) == started[1]
        and len(units) > 1
    ):
        index, key = units[1]
        return {"customer_id": int(plans[index]["customer"].id), "site_key": key}
    return chosen


def _rotated_units(
    units: list[tuple[int, str]], plans: list[dict[str, Any]], state: dict[str, Any]
) -> list[tuple[int, str]]:
    """The cycle of (customer, site) pairs, starting at the pair the budget last cut short.

    If that pair no longer exists, start at the next pair after it in the cycle.
    """
    start_customer = int(state.get("customer_id") or 0)
    start_key = str(state.get("site_key") or "")
    if start_customer <= 0 or not units:
        return units
    for position, (index, key) in enumerate(units):
        if int(plans[index]["customer"].id) == start_customer and key == start_key:
            return units[position:] + units[:position]
    for position, (index, _key) in enumerate(units):
        if int(plans[index]["customer"].id) > start_customer:
            return units[position:] + units[:position]
    return units


def _site_time_limited(site_row: dict[str, Any] | None) -> bool:
    return ((site_row or {}).get("fetch") or {}).get("stopped") == REASON_TIME_LIMIT


def _time_limited(entry: dict[str, Any]) -> bool:
    """True when the shared time budget cut one of this customer's sites short."""
    return any(_site_time_limited(site) for site in entry.get("sites") or [])


def _customer_entry(customer: DimCustomer, site_rows: list[dict[str, Any]]) -> dict[str, Any]:
    tenant_id = str(customer.tenant_id)
    ready = [
        row
        for row in site_rows
        if row["reader_ready"] and row["proposed_listings"] + row["watched_listings"] > 0
    ]
    reason = None if ready else _first_reason(site_rows)
    return _entry(
        customer_id=int(customer.id),
        tenant_id=tenant_id,
        site_key=site_rows[0]["site_key"],
        reason=reason,
        reader=site_rows[0]["reader"],
        reader_ready=any(row["reader_ready"] for row in site_rows),
        proposed_listings=sum(int(row["proposed_listings"]) for row in site_rows),
        proposed_created=sum(int(row["proposed_created"]) for row in site_rows),
        watched_listings=sum(int(row["watched_listings"]) for row in site_rows),
        sites=site_rows,
    )


def _discover_site(
    session: Session,
    *,
    customer: DimCustomer,
    site_key: str,
    seed: dict[str, Any],
    own_site: bool,
    http_get: _HttpGet | None,
    apply: bool,
    product_limit: int,
    run_store=None,
    policy: FetchPolicy | None = None,
) -> dict[str, Any]:
    from app.services.listing_capture.autoconfig import _seed_seller, _seller_present

    tenant_id = str(customer.tenant_id)
    seed_marketplace = str(seed.get("marketplace") or "").strip()
    confirmed_domain = _confirmed_domain(
        session, tenant_id=tenant_id, customer_id=int(customer.id), site_key=site_key
    )
    seed = _seed_with_confirmed_domain(
        session, tenant_id=tenant_id, customer_id=int(customer.id), site_key=site_key, seed=seed
    )
    # Own-site is per site key. A confirmed shop must not mark this customer's other
    # sites as own, or the customer name would be saved as that other site's seller.
    if not own_site and confirmed_domain and not seed_marketplace:
        own_site = True
    row = _load_site(session, tenant_id, site_key)
    # Reject malformed seller data before discovery writes in its own savepoint.
    # Autoconfiguration keeps an existing customer seller without re-reading the seed.
    if not _seller_present(row, int(customer.id)):
        _seed_seller(seed)
    if row is None and apply:
        display = _display_name(seed, site_key)
        row = create_site(
            session,
            tenant_id=tenant_id,
            site_key=site_key,
            fields={"display_name": display},
            actor=ACTOR,
        )
    if row is None:
        return _site_entry(site_key, reason=REASON_NO_SITE_KEY)
    gate = None
    gated_get = http_get
    if http_get is not None:
        gate = SiteFetchGate(
            site_key=site_key,
            spacing_seconds=site_spacing_seconds(row.rate_limit_seconds),
            policy=policy if policy is not None else default_fetch_policy(),
        )
        if gate.check_pause():
            if apply:
                _copy_seed_fields(session, row, seed, http_get=None, skip_patterns=True)
                row = _load_site(session, tenant_id, site_key) or row
            return _site_entry(
                site_key,
                reason=REASON_PAUSED,
                reader=_reader_name(row),
                reader_ready=_reader_ready(row),
                fetch=gate.summary(),
            )
        _ROBOTS_BLOCKED.set({"blocked": False})
        _FETCH_CUT_SHORT.set({"cut": False})
        _UNREAD_PAGES.set(
            {
                "bot_check": False,
                "search_bot_check": False,
                "script_pages": 0,
                "readable_pages": 0,
            }
        )
        raw_get = http_get
        bound_get = gate.bind(raw_get)

        def gated_get(url: str, headers: dict[str, str] | None = None):
            before_requests = gate.requests
            before_stopped = gate.stopped
            result = bound_get(url, headers) if headers else bound_get(url)
            # Refused before send: the request was not made. A 403/429 increments requests first.
            if (
                gate.stopped is not None
                and gate.stopped != before_stopped
                and gate.requests == before_requests
            ):
                box = _FETCH_CUT_SHORT.get()
                if box is not None:
                    box["cut"] = True
            return result

    if row is not None and apply:
        _copy_seed_fields(session, row, seed, http_get=gated_get)
        if (
            own_site
            and _blank(row.first_party_seller)
            and not _seller_present(row, int(customer.id))
        ):
            _safe_update(session, row, {"first_party_seller": str(customer.name or "").strip()})
        row = _load_site(session, tenant_id, site_key) or row
    product_ids = _catalogue_product_ids(session, tenant_id=tenant_id, customer_id=int(customer.id))
    if not product_ids:
        return _site_entry(
            site_key,
            reason=REASON_NO_CATALOGUE,
            reader=_reader_name(row),
            reader_ready=_reader_ready(row),
        )
    if http_get is None:
        return _site_entry(
            site_key,
            reason=REASON_NO_FETCH,
            reader=_reader_name(row),
            reader_ready=_reader_ready(row),
        )
    http_get = gated_get

    proposed = 0
    created = 0
    watched = 0
    reasons: list[str] = []
    searched = 0
    cursor_key = f"discovery:{tenant_id}:{int(customer.id)}:{int(row.id)}"
    previous = load_run_state(cursor_key, store=run_store) or {}
    after = int(previous.get("after_product_id") or 0)
    ordered = sorted(set(product_ids))
    resumed = [pid for pid in ordered if pid > after]
    remaining = resumed or ordered
    last_product_id = after if resumed else 0
    sitemap_hit_ids: set[int] | None = None
    proposed_now: set[int] = set()
    sitemap_origin = _origin_text(
        (row.search_url_pattern or "").strip()
        or _seed_origin(seed)
        or (row.product_url_pattern or "")
    )
    for product_id in remaining:
        if searched >= product_limit:
            break
        previous_product_id = last_product_id
        last_product_id = product_id
        if product_id in proposed_now:
            continue
        recover_listing = None
        if _has_listing(
            session, customer_id=int(customer.id), site_key=site_key, product_id=product_id
        ):
            recover_listing = _dead_listing_for_recovery(
                session, customer_id=int(customer.id), site_key=site_key, product_id=product_id
            )
            if recover_listing is None:
                watched += 1
                continue
        if recover_listing is None and _queue_exists(session, site_id=int(row.id), product_id=product_id):
            reasons.append(REASON_AMBIGUOUS)
            continue
        if recover_listing is not None and _queue_exists(session, site_id=int(row.id), product_id=product_id):
            continue
        proposal = _proposed_seed(
            session, customer_id=int(customer.id), site_key=site_key, product_id=product_id
        )
        if recover_listing is None and proposal is not None and str((proposal.raw_json or {}).get("url") or "").strip():
            proposed += 1
            proposed_now.add(product_id)
            continue
        product = session.get(DimProduct, product_id)
        if not isinstance(product, DimProduct) or str(product.tenant_id) != tenant_id:
            continue
        if not product_barcodes(product) and not product_models(product):
            reasons.append(REASON_NO_IDENTITY)
            continue
        if not gate.can_send():
            last_product_id = previous_product_id
            break
        if sitemap_hit_ids is None:
            allow_fallback = True
        else:
            later_token_hit = any(
                pid in sitemap_hit_ids
                and pid not in proposed_now
                and not _product_already_handled(
                    session,
                    customer_id=int(customer.id),
                    site_key=site_key,
                    site_id=int(row.id),
                    product_id=pid,
                )
                for pid in remaining
                if pid > product_id
            )
            allow_fallback = product_id not in sitemap_hit_ids and not later_token_hit
        # A refusal or the time budget can cut a search short; its partial result must not
        # be written (it would look like "not found"), so each search has its own savepoint.
        savepoint = session.begin_nested() if apply else None
        _IDENTITY_SEARCH_DONE.set(False)
        _FETCH_CUT_SHORT.set({"cut": False})
        try:
            outcome = _find_and_propose(
                session,
                customer=customer,
                product=product,
                row=row,
                seed=seed,
                http_get=http_get,
                apply=apply,
                allow_fallback=allow_fallback,
                recover_listing=recover_listing,
            )
        except Exception:
            if savepoint is not None and savepoint.is_active:
                savepoint.rollback()
            raise
        identity_done = _IDENTITY_SEARCH_DONE.get()
        # A pause, or a time limit that cut the identity search itself, must not be stored as
        # "not found". A time limit that lands on a later sitemap fetch leaves the finished
        # identity search in place and stops the run before the next product.
        if gate.stopped is not None and (gate.stopped != STOP_TIME_LIMIT or not identity_done):
            if savepoint is not None and savepoint.is_active:
                savepoint.rollback()
            last_product_id = previous_product_id
            row = _load_site(session, tenant_id, site_key) or row
            break
        if savepoint is not None and savepoint.is_active:
            savepoint.commit()
        searched += 1
        if sitemap_hit_ids is None and sitemap_origin:
            cached_locs = _cached_sitemap_locs(sitemap_origin)
            if cached_locs is not None:
                sitemap_hit_ids = _sitemap_token_hit_ids_from_locs(
                    session,
                    remaining,
                    locs=cached_locs,
                    origin=sitemap_origin,
                    tenant_id=tenant_id,
                    customer_id=int(customer.id),
                    site_key=site_key,
                    site_id=int(row.id),
                )
        row = _load_site(session, tenant_id, site_key) or row
        extra_created, extra_ids = _propose_cached_pages_for_other_products(
            session,
            customer=customer,
            row=row,
            remaining=remaining,
            current_product_id=product_id,
            tenant_id=tenant_id,
            site_key=site_key,
            http_get=http_get,
            apply=apply,
            already_proposed=proposed_now,
        )
        created += extra_created
        proposed += len(extra_ids)
        proposed_now.update(extra_ids)
        if outcome["created"]:
            created += 1
            proposed += 1
            proposed_now.add(product_id)
        elif outcome["proposed"]:
            proposed += 1
            proposed_now.add(product_id)
        elif outcome["reason"]:
            reasons.append(str(outcome["reason"]))
        elif _robots_were_blocked():
            reasons.append(REASON_ROBOTS)
        if gate.stopped is not None:
            break
    next_after = last_product_id if last_product_id < remaining[-1] else 0
    if apply:
        save_run_state(cursor_key, {"after_product_id": next_after}, store=run_store)
    ready = _reader_ready(row)
    reason = None
    if gate.stopped == "site_paused":
        reason = REASON_PAUSED
    elif proposed + watched == 0:
        fallback = REASON_TIME_LIMIT if gate.stopped else REASON_NOT_FOUND
        if not reasons and _robots_were_blocked() and gate.stopped is None:
            fallback = REASON_ROBOTS
        reason = reasons[0] if reasons else fallback
        if REASON_ROBOTS in reasons and gate.stopped is None:
            reason = REASON_ROBOTS
        unread = _unread_site_reason()
        if unread and reason in {None, REASON_NOT_FOUND, REASON_NO_SEARCH}:
            reason = unread
        if REASON_BOT_CHECK in reasons:
            reason = REASON_BOT_CHECK
        elif REASON_SCRIPT_PAGE in reasons and reason in {None, REASON_NOT_FOUND, REASON_NO_SEARCH}:
            reason = REASON_SCRIPT_PAGE
        if (
            _robots_were_blocked()
            and gate.stopped is None
            and reason in {None, REASON_NOT_FOUND, REASON_NO_SEARCH}
            and (_readable_page_count() == 0 or _product_robots_refused())
        ):
            reason = REASON_ROBOTS
    elif not ready:
        reason = REASON_READER
    return _site_entry(
        site_key,
        reason=reason,
        reader=_reader_name(row),
        reader_ready=ready,
        proposed_listings=proposed,
        proposed_created=created,
        watched_listings=watched,
        next_after_product_id=next_after or None,
        fetch=gate.summary(),
    )


def _find_and_propose(
    session: Session,
    *,
    customer: DimCustomer,
    product: DimProduct,
    row: ListingSite,
    seed: dict[str, Any],
    http_get: _HttpGet,
    apply: bool,
    allow_fallback: bool = True,
    recover_listing: CustomerListing | None = None,
) -> dict[str, Any]:
    config = site_config_from_row(row).for_customer(int(customer.id))
    codes = _article_codes(session, customer)
    review_listing_id = int(recover_listing.id) if recover_listing is not None else None
    remembered = confirmed_link(session, int(row.id), int(product.id))
    if remembered is not None:
        captured = (
            _capture_url(config, remembered.url, http_get, product, session=session, codes=codes)
            or {}
        )
        remembered_url = str(captured.get("url") or remembered.url)
        if recover_listing is not None:
            if (
                captured.get("corroboration")
                and _complete_capture(captured)
                and remembered_url == recover_listing.url
            ):
                return {"created": False, "proposed": False, "reason": None}
        else:
            if not captured.get("corroboration"):
                return {"created": False, "proposed": False, "reason": _unread_or_not_found()}
            if not _complete_capture(captured):
                if apply:
                    queue_case(
                        session,
                        site=config,
                        product_id=int(product.id),
                        customer_id=int(customer.id),
                        listing_id=None,
                        reason="capture_incomplete",
                        candidates=[{"url": remembered_url}],
                        evidence={k: captured.get(k) for k in ("price", "availability", "seller")},
                    )
                return {"created": False, "proposed": False, "reason": "capture_incomplete"}
            created = _store_proposal(
                session,
                customer=customer,
                product=product,
                row=row,
                captured=captured,
                apply=apply,
            )
            return {"created": created, "proposed": True, "reason": None}

    stored_search = (row.search_url_pattern or "").strip()
    search_pattern = stored_search or _discover_search_pattern(config, seed, http_get)
    search_blocked = False
    origin_hint = search_pattern or stored_search
    if search_pattern and _pattern_blocked_by_robots(http_get, search_pattern):
        if _fetch_cut_short():
            return {"created": False, "proposed": False, "reason": None}
        # Search is refused. Keep the stored pattern unused and try the sitemap.
        search_blocked = True
        search_pattern = ""
    elif search_pattern and apply and _blank(row.search_url_pattern):
        _safe_update(session, row, {"search_url_pattern": search_pattern})
        row = _load_site(session, str(row.tenant_id), str(row.site_key)) or row
        config = site_config_from_row(row).for_customer(int(customer.id))
    sitemap_box = {"read": False}
    sitemap_token = _SITEMAP_READ.set(sitemap_box)
    try:
        candidates = _search_candidates(
            config,
            product,
            search_pattern or "",
            seed,
            http_get,
            origin_hint=origin_hint,
            search_blocked=search_blocked,
            allow_fallback=allow_fallback,
            known_urls=_known_listing_urls(
                session,
                customer_id=int(customer.id),
                site_key=str(row.site_key),
                site_id=int(row.id),
            ),
            session=session,
            codes=codes,
        )
    finally:
        _SITEMAP_READ.reset(sitemap_token)
    if not candidates and search_blocked:
        if sitemap_box.get("read"):
            return {"created": False, "proposed": False, "reason": _unread_or_not_found()}
        return {"created": False, "proposed": False, "reason": REASON_ROBOTS}
    if not candidates and _robots_were_blocked():
        return {"created": False, "proposed": False, "reason": REASON_ROBOTS}
    if not candidates and not search_pattern:
        unread = _unread_site_reason()
        if unread:
            return {"created": False, "proposed": False, "reason": unread}
        return {"created": False, "proposed": False, "reason": REASON_NO_SEARCH}
    corroborated = [item for item in candidates if item.get("corroboration")]
    rejected = _rejected_urls(session, int(row.id), int(product.id))
    corroborated = [item for item in corroborated if item["url"] not in rejected]
    if len(corroborated) > 1:
        if apply:
            queue_case(
                session,
                site=config,
                product_id=int(product.id),
                customer_id=int(customer.id),
                listing_id=review_listing_id,
                reason=REASON_AMBIGUOUS,
                candidates=[{"url": item["url"]} for item in corroborated[:8]],
                evidence={"stock_code": None},
            )
        return {"created": False, "proposed": False, "reason": REASON_AMBIGUOUS}
    if len(corroborated) != 1:
        open_candidates = [
            item
            for item in candidates
            if item["url"] not in rejected and item.get("reviewable")
        ]
        if apply and open_candidates:
            queue_case(
                session,
                site=config,
                product_id=int(product.id),
                customer_id=int(customer.id),
                listing_id=review_listing_id,
                reason=REASON_NOT_FOUND,
                candidates=[{"url": item["url"]} for item in open_candidates[:8]],
                evidence={},
            )
        return {"created": False, "proposed": False, "reason": _unread_or_not_found()}
    found = corroborated[0]
    if not found.get("price") or not found.get("availability") or not found.get("seller"):
        if apply:
            queue_case(
                session,
                site=config,
                product_id=int(product.id),
                customer_id=int(customer.id),
                listing_id=review_listing_id,
                reason="capture_incomplete",
                candidates=[{"url": found["url"]}],
                evidence={k: found.get(k) for k in ("price", "availability", "seller")},
            )
        return {"created": False, "proposed": False, "reason": "capture_incomplete"}
    if apply and _blank(row.adapter_key):
        fields: dict[str, Any] = {"adapter_key": HTML_PAGE_ADAPTER}
        fields.update(
            _patterns_allowed(
                http_get, _patterns_for(found["url"], str(found.get("token") or ""))
            )
        )
        _safe_update(session, row, fields)
        row = _load_site(session, str(row.tenant_id), str(row.site_key)) or row
    if recover_listing is not None:
        if str(found.get("url") or "") == recover_listing.url:
            return {"created": False, "proposed": False, "reason": None}
        if apply:
            outcome = queue_case(
                session,
                site=config,
                product_id=int(product.id),
                customer_id=int(customer.id),
                listing_id=int(recover_listing.id),
                reason="changed_destination",
                candidates=[{"url": found["url"]}],
                evidence={k: found.get(k) for k in ("price", "availability", "seller", "corroboration")},
            )
            if outcome != "saved":
                return {"created": False, "proposed": False, "reason": outcome}
        return {"created": False, "proposed": True, "reason": None}
    created = _store_proposal(
        session, customer=customer, product=product, row=row, captured=found, apply=apply
    )
    return {"created": created, "proposed": True, "reason": None}


def _article_codes(session: Session, customer: DimCustomer) -> ArticleCodeIndex | None:
    if not isinstance(session, Session):
        return None
    return ArticleCodeIndex.load(session, str(customer.tenant_id), int(customer.id))


def _store_proposal(
    session: Session,
    *,
    customer: DimCustomer,
    product: DimProduct,
    row: ListingSite,
    captured: dict[str, Any],
    apply: bool,
) -> bool:
    if not apply or not _complete_capture(captured):
        return False
    # Search tokens (especially digit-stripped models) are not page identities.
    # Hash the full URL, not a truncated prefix; keep different catalogue products distinct.
    external_id = (
        f"discovery:{int(product.id)}:{sha256(str(captured['url']).encode('utf-8')).hexdigest()}"
    )
    existing = session.scalar(
        select(CstListingSeed.id).where(
            CstListingSeed.customer_id == int(customer.id),
            CstListingSeed.marketplace == str(row.site_key),
            CstListingSeed.external_id == external_id,
        )
    )
    config = site_config_from_row(row).for_customer(int(customer.id))
    remembered = remember_link(
        session,
        site=config,
        product_id=int(product.id),
        url=str(captured["url"]),
        status=LINK_CONFIRMED,
        evidence={"corroboration": captured.get("corroboration"), "source": ACTOR},
        actor=ACTOR,
    )
    if remembered is None:
        return False
    if existing is not None:
        return False
    proposal = _proposed_seed(
        session,
        customer_id=int(customer.id),
        site_key=str(row.site_key),
        product_id=int(product.id),
    )
    created = proposal is None
    evidence = {
        "source": ACTOR,
        "url": captured.get("url"),
        "price": captured.get("price"),
        "availability": captured.get("availability"),
        "seller": captured.get("seller"),
        "buy_box": captured.get("buy_box"),
        "marketplace_sellers": captured.get("marketplace_sellers") or [],
        "corroboration": captured.get("corroboration"),
    }
    if proposal is not None:
        # Enrich the feed proposal in place, preserving its external id and import evidence.
        proposal.raw_json = {**(proposal.raw_json or {}), **evidence}
    else:
        proposal = CstListingSeed(
            customer_id=int(customer.id),
            marketplace=str(row.site_key),
            external_id=external_id,
            product_id=int(product.id),
            status="proposed",
            raw_json=evidence,
        )
    session.add(proposal)
    session.flush()
    return created


def _fetch_cut_short() -> bool:
    box = _FETCH_CUT_SHORT.get()
    return bool(box and box.get("cut"))


def _search_candidates(
    config: Any,
    product: DimProduct,
    search_pattern: str,
    seed: dict[str, Any],
    http_get: _HttpGet,
    *,
    origin_hint: str | None = None,
    search_blocked: bool = False,
    allow_fallback: bool = True,
    known_urls: list[str] | None = None,
    session: Session | None = None,
    codes: ArticleCodeIndex | None = None,
) -> list[dict[str, Any]]:
    # The customer's own article code is what its site search knows best after the barcode.
    own_codes = [code.upper() for code in codes.codes_for(int(product.id))] if codes else []
    queries = _identity_queries(product)
    queries = [
        *[item for item in queries if item[0] == "barcode"],
        *[(HOW_ARTICLE_CODE, code) for code in own_codes],
        *[item for item in queries if item[0] != "barcode"],
    ]
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    identity_cut = False
    if search_pattern and "{query}" in search_pattern:
        for _kind, query in queries:
            if _fetch_cut_short():
                identity_cut = True
                break
            status, body = _http(http_get, search_pattern.replace("{query}", quote(query, safe="")))
            if _fetch_cut_short():
                identity_cut = True
                break
            if status != 200 or not body:
                continue
            _note_search_body(body)
            for url in _urls_from_document(config, body, search_pattern, query):
                if url in seen:
                    continue
                seen.add(url)
                captured = _capture_url(
                    config, url, http_get, product, token=query, session=session, codes=codes
                )
                if captured is not None:
                    captured["reviewable"] = True
                    found.append(captured)
            if any(item.get("corroboration") for item in found):
                _IDENTITY_SEARCH_DONE.set(True)
                return found
    if not identity_cut and not _fetch_cut_short() and not search_blocked:
        _IDENTITY_SEARCH_DONE.set(True)
    if identity_cut:
        return found
    if not any(item.get("corroboration") for item in found):
        origin = _origin_text(
            _seed_origin(seed)
            or origin_hint
            or search_pattern
            or config.product_url_pattern
            or ""
        )
        tokens = [*_sitemap_hit_tokens(product), *own_codes]
        sitemap_urls = (
            _sitemap_urls(
                origin,
                tokens,
                http_get,
                page_id_pattern=getattr(config, "page_id_pattern", None),
                product_id=int(product.id),
                allow_fallback=allow_fallback,
                known_urls=known_urls,
            )
            if origin and tokens
            else []
        )
        for url in sitemap_urls:
            if _fetch_cut_short():
                break
            if url in seen:
                continue
            seen.add(url)
            token = next(
                (
                    item
                    for item in tokens
                    if item and len(item) >= _SITEMAP_TOKEN_MIN and item in url
                ),
                "",
            )
            captured = _capture_url(
                config,
                url,
                http_get,
                product,
                token=token or None,
                sitemap_page=True,
                session=session,
                codes=codes,
            )
            if captured is not None:
                captured["reviewable"] = bool(token)
                found.append(captured)
            if sum(1 for item in found if item.get("corroboration")) > 1:
                if search_blocked and not _fetch_cut_short():
                    _IDENTITY_SEARCH_DONE.set(True)
                return found
        if search_blocked and not _fetch_cut_short():
            _IDENTITY_SEARCH_DONE.set(True)
    return found


def _capture_url(
    config: Any,
    url: str,
    http_get: _HttpGet,
    product: DimProduct,
    token: str | None = None,
    *,
    sitemap_page: bool = False,
    session: Session | None = None,
    codes: ArticleCodeIndex | None = None,
    identity: str | None = None,
) -> dict[str, Any] | None:
    """Read one page for ``product``. ``identity`` is a decision the caller already made."""
    status, body = _sitemap_page_http(http_get, url) if sitemap_page else _http(http_get, url)
    if status != 200 or not body:
        return None
    data = _json_object(body)
    facts = page_facts_from_html(body)
    if data is not None:
        json_facts = page_facts_from_json(data)
        json_how = (
            catalogue_corroboration(
                session, str(product.tenant_id), product, json_facts, codes=codes, url=url
            )
            if session is not None
            else corroboration(json_facts, product)
        )
        if json_how:
            facts = json_facts
    how = identity or (
        catalogue_corroboration(
            session, str(product.tenant_id), product, facts, codes=codes, url=url
        )
        if session is not None
        else corroboration(facts, product)
    )
    _note_product_body(body, readable=how is not None)
    if how is None:
        return {"url": url, "corroboration": None, "token": token}
    parsed = parse_html(body, site=config, parser_version="discovery")
    availability = (
        parsed.availability if parsed.availability in {"in_stock", "out_of_stock"} else None
    )
    locale = _PRICE_LOCALE.get()
    if locale:
        from app.services.listing_capture.web_discovery.page_facts import (
            page_facts_from_html as locale_page_facts,
        )

        amount = locale_page_facts(body, url, locale=locale).price_amount
        price = float(amount) if amount is not None else None
    else:
        price = parsed.price if parsed.parse_status == "ok" else None
    # The seller of the offer that supplied the price (BACKLOG-226 item 4), not the first one.
    # An ambiguous page gives no seller rather than the own seller (Codex review of PR #104, B1).
    seller = seller_or_first_party(body, price, config.first_party_seller)
    sellers = _seller_names(body)
    if seller and seller not in sellers:
        sellers.insert(0, seller)
    used = token or (product_barcodes(product)[0] if product_barcodes(product) else "")
    return {
        "url": url,
        "corroboration": how,
        "token": barcode_key(used) or model_key(used) or used,
        "price": price,
        "availability": availability,
        "seller": seller,
        "marketplace_sellers": sellers,
        "buy_box": {"price": price, "availability": availability, "seller": seller},
    }


def _urls_from_document(config: Any, body: str, base: str, token: str) -> list[str]:
    data = _json_object(body)
    urls: list[str] = []
    if data is not None:
        from app.services.listing_capture.adapters.rest_buybox import product_url, search_hits

        for hit in search_hits(data):
            built = product_url(config, str(hit.get("page_id") or ""), slug=hit.get("slug"))
            if built:
                urls.append(built)
        if urls:
            return urls[:3]
    from app.services.listing_capture.web_discovery.document_parse import (
        absolute_url,
        document_links,
    )

    host = urlsplit(base).netloc.lower()
    ranked: list[tuple[int, str]] = []
    for href, navigation in document_links(body):
        absolute = absolute_url(base, href)
        if absolute is None or urlsplit(absolute).netloc.lower() != host:
            continue
        path = urlsplit(absolute).path
        product_link = bool(re.search(r"/(?:p|products?|dp|items?)/", path, re.IGNORECASE))
        if config.page_id_pattern:
            try:
                product_link = product_link or bool(re.search(config.page_id_pattern, absolute))
            except re.error:
                pass
        navigation = navigation or path.rstrip("/").lower() in {
            "",
            "/login",
            "/cart",
            "/account",
            "/contact",
            "/about",
            "/wishlist",
            "/checkout",
        }
        rank = (0 if product_link else 4 if navigation else 2) + (
            0 if token and token in absolute else 1
        )
        ranked.append((rank, absolute.split("#")[0]))
    ranked.sort(key=lambda item: item[0])
    return list(dict.fromkeys(url for _rank, url in ranked))[:3]


def _discover_search_pattern(config: Any, seed: dict[str, Any], http_get: _HttpGet) -> str | None:
    existing = (config.search_url_pattern or "").strip()
    if existing:
        return existing
    origin = _origin_text(_seed_origin(seed) or config.product_url_pattern or "")
    if not origin:
        return None
    status, body = _http(http_get, origin + "/")
    found = _search_form(body) if status == 200 and body else None
    if found is None:
        return None
    action, input_name = found
    target = urljoin(origin + "/", action) if action else origin + "/"
    parts = urlsplit(target)
    if not parts.scheme or not parts.netloc:
        return None
    piece = f"{input_name}={{query}}"
    named = re.compile(rf"(^|&){re.escape(input_name)}=[^&]*")
    current = parts.query or ""
    if named.search(current):
        query = named.sub(lambda match: f"{match.group(1)}{input_name}={{query}}", current, count=1)
    else:
        query = f"{current}&{piece}" if current else piece
    pattern = parts._replace(query=query).geturl()
    if "{query}" not in pattern:
        return None
    if _pattern_blocked_by_robots(http_get, pattern):
        if not _fetch_cut_short():
            _mark_robots_blocked()
        # Return the pattern so the caller can skip search and try the sitemap.
        # The caller must not store a robots-refused pattern.
        return pattern
    return pattern


def _search_form(body: str) -> tuple[str, str] | None:
    """The action and input name of the form that contains ``q``, ``query``, or ``search``."""
    from app.services.listing_capture.web_discovery.document_parse import search_form

    return search_form(body)


def _mark_sitemap_read() -> None:
    box = _SITEMAP_READ.get()
    if box is not None:
        box["read"] = True


def _sitemap_body_complete(body: str) -> bool:
    text = body or ""
    lowered = text.lower()
    if "<urlset" in lowered:
        return bool(re.search(r"</urlset\s*>", lowered))
    if "<sitemapindex" in lowered:
        return bool(re.search(r"</sitemapindex\s*>", lowered))
    if "<rss" in lowered:
        return bool(re.search(r"</rss\s*>", lowered))
    if re.search(r"<feed\b", lowered):
        return bool(re.search(r"</feed\s*>", lowered))
    from app.services.listing_capture.web_discovery.sitemaps import MAX_SITEMAP_CHARS

    if len(text.encode("utf-8")) >= MAX_SITEMAP_CHARS:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines) and all(
        line.startswith("http://") or line.startswith("https://") for line in lines
    )


def _sitemap_fetch(http_get: _HttpGet, url: str) -> tuple[int, str]:
    status, body = fetch_with_robots(http_get, url)
    from app.services.listing_capture.web_discovery.sitemaps import MAX_SITEMAP_CHARS

    if (
        status == 200
        and _sitemap_body_complete(body or "")
        and len((body or "").encode("utf-8")) <= MAX_SITEMAP_CHARS
    ):
        _mark_sitemap_read()
    return status, body


def _same_site(url: str, origin: str) -> bool:
    """True when both URLs share a host, ignoring a leading www."""
    left = _domain(url)
    right = _domain(origin)
    return bool(left and right and left == right)


def _url_identity_parts(url: str) -> list[str]:
    parts = urlsplit(url)
    text = f"{parts.path or ''} {parts.query or ''}"
    return [model_key(part) for part in re.split(r"[^A-Za-z0-9]+", text) if model_key(part)]


def _token_in_url(token: str, url: str) -> bool:
    """True when the barcode or model is a whole URL segment, not a prefix of a longer code."""
    raw = (token or "").strip()
    if not raw:
        return False
    barcode = barcode_key(raw)
    if barcode and re.fullmatch(r"[\d.\s-]+", raw):
        hay = url or ""
        return re.search(rf"(?<!\d){re.escape(barcode)}(?!\d)", hay) is not None
    key = model_key(raw)
    if len(key) < _SITEMAP_TOKEN_MIN:
        return False
    parts = _url_identity_parts(url)
    for start in range(len(parts)):
        joined = ""
        for part in parts[start:]:
            joined += part
            if joined == key:
                return True
            if len(joined) >= len(key):
                break
    return False


def _sitemap_hit_tokens(product: DimProduct) -> list[str]:
    """Barcode, sales model, and part number. A family model is used only when no sales model exists."""
    tokens = [query for kind, query in _identity_queries(product) if kind == "barcode" and query]
    sales = str(getattr(product, "sales_model_name", None) or "").strip()
    family = str(getattr(product, "model_name", None) or "").strip()
    part = str(getattr(product, "part_number", None) or "").strip()
    if sales and len(model_key(sales)) >= _SITEMAP_TOKEN_MIN:
        tokens.append(sales)
    elif family and len(model_key(family)) >= _SITEMAP_TOKEN_MIN:
        tokens.append(family)
    if part and len(model_key(part)) >= _SITEMAP_TOKEN_MIN:
        tokens.append(part)
    return tokens


def _product_like_url(url: str, page_id_pattern: str | None) -> bool:
    path = urlsplit(url).path or ""
    parts = [part for part in path.split("/") if part]
    # /products/<handle> is a product page. /products/<dept>/<category> is a listing.
    if parts and parts[0].lower() in {"product", "products"}:
        return len(parts) == 2
    if _PRODUCT_PATH.search(path):
        return True
    if len(parts) == 1 and "-" in parts[0]:
        return True
    if page_id_pattern:
        try:
            return bool(re.search(page_id_pattern, url))
        except re.error:
            return False
    return False


def _sitemap_locs(origin: str, http_get: _HttpGet) -> list[str]:
    from app.services.listing_capture.web_discovery.sitemaps import sitemap_page_urls

    host = urlsplit(origin).netloc.lower()
    scheme = urlsplit(origin).scheme or "https"
    cache = _SITEMAP_CACHE.get()
    cache_key = f"{scheme}://{host}"
    if isinstance(cache, dict) and cache_key in cache:
        cached_locs, cached_read = cache[cache_key]
        if cached_read:
            _mark_sitemap_read()
        return list(cached_locs)
    rules = _robots_for(http_get, f"{scheme}://{host}/")
    seeds = [item for item in (rules.sitemaps or []) if item]
    default = origin.rstrip("/") + "/sitemap.xml"
    if default not in seeds:
        seeds.append(default)
    seeds = sorted(
        seeds,
        key=lambda item: 0 if "product" in (urlsplit(item).path or "").lower() else 1,
    )
    read_box = {"read": False}
    read_token = _SITEMAP_READ.set(read_box)
    fetches = {"n": 0}

    def capped_fetch(url: str) -> tuple[int, str]:
        if fetches["n"] >= _SITEMAP_DOC_CAP:
            return 0, ""
        fetches["n"] += 1
        return _sitemap_fetch(http_get, url)

    try:
        locs = sitemap_page_urls(seeds, capped_fetch, max_children=_SITEMAP_CHILD_CAP)
        sitemap_read = bool(read_box.get("read"))
    finally:
        _SITEMAP_READ.reset(read_token)
    if sitemap_read:
        _mark_sitemap_read()
    if isinstance(cache, dict) and not _fetch_cut_short():
        cache[cache_key] = (list(locs), sitemap_read)
    return list(locs)


def _locs_have_token(locs: list[str], origin: str, tokens: list[str]) -> bool:
    wanted = [token for token in tokens if token and len(token) >= _SITEMAP_TOKEN_MIN]
    return any(
        _same_site(loc, origin) and _token_in_url(token, loc)
        for token in wanted
        for loc in locs
    )


def _cached_sitemap_locs(origin: str) -> list[str] | None:
    host = urlsplit(origin).netloc.lower()
    scheme = urlsplit(origin).scheme or "https"
    cache = _SITEMAP_CACHE.get()
    cache_key = f"{scheme}://{host}"
    if isinstance(cache, dict) and cache_key in cache:
        cached_locs, _cached_read = cache[cache_key]
        return list(cached_locs)
    if isinstance(cache, dict):
        for key, (cached_locs, _cached_read) in cache.items():
            if _same_site(key, origin):
                return list(cached_locs)
    return None


def _product_already_handled(
    session: Session,
    *,
    customer_id: int,
    site_key: str,
    site_id: int,
    product_id: int,
) -> bool:
    listing = _listing_for_product(
        session, customer_id=customer_id, site_key=site_key, product_id=product_id
    )
    if listing is not None:
        if str(listing.status or "").strip().lower() != "dead_link":
            return True
        return _queue_exists(session, site_id=site_id, product_id=product_id)
    if _has_listing(
        session, customer_id=customer_id, site_key=site_key, product_id=product_id
    ):
        return True
    if _queue_exists(session, site_id=site_id, product_id=product_id):
        return True
    proposal = _proposed_seed(
        session, customer_id=customer_id, site_key=site_key, product_id=product_id
    )
    return proposal is not None and bool(str((proposal.raw_json or {}).get("url") or "").strip())


def _cached_ok_sitemap_urls() -> list[str]:
    cache = _SITEMAP_PAGE_CACHE.get()
    if not isinstance(cache, OrderedDict):
        return []
    return [
        url
        for url, (status, body) in list(cache.items())
        if status == 200 and body
    ]


def _propose_cached_pages_for_other_products(
    session: Session,
    *,
    customer: DimCustomer,
    row: ListingSite,
    remaining: list[int],
    current_product_id: int,
    tenant_id: str,
    site_key: str,
    http_get: _HttpGet | None,
    apply: bool,
    already_proposed: set[int] | None = None,
) -> tuple[int, list[int]]:
    """Match sitemap pages already read this run to other catalogue products.

    Fallback windows rotate by product id, so a page fetched for one product can
    carry another product's barcode or model. Re-reading the cache does not fetch.
    """
    if http_get is None:
        return 0, []
    urls = _cached_ok_sitemap_urls()
    if not urls:
        return 0, []
    created = 0
    proposed_ids: list[int] = []
    skip = already_proposed or set()
    config = site_config_from_row(row).for_customer(int(customer.id))
    codes = _article_codes(session, customer)
    rejected_cache: dict[int, set[str]] = {}
    for product_id in remaining:
        if product_id == current_product_id or product_id in skip:
            continue
        if _product_already_handled(
            session,
            customer_id=int(customer.id),
            site_key=site_key,
            site_id=int(row.id),
            product_id=product_id,
        ):
            continue
        product = session.get(DimProduct, product_id)
        if not isinstance(product, DimProduct) or str(product.tenant_id) != tenant_id:
            continue
        if not product_barcodes(product) and not product_models(product):
            continue
        rejected = rejected_cache.setdefault(
            product_id, _rejected_urls(session, int(row.id), product_id)
        )
        matches: list[dict[str, Any]] = []
        for url in urls:
            if url in rejected:
                continue
            captured = _capture_url(
                config, url, http_get, product, sitemap_page=True, session=session, codes=codes
            )
            if captured is not None and captured.get("corroboration"):
                matches.append(captured)
        if len(matches) != 1 or not _complete_capture(matches[0]):
            continue
        found = matches[0]
        if apply and _blank(row.adapter_key):
            fields: dict[str, Any] = {"adapter_key": HTML_PAGE_ADAPTER}
            fields.update(
                _patterns_allowed(
                    http_get, _patterns_for(found["url"], str(found.get("token") or ""))
                )
            )
            _safe_update(session, row, fields)
            row = _load_site(session, str(row.tenant_id), str(row.site_key)) or row
            config = site_config_from_row(row).for_customer(int(customer.id))
        recover_listing = _dead_listing_for_recovery(
            session,
            customer_id=int(customer.id),
            site_key=site_key,
            product_id=product_id,
        )
        if recover_listing is not None:
            if str(found.get("url") or "") == recover_listing.url:
                continue
            if apply:
                outcome = queue_case(
                    session,
                    site=config,
                    product_id=int(product.id),
                    customer_id=int(customer.id),
                    listing_id=int(recover_listing.id),
                    reason="changed_destination",
                    candidates=[{"url": found["url"]}],
                    evidence={k: found.get(k) for k in ("price", "availability", "seller", "corroboration")},
                )
                if outcome != "saved":
                    continue
            proposed_ids.append(product_id)
            skip.add(product_id)
            continue
        stored = _store_proposal(
            session,
            customer=customer,
            product=product,
            row=row,
            captured=found,
            apply=apply,
        )
        proposed_ids.append(product_id)
        skip.add(product_id)
        if stored:
            created += 1
    return created, proposed_ids


def _sitemap_token_hit_ids_from_locs(
    session: Session,
    product_ids: list[int],
    *,
    locs: list[str],
    origin: str,
    tenant_id: str,
    customer_id: int,
    site_key: str,
    site_id: int,
) -> set[int]:
    """Product ids whose barcode or model appears in a sitemap URL."""
    hits: set[int] = set()
    for product_id in product_ids:
        if _product_already_handled(
            session,
            customer_id=customer_id,
            site_key=site_key,
            site_id=site_id,
            product_id=product_id,
        ):
            continue
        product = session.get(DimProduct, product_id)
        if not isinstance(product, DimProduct) or str(product.tenant_id) != tenant_id:
            continue
        tokens = _sitemap_hit_tokens(product)
        if _locs_have_token(locs, origin, tokens):
            hits.add(int(product_id))
    return hits


_SLUG_TOKEN_MIN_FREQ = 2
_SLUG_TOKEN_MAX_FREQ = 200


def _slug_tokens(url: str) -> list[str]:
    path = urlsplit(url).path or ""
    slug = path.strip("/").split("/")[-1].lower()
    return [part for part in slug.split("-") if len(part) >= _SITEMAP_TOKEN_MIN]


def _preferred_fallback_urls(fallback: list[str], known_urls: list[str]) -> list[str]:
    """Sitemap pages that share a distinctive slug token with a page already found.

    Retailer URLs often omit the barcode and model. After one corroborated page,
    its slug family is a better fallback pool than the whole sitemap.
    """
    tokens = list(dict.fromkeys(token for url in known_urls for token in _slug_tokens(url)))
    if not tokens or not fallback:
        return []
    freq = {token: sum(1 for loc in fallback if token in loc.lower()) for token in tokens}
    keep = [
        token
        for token, count in freq.items()
        if _SLUG_TOKEN_MIN_FREQ <= count <= _SLUG_TOKEN_MAX_FREQ
    ]
    if not keep:
        return []
    return [loc for loc in fallback if any(token in loc.lower() for token in keep)]


def _sitemap_urls(
    origin: str,
    tokens: list[str],
    http_get: _HttpGet,
    *,
    page_id_pattern: str | None = None,
    product_id: int | None = None,
    allow_fallback: bool = True,
    known_urls: list[str] | None = None,
) -> list[str]:
    locs = _sitemap_locs(origin, http_get)
    wanted = [token for token in tokens if token and len(token) >= _SITEMAP_TOKEN_MIN]
    wanted.sort(key=lambda item: len(model_key(item) or barcode_key(item)), reverse=True)
    matched: list[str] = []
    for token in wanted:
        hits = [
            loc
            for loc in locs
            if _same_site(loc, origin) and _token_in_url(token, loc) and loc not in matched
        ]
        matched.extend(hits[:3])
    if matched or not allow_fallback:
        return matched[:_SITEMAP_CORROBORATE]
    fallback = [
        loc for loc in locs if _same_site(loc, origin) and _product_like_url(loc, page_id_pattern)
    ]
    # Nothing in the sitemap names this product. Pages shaped like the ones already found here are
    # worth a look, and so is a sitemap small enough to open completely. A few arbitrary pages of a
    # large one are not: the matching run opens the likely pages once, for all products
    # (``match_run``).
    pool = _preferred_fallback_urls(fallback, known_urls or [])
    if not pool and len(fallback) <= _SITEMAP_CORROBORATE:
        pool = fallback
    if pool and product_id:
        start = int(product_id) % len(pool)
        pool = pool[start:] + pool[:start]
    return pool[:_SITEMAP_CORROBORATE]


def _patterns_for(url: str, token: str) -> dict[str, str]:
    derived = _derived_patterns([url])
    if derived:
        return derived
    if not token or token not in url:
        return {}
    product = url.replace(token, "{page_id}", 1)
    page = re.escape(url).replace(re.escape(token), r"([^/?#]+)", 1)
    if "{page_id}" not in product:
        return {}
    return {"product_url_pattern": product, "page_id_pattern": page}


def _derived_patterns(urls: list[str]) -> dict[str, str]:
    from app.services.listing_capture.url_pattern import derive_listing_url_pattern

    try:
        derived = derive_listing_url_pattern([item for item in urls if item])
    except (TypeError, ValueError):
        return {}
    if derived is None:
        return {}
    out: dict[str, str] = {}
    product = getattr(derived, "product_url_pattern", None)
    page = getattr(derived, "page_id_pattern", None)
    if isinstance(product, str) and "{page_id}" in product:
        out["product_url_pattern"] = product
    if isinstance(page, str) and page:
        out["page_id_pattern"] = page
    return out


def _identity_queries(product: DimProduct) -> list[tuple[str, str]]:
    queries: list[tuple[str, str]] = []
    for barcode in product_barcodes(product):
        key = barcode_key(barcode)
        if key:
            queries.append(("barcode", key))
    for model in product_models(product):
        queries.append(("model", model))
    return queries


def _complete_capture(captured: dict[str, Any]) -> bool:
    """A proposal needs a corroborated page with price, stock, seller, and buy box."""
    if not captured.get("corroboration") or not captured.get("url"):
        return False
    availability = captured.get("availability")
    seller = captured.get("seller")
    buy_box = captured.get("buy_box")
    if (
        captured.get("price") is None
        or not availability
        or not seller
        or not isinstance(buy_box, dict)
    ):
        return False
    return (
        buy_box.get("price") is not None
        and bool(buy_box.get("availability"))
        and bool(buy_box.get("seller"))
    )


def _catalogue_product_ids(session: Session, *, tenant_id: str, customer_id: int) -> list[int]:
    latest = session.scalar(
        select(func.max(FactCustomerSellthrough.period_start_date)).where(
            FactCustomerSellthrough.tenant_id == tenant_id,
            FactCustomerSellthrough.customer_id == int(customer_id),
            FactCustomerSellthrough.reported_soh.is_not(None),
        )
    )
    if latest is None:
        return []
    rows = session.scalars(
        select(FactCustomerSellthrough.product_id)
        .where(
            FactCustomerSellthrough.tenant_id == tenant_id,
            FactCustomerSellthrough.customer_id == int(customer_id),
            FactCustomerSellthrough.period_start_date == latest,
            FactCustomerSellthrough.reported_soh > 0,
        )
        .distinct()
    ).all()
    return [int(row) for row in rows if row is not None]


def _copy_seed_fields(
    session: Session,
    row: ListingSite,
    seed: dict[str, Any],
    *,
    http_get: _HttpGet | None = None,
    skip_patterns: bool = False,
) -> None:
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    fields: dict[str, Any] = {}
    for name in _COPY_FIELDS:
        if name not in site or not _blank(getattr(row, name, None)):
            continue
        value = site.get(name)
        if name in _PATTERN_FIELDS and skip_patterns:
            continue
        if name in _PATTERN_FIELDS and http_get is not None:
            if _pattern_blocked_by_robots(http_get, str(value or "")):
                if not _fetch_cut_short():
                    _mark_robots_blocked()
                continue
        fields[name] = value
    if fields:
        _safe_update(session, row, fields)


def _safe_update(session: Session, row: ListingSite, fields: dict[str, Any]) -> None:
    cleaned = {
        key: value
        for key, value in fields.items()
        if value is not None and str(value).strip() != ""
    }
    if not cleaned:
        return
    try:
        update_site(session, row, fields=cleaned, actor=ACTOR)
    except ValueError:
        for key, value in cleaned.items():
            try:
                update_site(session, row, fields={key: value}, actor=ACTOR)
            except ValueError:
                continue


class _EmptySeedConfig:
    feed_profile_json: dict[str, Any] = {}


def _matrix_extra_pairs(
    session: Session, tenant_id: str, already: set[int]
) -> list[tuple[Any, DimCustomer]]:
    """Customers a steward added on the price matrix, included in this discovery read.

    A saved id that is already a reporting customer is not added twice. An id with no
    feed profile still participates, with an empty seed, so a confirmed web site is read.
    """
    from app.services.tenant_settings import KEY_DISCOVERY_MATRIX_CUSTOMERS, get_setting

    raw = get_setting(session, tenant_id, KEY_DISCOVERY_MATRIX_CUSTOMERS) or []
    wanted: list[int] = []
    for item in raw:
        try:
            customer_id = int(item)
        except (TypeError, ValueError):
            continue
        if customer_id > 0 and customer_id not in already and customer_id not in wanted:
            wanted.append(customer_id)
    if not wanted:
        return []
    rows = session.execute(
        select(CustomerReportConfig, DimCustomer)
        .join(DimCustomer, DimCustomer.id == CustomerReportConfig.customer_id)
        .where(DimCustomer.tenant_id == tenant_id, DimCustomer.id.in_(wanted))
    ).all()
    found: dict[int, tuple[Any, DimCustomer]] = {
        int(customer.id): (config, customer)
        for config, customer in rows
        if isinstance(customer, DimCustomer)
    }
    missing = [customer_id for customer_id in wanted if customer_id not in found]
    if missing:
        for customer in session.scalars(
            select(DimCustomer).where(
                DimCustomer.tenant_id == tenant_id, DimCustomer.id.in_(missing)
            )
        ).all():
            if isinstance(customer, DimCustomer):
                found[int(customer.id)] = (_EmptySeedConfig(), customer)
    return [found[customer_id] for customer_id in wanted if customer_id in found]


def _reporting_customers(
    session: Session, tenant_id: str
) -> list[tuple[CustomerReportConfig, DimCustomer]]:
    rows = session.execute(
        select(CustomerReportConfig, DimCustomer)
        .join(DimCustomer, DimCustomer.id == CustomerReportConfig.customer_id)
        .where(*reporting_customer_clauses(), DimCustomer.tenant_id == tenant_id)
        .order_by(DimCustomer.id)
    ).all()
    return [(cfg, cust) for cfg, cust in rows if isinstance(cust, DimCustomer)]


def _tenant_ids(session: Session, tenant_id: str | None) -> list[str]:
    if tenant_id is not None:
        return [str(tenant_id)]
    rows = session.scalars(
        select(DimCustomer.tenant_id)
        .join(CustomerReportConfig, CustomerReportConfig.customer_id == DimCustomer.id)
        .where(*reporting_customer_clauses())
        .distinct()
    ).all()
    return sorted({str(row) for row in rows if row})


def _site_keys(
    session: Session, *, tenant_id: str, customer_id: int, seed: dict[str, Any]
) -> list[str]:
    named = seed.get("marketplace")
    if isinstance(named, str) and named.strip():
        key = named.strip().lower()
        return [key] if SITE_KEY_RE.match(key) else []
    base = _seed_site_keys(session, tenant_id=tenant_id, customer_id=customer_id, seed=seed)
    # Web discovery (Discovery V2): the sites a steward or an Apply confirmed for this customer.
    confirmed = _confirmed_web_site_keys(session, tenant_id=tenant_id, customer_id=customer_id)
    return sorted(set(base) | set(confirmed)) if confirmed else base


def _confirmed_web_site_keys(session: Session, *, tenant_id: str, customer_id: int) -> list[str]:
    """``listing_site.site_key`` of this customer's confirmed ``customer_web_site`` rows."""
    from app.models.customer_web_site import WEB_SITE_CONFIRMED, CustomerWebSite

    try:
        # Its own savepoint: a database without migration 20261123_0066 reads as "none confirmed".
        with session.begin_nested():
            found = session.scalars(
                select(ListingSite.site_key)
                .join(CustomerWebSite, CustomerWebSite.site_id == ListingSite.id)
                .where(
                    CustomerWebSite.tenant_id == tenant_id,
                    CustomerWebSite.customer_id == int(customer_id),
                    CustomerWebSite.status == WEB_SITE_CONFIRMED,
                    ListingSite.tenant_id == tenant_id,
                )
            ).all()
    except Exception:  # noqa: BLE001
        return []
    return sorted({str(key) for key in found if isinstance(key, str) and SITE_KEY_RE.match(key)})


def _seed_site_keys(
    session: Session, *, tenant_id: str, customer_id: int, seed: dict[str, Any]
) -> list[str]:
    origin = _origin_text(_seed_origin(seed))
    if origin:
        # A domain seed describes only that domain, even if this customer already
        # has listings on other marketplaces. Reuse a matching site's existing key.
        host = _domain(origin)
        listings = session.execute(
            select(CustomerListing.marketplace, CustomerListing.url)
            .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
            .where(
                DimCustomer.tenant_id == tenant_id,
                CustomerListing.customer_id == int(customer_id),
            )
        ).all()
        matches = {
            str(key).strip().lower()
            for key, url in listings
            if _domain(url) == host and SITE_KEY_RE.match(str(key).strip().lower())
        }
        sites = session.scalars(select(ListingSite).where(ListingSite.tenant_id == tenant_id)).all()
        matches.update(
            str(site.site_key)
            for site in sites
            if any(
                _domain(getattr(site, field)) == host
                for field in ("product_url_pattern", "search_url_pattern", "details_url_pattern")
            )
        )
        key = _site_key_from_origin(origin)
        return sorted(matches) if matches else ([key] if key else [])
    found = session.scalars(
        select(func.lower(func.trim(CustomerListing.marketplace)))
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(DimCustomer.tenant_id == tenant_id, CustomerListing.customer_id == int(customer_id))
        .distinct()
    ).all()
    return sorted(
        {str(value) for value in found if isinstance(value, str) and SITE_KEY_RE.match(value)}
    )


def _load_site(session: Session, tenant_id: str, site_key: str) -> ListingSite | None:
    row = session.scalar(
        select(ListingSite)
        .where(ListingSite.tenant_id == tenant_id, ListingSite.site_key == site_key)
        .options(selectinload(ListingSite.sellers))
    )
    return row if isinstance(row, ListingSite) else None


def _has_listing(session: Session, *, customer_id: int, site_key: str, product_id: int) -> bool:
    found = session.scalar(
        select(CustomerListing.id)
        .where(
            CustomerListing.customer_id == int(customer_id),
            CustomerListing.product_id == int(product_id),
            func.lower(func.trim(CustomerListing.marketplace)) == site_key,
        )
        .limit(1)
    )
    return found is not None


def _listing_for_product(
    session: Session, *, customer_id: int, site_key: str, product_id: int
) -> CustomerListing | None:
    row = session.scalar(
        select(CustomerListing)
        .where(
            CustomerListing.customer_id == int(customer_id),
            CustomerListing.product_id == int(product_id),
            func.lower(func.trim(CustomerListing.marketplace)) == site_key,
        )
        .limit(1)
    )
    return row if isinstance(row, CustomerListing) else None


def _dead_listing_for_recovery(
    session: Session, *, customer_id: int, site_key: str, product_id: int
) -> CustomerListing | None:
    listing = _listing_for_product(
        session, customer_id=customer_id, site_key=site_key, product_id=product_id
    )
    if listing is None or listing.product_id is None:
        return None
    if str(listing.status or "").strip().lower() != "dead_link":
        return None
    return listing


def _queue_exists(session: Session, *, site_id: int, product_id: int) -> bool:
    found = session.scalar(
        select(ListingLinkQueue.id)
        .where(
            ListingLinkQueue.site_id == int(site_id),
            ListingLinkQueue.product_id == int(product_id),
            ListingLinkQueue.status == QUEUE_OPEN,
        )
        .limit(1)
    )
    return found is not None


def _known_listing_urls(
    session: Session, *, customer_id: int, site_key: str, site_id: int
) -> list[str]:
    """Product-page URLs already proposed or confirmed for this customer and site."""
    urls: list[str] = []
    try:
        seeds = session.scalars(
            select(CstListingSeed).where(
                CstListingSeed.customer_id == int(customer_id),
                CstListingSeed.marketplace == site_key,
                CstListingSeed.status == "proposed",
            )
        ).all()
    except Exception:
        seeds = []
    if isinstance(seeds, list):
        for seed in seeds:
            if not isinstance(seed, CstListingSeed):
                continue
            url = str((seed.raw_json or {}).get("url") or "").strip()
            if url:
                urls.append(url)
    try:
        links = session.scalars(
            select(ListingLink.url).where(
                ListingLink.site_id == int(site_id),
                ListingLink.status == LINK_CONFIRMED,
            )
        ).all()
    except Exception:
        links = []
    if isinstance(links, list):
        for url in links:
            if isinstance(url, str) and url.strip():
                urls.append(url.strip())
    return list(dict.fromkeys(urls))


def _proposed_seed(
    session: Session, *, customer_id: int, site_key: str, product_id: int
) -> CstListingSeed | None:
    row = session.scalar(
        select(CstListingSeed).where(
            CstListingSeed.customer_id == int(customer_id),
            CstListingSeed.marketplace == site_key,
            CstListingSeed.product_id == int(product_id),
            CstListingSeed.status == "proposed",
        )
    )
    return row if isinstance(row, CstListingSeed) else None


def _rejected_urls(session: Session, site_id: int, product_id: int) -> set[str]:
    rows = session.scalars(
        select(ListingLink.url).where(
            ListingLink.site_id == int(site_id),
            ListingLink.product_id == int(product_id),
            ListingLink.status == LINK_REJECTED,
        )
    ).all()
    return {str(url) for url in rows if isinstance(url, str)}


def _seed(config: CustomerReportConfig) -> dict[str, Any]:
    profile = config.feed_profile_json if isinstance(config.feed_profile_json, dict) else {}
    seed = profile.get("listing_seed") if isinstance(profile, dict) else None
    return seed if isinstance(seed, dict) else {}


def _confirmed_domain(
    session: Session, *, tenant_id: str, customer_id: int, site_key: str
) -> str | None:
    """The confirmed web-site domain for this customer and site key, or None."""
    from app.models.customer_web_site import WEB_SITE_CONFIRMED, CustomerWebSite

    try:
        with session.begin_nested():
            domain = session.scalar(
                select(CustomerWebSite.domain)
                .join(ListingSite, ListingSite.id == CustomerWebSite.site_id)
                .where(
                    CustomerWebSite.tenant_id == tenant_id,
                    CustomerWebSite.customer_id == int(customer_id),
                    CustomerWebSite.status == WEB_SITE_CONFIRMED,
                    ListingSite.tenant_id == tenant_id,
                    ListingSite.site_key == site_key,
                )
                .limit(1)
            )
    except Exception:  # noqa: BLE001 - a database without the web-site table has no confirmed domain
        return None
    if not isinstance(domain, str):
        return None
    text = domain.strip().lower()
    if not text or "://" in text or "/" in text or " " in text:
        return None
    return text


def _seed_with_confirmed_domain(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int,
    site_key: str,
    seed: dict[str, Any],
) -> dict[str, Any]:
    """Use the confirmed domain when the seed names no origin."""
    if _seed_origin(seed):
        return seed
    domain = _confirmed_domain(
        session, tenant_id=tenant_id, customer_id=customer_id, site_key=site_key
    )
    origin = _seed_origin(seed, domain)
    if not origin:
        return seed
    site = dict(seed.get("site") or {}) if isinstance(seed.get("site"), dict) else {}
    site["domain"] = domain
    return {**seed, "site": site}


def _seed_origin(seed: dict[str, Any], fallback_domain: str | None = None) -> str | None:
    """The origin the seed names.

    With none, ``https://<fallback_domain>`` (a confirmed web site).
    """
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    for source in (site, seed):
        if not isinstance(source, dict):
            continue
        for key in _SEED_URL_KEYS:
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("search_url_pattern", "product_url_pattern", "details_url_pattern"):
            value = source.get(key)
            if isinstance(value, str) and "://" in value:
                return value.strip()
    domain = (fallback_domain or "").strip().lower()
    if domain and "://" not in domain and "/" not in domain:
        return f"https://{domain}"
    return None


def _origin_text(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _domain(value: str | None) -> str:
    host = urlsplit(_origin_text(value) or "").hostname or ""
    return host.lower().removeprefix("www.")


def _site_key_from_origin(origin: str) -> str | None:
    host = urlsplit(origin).hostname or ""
    if host.lower().startswith("www."):
        host = host[4:]
    key = re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-")[:32].strip("-")
    return key if key and SITE_KEY_RE.match(key) else None


def _display_name(seed: dict[str, Any], site_key: str) -> str:
    site = seed.get("site") if isinstance(seed.get("site"), dict) else {}
    name = site.get("display_name") if isinstance(site, dict) else None
    if isinstance(name, str) and name.strip():
        return name.strip()
    return site_key


def _reader_ready(row: ListingSite | None) -> bool:
    if row is None or not row.is_active:
        return False
    return configured_adapter(site_config_from_row(row)) is not None


def _reader_name(row: ListingSite | None) -> str | None:
    if row is None:
        return None
    text = str(row.adapter_key or "").strip()
    return text or None


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _json_object(body: str) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _seller_names(body: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for raw in _SELLER_NAME.findall(body or ""):
        try:
            name = json.loads(f'"{raw}"')
        except json.JSONDecodeError:
            name = raw
        if not isinstance(name, str):
            continue
        cleaned = name.strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            names.append(cleaned)
    return names


def _call_hop(http_get: _HttpGet, url: str) -> tuple[int, str, str | None]:
    try:
        result = http_get(url)
    except (OSError, ValueError, RuntimeError, TypeError):
        return 0, "", None
    if not isinstance(result, tuple) or len(result) < 2:
        return 0, "", None
    status, body = result[0], result[1]
    location = result[2] if len(result) > 2 else None
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    try:
        code = int(status or 0)
    except (TypeError, ValueError):
        code = 0
    hop = str(location).strip() if location else None
    return code, body if isinstance(body, str) else "", hop or None


def _robots_cache() -> dict[str, Any]:
    cache = _ROBOTS.get()
    if isinstance(cache, dict):
        return cache
    cache = {}
    _ROBOTS.set(cache)
    return cache


def _robots_for(http_get: _HttpGet, url: str) -> Any:
    from urllib.parse import urljoin, urlsplit

    from app.services.listing_capture.web_discovery.robots import RobotsRules, rules_from_response

    parts = urlsplit(url)
    host = (parts.netloc or "").lower()
    cache = _robots_cache()
    if not host:
        return RobotsRules(mode="allow_all")
    cached = cache.get(host)
    if cached is not None:
        return cached
    current = f"{parts.scheme}://{host}/robots.txt"
    status, body = 0, ""
    for _ in range(_MAX_REDIRECT_HOPS + 1):
        status, body, location = _call_hop(http_get, current)
        code = int(status or 0)
        # A 403/429 is a site refusal whether or not the hop included a body. Do not
        # follow a robots redirect and do not treat the answer as allow-all 4xx.
        if code in (403, 429):
            from app.services.listing_capture.web_discovery.robots import MODE_DISALLOW_ALL

            return RobotsRules(mode=MODE_DISALLOW_ALL)
        if status in _REDIRECT_STATUSES and location:
            nxt = urljoin(current, location)
            nxt_parts = urlsplit(nxt)
            if nxt_parts.scheme not in ("http", "https") or not nxt_parts.hostname:
                status, body = 0, ""
                break
            current = nxt
            continue
        break
    else:
        status, body = 0, ""
    code = int(status or 0)
    # A gate refusal is not a robots answer. Time limit returns status 0. After a 403/429
    # the gate returns that status with an empty body, which must not be read as robots
    # "4xx means allow everything" and must not be cached.
    unread = (not body) and (code == 0 or code in (403, 429))
    if unread:
        from app.services.listing_capture.web_discovery.robots import MODE_DISALLOW_ALL

        return RobotsRules(mode=MODE_DISALLOW_ALL)
    rules = rules_from_response(status, body)
    cache[host] = rules
    final_host = (urlsplit(current).netloc or "").lower()
    if final_host:
        cache[final_host] = rules
    return rules


def _configured_locale(session: Session, tenant_id: str) -> str | None:
    from app.services.tenant_settings import KEY_TENANT_LOCALE, get_setting

    try:
        value = get_setting(session, tenant_id, KEY_TENANT_LOCALE)
    except Exception:  # noqa: BLE001 - a missing setting reads as unset
        return None
    return value if isinstance(value, str) and value.strip() else None


def _mark_robots_blocked() -> None:
    box = _ROBOTS_BLOCKED.get()
    if box is not None:
        box["blocked"] = True


def _mark_product_robots_refused() -> None:
    box = _ROBOTS_BLOCKED.get()
    if box is not None:
        box["blocked"] = True
        box["product_refused"] = True


def _robots_were_blocked() -> bool:
    box = _ROBOTS_BLOCKED.get()
    return bool(box and box.get("blocked"))


def _product_robots_refused() -> bool:
    box = _ROBOTS_BLOCKED.get()
    return bool(box and box.get("product_refused"))


def unread_reason_from_body(body: str) -> str | None:
    """Human check, or a script shell with no barcode or model. Otherwise None."""
    text = body or ""
    lowered = text.lower()
    if any(marker in lowered for marker in _HUMAN_CHECK_MARKERS):
        return REASON_BOT_CHECK
    from app.services.listing_capture.web_discovery.pages import looks_client_rendered

    if not looks_client_rendered(text):
        return None
    facts = page_facts_from_html(text)
    if facts.get("barcodes") or facts.get("models"):
        return None
    return REASON_SCRIPT_PAGE


def _unread_box() -> dict[str, int | bool] | None:
    box = _UNREAD_PAGES.get()
    return box if isinstance(box, dict) else None


def _note_search_body(body: str) -> None:
    box = _unread_box()
    if box is None:
        return
    if unread_reason_from_body(body) == REASON_BOT_CHECK:
        box["search_bot_check"] = True


def _note_product_body(body: str, *, readable: bool) -> None:
    box = _unread_box()
    if box is None:
        return
    unread = unread_reason_from_body(body)
    if unread == REASON_BOT_CHECK:
        box["bot_check"] = True
        return
    if readable or unread is None:
        box["readable_pages"] = int(box.get("readable_pages") or 0) + 1
        return
    if unread == REASON_SCRIPT_PAGE:
        box["script_pages"] = int(box.get("script_pages") or 0) + 1


def _unread_site_reason() -> str | None:
    box = _unread_box()
    if box is None:
        return None
    readable = int(box.get("readable_pages") or 0)
    if box.get("bot_check") or (box.get("search_bot_check") and readable == 0):
        return REASON_BOT_CHECK
    if int(box.get("script_pages") or 0) and readable == 0:
        return REASON_SCRIPT_PAGE
    return None


def _readable_page_count() -> int:
    box = _unread_box()
    if box is None:
        return 0
    return int(box.get("readable_pages") or 0)


def _unread_or_not_found() -> str:
    unread = _unread_site_reason()
    if unread:
        return unread
    if _product_robots_refused():
        return REASON_ROBOTS
    if _robots_were_blocked() and _readable_page_count() == 0:
        return REASON_ROBOTS
    return REASON_NOT_FOUND


def pattern_sample_url(pattern: str) -> str:
    """Fill ``{query}`` / ``{page_id}`` so robots can judge the path the pattern names."""
    text = (pattern or "").strip()
    return text.replace("{query}", "q").replace("{page_id}", "1")


def _pattern_blocked_by_robots(http_get: _HttpGet, pattern: str) -> bool:
    sample = pattern_sample_url(pattern)
    if not sample or "://" not in sample:
        return False
    return not _robots_for(http_get, sample).allowed(sample)


def _patterns_allowed(http_get: _HttpGet, fields: dict[str, str]) -> dict[str, str]:
    kept: dict[str, str] = {}
    for name, value in fields.items():
        if name in _PATTERN_FIELDS and _pattern_blocked_by_robots(http_get, value):
            if not _fetch_cut_short():
                _mark_robots_blocked()
            continue
        kept[name] = value
    return kept


def fetch_with_robots(http_get: _HttpGet, url: str) -> tuple[int, str]:
    """GET ``url``, checking robots.txt on every redirect hop. A refused hop stops."""
    from urllib.parse import urljoin, urlsplit

    current = url
    hops = 0
    while True:
        path = (urlsplit(current).path or "").lower()
        if not path.endswith("/robots.txt") and not _robots_for(http_get, current).allowed(current):
            # A pause or a spent time budget returns status 0 for robots.txt. That is not a
            # robots refusal; the gate stop is the reason the Discover row should show.
            if not _fetch_cut_short():
                _mark_robots_blocked()
                if _product_like_url(url, None):
                    _mark_product_robots_refused()
            return 0, ""
        status, body, location = _call_hop(http_get, current)
        if int(status or 0) in (403, 429):
            return int(status), ""
        if status in _REDIRECT_STATUSES and location:
            hops += 1
            if hops > _MAX_REDIRECT_HOPS:
                return 0, ""
            nxt = urljoin(current, location)
            nxt_parts = urlsplit(nxt)
            if nxt_parts.scheme not in ("http", "https") or not nxt_parts.hostname:
                return 0, ""
            current = nxt
            continue
        return status, body


# Keep any page the fetch hop already accepted, so a later product can reuse it.
_PAGE_CACHE_MAX_CHARS = 8 * 1024 * 1024


def _sitemap_page_http(http_get: _HttpGet, url: str) -> tuple[int, str]:
    cache = _SITEMAP_PAGE_CACHE.get()
    if isinstance(cache, OrderedDict) and url in cache:
        cache.move_to_end(url)
        return cache[url]
    result = fetch_with_robots(http_get, url)
    status, _body = result
    if (
        isinstance(cache, OrderedDict)
        and not _fetch_cut_short()
        and status == 200
        and len(_body) <= _PAGE_CACHE_MAX_CHARS
    ):
        cache[url] = result
        cache.move_to_end(url)
        while len(cache) > _SITEMAP_PAGE_CACHE_CAP:
            cache.popitem(last=False)
    return result


def _http(http_get: _HttpGet, url: str) -> tuple[int, str]:
    return fetch_with_robots(http_get, url)


def _first_reason(rows: list[dict[str, Any]]) -> str:
    for row in rows:
        if row.get("reason"):
            return str(row["reason"])
    return REASON_NOT_FOUND


def _entry(**kwargs: Any) -> dict[str, Any]:
    base = {
        "customer_id": None,
        "tenant_id": None,
        "site_key": None,
        "reader": None,
        "reader_ready": False,
        "proposed_listings": 0,
        "proposed_created": 0,
        "watched_listings": 0,
        "reason": None,
        "detail": None,
        "sites": [],
    }
    base.update(kwargs)
    return base


def _site_entry(
    site_key: str,
    *,
    reason: str | None,
    reader: str | None = None,
    reader_ready: bool = False,
    proposed_listings: int = 0,
    proposed_created: int = 0,
    watched_listings: int = 0,
    next_after_product_id: int | None = None,
    fetch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "fetch": fetch,
        "site_key": site_key,
        "reason": reason,
        "reader": reader,
        "reader_ready": reader_ready,
        "proposed_listings": proposed_listings,
        "proposed_created": proposed_created,
        "watched_listings": watched_listings,
        "next_after_product_id": next_after_product_id,
    }
