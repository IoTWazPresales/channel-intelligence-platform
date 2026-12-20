"""Competitor preview. Reads pages and returns a plan. Writes no rows.

Search, the host list, and the brand list are supplied by the caller. An empty
comparability config, brand list, site list, or category list refuses the run
before any fetch. A robots or private-address refusal is kept on that URL and
the run still finishes.

Each candidate is scored with ``score_competitor_candidate`` and the saved
config. ``eligible`` is true only when that score is present and the decision
is auto or review. A missing score is not treated as a pass. Nothing is
auto-approved and nothing is inserted. Each candidate carries the time that
page was read.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from app.services.competition.matching import (
    CompetitorCandidate,
    InternalProductProfile,
    score_competitor_candidate,
)
from app.services.listing_capture.web_discovery.gtin import normalize_gtin
from app.services.listing_capture.web_discovery.page_facts import PageFacts, page_facts_from_html

STATUS_DONE = "done"
STATUS_FAILED = "failed"
SETTINGS_MISSING = "settings_missing"
BRANDS_MISSING = "brands_missing"
SITES_MISSING = "sites_missing"
CATEGORIES_MISSING = "categories_missing"
SEARCH_UNAVAILABLE = "search_unavailable"
PLAN_TTL_SECONDS = 24 * 60 * 60

ParseHtml = Callable[..., PageFacts]
SearchFn = Callable[[str], Any]
# product id, retailer host -> current shelf price and its ISO currency.
ShelfFn = Callable[[int, str], tuple[float, str] | None]


@dataclass(frozen=True)
class OwnProduct:
    product_id: int
    sku: str
    name: str
    category: str | None = None
    ean: str | None = None
    upc: str | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)
    shelf_price: float | None = None
    price_currency: str | None = None
    part_number: str | None = None
    sales_model_name: str | None = None
    model_name: str | None = None


class StoreUnavailable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CompetitionPlanStore:
    """Redis plans under a competition key. Shop discovery keys are not used."""

    def __init__(self, client: Any, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def save(self, tenant_id: str, preview_id: str, plan: dict[str, Any]) -> None:
        self._client.set(
            self._key(tenant_id, preview_id),
            json.dumps(plan, default=str),
            ex=PLAN_TTL_SECONDS,
        )

    def load(self, tenant_id: str, preview_id: str) -> dict[str, Any] | None:
        raw = self._client.get(self._key(tenant_id, preview_id))
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def release(self, _tenant_id: str, _preview_id: str) -> None:
        return None

    def remember(self, tenant_id: str, preview_id: str) -> None:
        """Point this tenant's review queue at this preview. Does not write rows."""
        self._client.set(self._latest_key(tenant_id), preview_id, ex=PLAN_TTL_SECONDS)

    def latest(self, tenant_id: str) -> str | None:
        raw = self._client.get(self._latest_key(tenant_id))
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        text = str(raw).strip() if raw else ""
        return text or None

    def _key(self, tenant_id: str, preview_id: str) -> str:
        return f"{self._prefix}wd:competition:{tenant_id}:{preview_id}"

    def _latest_key(self, tenant_id: str) -> str:
        return f"{self._prefix}wd:competition:{tenant_id}:latest"


def queued_plan(preview_id: str) -> dict[str, Any]:
    """A plan saved before the preview task runs. It writes no rows."""
    return {
        "status": "queued",
        "preview_id": preview_id,
        "error": None,
        "candidates": [],
        "refusals": [],
        "excluded": [],
        "mapping_rows": 0,
        "price_rows": 0,
        "started_at": datetime.now(UTC).isoformat(),
        "progress": {"done": 0, "total": 0, "phase": "queued"},
    }


def record_preview_failure(store: Any, tenant_id: str, preview_id: str, error: str) -> None:
    """Mark a stored plan failed. ``error`` is a code, not a message."""
    loaded = store.load(tenant_id, preview_id)
    plan = loaded if isinstance(loaded, dict) else {"preview_id": preview_id, "candidates": []}
    plan["status"] = STATUS_FAILED
    plan["error"] = error
    store.save(tenant_id, preview_id, plan)


def default_plan_store() -> CompetitionPlanStore:
    from app.services.listing_capture import site_pause

    client = site_pause._redis_client()  # noqa: SLF001 - the one Redis client the app uses
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001 - redis errors and a down socket
        raise StoreUnavailable(type(exc).__name__) from exc
    prefix = f"cip:web_discovery:{site_pause._database_name()}:"  # noqa: SLF001
    return CompetitionPlanStore(client, prefix)


def run_competition_preview(
    *,
    config: dict[str, Any] | None,
    products: Sequence[OwnProduct],
    search: SearchFn | None,
    getter: Any,
    excluded_domains: Sequence[str] = (),
    parse_html: ParseHtml = page_facts_from_html,
    shelf_for: ShelfFn | None = None,
    clock: Callable[[], datetime] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Build one preview plan. ``getter`` is the only way a page is fetched."""
    refusal = _list_refusal(config)
    if refusal is not None:
        return _empty(refusal)
    assert config is not None
    if search is None:
        return _empty(SEARCH_UNAVAILABLE)
    sites = {_host(site) for site in config.get("sites") or []}
    brands = [str(brand) for brand in config.get("competitor_brand_names") or []]
    labels = {str(label) for label in config.get("category_labels") or []}
    excluded = {_host(domain) for domain in excluded_domains}
    allowed_hosts = frozenset(sites - excluded)
    brand_keys = {brand.casefold() for brand in brands}
    own_brand_keys = {str(name).casefold() for name in config.get("excluded_brand_names") or []}
    in_scope = [product for product in products if product.category in labels]
    hits = _search_hits(in_scope, brands, search, on_progress=on_progress)
    candidates: list[dict[str, Any]] = []
    refusals: list[dict[str, str]] = []
    excluded_rows: list[dict[str, Any]] = []
    seen_fetch: set[str] = set()
    parsed: dict[str, PageFacts] = {}
    read_at: dict[str, str] = {}
    read_clock = clock or (lambda: datetime.now(UTC))
    readable = {
        url for _product, url, host in hits if host in sites and host not in excluded
    }
    read_total = len(readable)
    read_done = 0
    if on_progress is not None:
        on_progress(0, read_total, "reading")
    for product, url, host in hits:
        if host not in sites or host in excluded:
            continue
        if url not in seen_fetch:
            seen_fetch.add(url)
            fetched = getter.get(url, gate_key=f"host:{host}", allowed_hosts=allowed_hosts)
            read_done += 1
            if on_progress is not None:
                on_progress(read_done, read_total, "reading")
            reason = _fetch_reason(fetched, sites)
            if reason is not None:
                refusals.append({"url": url, "reason": reason})
                continue
            read_at[url] = read_clock().isoformat()
            parsed[url] = parse_html(fetched.body, fetched.final_url or url)
        elif url not in parsed:
            continue
        facts = parsed[url]
        own_ids = {normalize_gtin(product.ean), normalize_gtin(product.upc)} - {None}
        page_ids = {normalize_gtin(claim) for claim in facts.barcode_gtins} - {None}
        if own_ids and own_ids & page_ids:
            excluded_rows.append(
                {"url": url, "product_id": product.product_id, "sku": product.sku, "reason": "own_gtin"}
            )
            continue
        page_brand = (facts.brand or "").casefold()
        if page_brand in own_brand_keys or page_brand not in brand_keys:
            excluded_rows.append(
                {"url": url, "product_id": product.product_id, "sku": product.sku, "reason": "brand"}
            )
            continue
        candidates.append(_candidate(product, facts, config, shelf_for, read_at[url]))
    return {
        "status": STATUS_DONE,
        "error": None,
        "candidates": candidates,
        "refusals": refusals,
        "excluded": excluded_rows,
        "mapping_rows": 0,
        "price_rows": 0,
        "approval": {
            "auto_min": float(config["approval"]["auto_min"]),
            "review_min": float(config["approval"]["review_min"]),
        },
    }


def run_for_session(
    session: Any,
    *,
    tenant_id: str,
    search: SearchFn | None,
    getter: Any,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Load one tenant's saved lists and products. Does not commit."""
    from sqlalchemy import select

    from app.models.dimensions import DimProduct
    from app.services.tenant_settings import (
        KEY_COMPETITION_COMPARABILITY,
        KEY_DISCOVERY_EXCLUDED_DOMAINS,
        get_setting,
    )

    config = get_setting(session, tenant_id, KEY_COMPETITION_COMPARABILITY)
    if not isinstance(config, dict):
        return run_competition_preview(config=None, products=(), search=search, getter=getter)
    if _list_refusal(config) is not None:
        return run_competition_preview(config=config, products=(), search=search, getter=getter)
    labels = [str(label) for label in config.get("category_labels") or []]
    excluded = get_setting(session, tenant_id, KEY_DISCOVERY_EXCLUDED_DOMAINS) or []
    rows = session.execute(
        select(
            DimProduct.id,
            DimProduct.sku,
            DimProduct.name,
            DimProduct.category,
            DimProduct.ean,
            DimProduct.upc,
            DimProduct.specs_json,
            DimProduct.part_number,
            DimProduct.sales_model_name,
            DimProduct.model_name,
        ).where(DimProduct.tenant_id == tenant_id, DimProduct.category.in_(labels))
    ).all()
    products = [
        OwnProduct(
            product_id=int(row.id),
            sku=str(row.sku),
            name=str(row.name),
            category=None if row.category is None else str(row.category),
            ean=None if row.ean is None else str(row.ean),
            upc=None if row.upc is None else str(row.upc),
            attributes=_catalogue_attributes(row.specs_json, config),
            part_number=None if row.part_number is None else str(row.part_number),
            sales_model_name=None if row.sales_model_name is None else str(row.sales_model_name),
            model_name=None if row.model_name is None else str(row.model_name),
        )
        for row in rows
    ]

    def shelf_for(product_id: int, host: str) -> tuple[float, str] | None:
        return load_shelf_price(session, tenant_id, product_id, host)
    return run_competition_preview(
        config=config,
        products=products,
        search=search,
        getter=getter,
        excluded_domains=[str(domain) for domain in excluded],
        shelf_for=shelf_for,
        on_progress=on_progress,
    )


def _list_refusal(config: dict[str, Any] | None) -> str | None:
    if not isinstance(config, dict):
        return SETTINGS_MISSING
    if not config.get("competitor_brand_names"):
        return BRANDS_MISSING
    if not config.get("sites"):
        return SITES_MISSING
    if not config.get("category_labels"):
        return CATEGORIES_MISSING
    return None


def _empty(status: str) -> dict[str, Any]:
    return {
        "status": status,
        "error": status,
        "candidates": [],
        "refusals": [],
        "excluded": [],
        "mapping_rows": 0,
        "price_rows": 0,
    }


def product_search_terms(product: OwnProduct) -> list[str]:
    """Sales model, then model, then part number. The description is not a search term."""
    terms: list[str] = []
    seen: set[str] = set()
    for raw in (product.sales_model_name, product.model_name, product.part_number):
        value = (raw or "").strip()
        key = value.casefold()
        if not value or key in seen:
            continue
        seen.add(key)
        terms.append(value)
    return terms


def _search_hits(
    products: Sequence[OwnProduct],
    brands: Sequence[str],
    search: SearchFn,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> list[tuple[OwnProduct, str, str]]:
    hits: list[tuple[OwnProduct, str, str]] = []
    seen: set[tuple[int, str]] = set()
    planned = 0
    for product in products:
        terms = product_search_terms(product)
        if terms:
            planned += len(brands) * len(terms)
    done = 0
    if on_progress is not None:
        on_progress(0, planned, "searching")
    for product in products:
        terms = product_search_terms(product)
        if not terms:
            continue
        for brand in brands:
            for term in terms:
                outcome = search(f"{brand} {term}".strip())
                done += 1
                if on_progress is not None:
                    on_progress(done, planned, "searching")
                for row in _rows(outcome):
                    hit = _hit(row)
                    if hit is None:
                        continue
                    url, host = hit
                    key = (product.product_id, url)
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append((product, url, host))
    return hits


def _rows(outcome: Any) -> list[Any]:
    if outcome is None:
        return []
    rows = getattr(outcome, "results", None)
    if rows is None and isinstance(outcome, dict):
        rows = outcome.get("results")
    return list(rows or [])


def _hit(row: Any) -> tuple[str, str] | None:
    if isinstance(row, dict):
        url = str(row.get("url") or "")
        host = str(row.get("host") or "")
    else:
        url = str(getattr(row, "url", "") or "")
        host = str(getattr(row, "host", "") or "")
    if not url:
        return None
    if not host:
        host = urlsplit(url).hostname or ""
    return url, _host(host)


def _host(value: str) -> str:
    return value.strip().casefold().rstrip(".")


def _fetch_reason(fetched: Any, sites: set[str]) -> str | None:
    refused = getattr(fetched, "refused", None)
    if refused:
        return str(refused)
    if int(getattr(fetched, "status", 0) or 0) != 200:
        return f"http_{int(getattr(fetched, 'status', 0) or 0)}"
    final = str(getattr(fetched, "final_url", "") or "")
    if _host(urlsplit(final).hostname or "") not in sites:
        return "host_not_allowed"
    return None


def _catalogue_attributes(specs: Any, config: Mapping[str, Any]) -> dict[str, str]:
    """Values stored under the comparability attribute keys. Other keys are not read."""
    if not isinstance(specs, dict):
        return {}
    wanted = {
        str(attribute.get("key"))
        for attribute in config.get("attributes") or []
        if attribute.get("key") and attribute.get("key") != "price_band"
    }
    text: dict[str, str] = {}
    for key in wanted:
        value = specs.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (str, int, float)) and str(value).strip():
            text[key] = str(value)
    return text


def _candidate(
    product: OwnProduct,
    facts: PageFacts,
    config: dict[str, Any],
    shelf_for: ShelfFn | None,
    observed_at: str,
) -> dict[str, Any]:
    currency = facts.price_currency if _iso_currency(facts.price_currency) else None
    shelf_price = product.shelf_price
    shelf_currency = product.price_currency if _iso_currency(product.price_currency) else None
    host = _host(urlsplit(facts.url or "").hostname or "")
    if shelf_price is None and shelf_for is not None and host:
        found = shelf_for(product.product_id, host)
        if (
            found is not None
            and isinstance(found[0], (int, float))
            and not isinstance(found[0], bool)
            and found[0] > 0
            and _iso_currency(found[1])
        ):
            shelf_price = float(found[0])
            shelf_currency = found[1]
    page_attributes = {name: value for name, value in facts.additional_properties}
    result = score_competitor_candidate(
        InternalProductProfile(
            title=product.name,
            category=product.category,
            form_factor=None,
            spec_tokens=[],
            internal_price=shelf_price,
            attributes=product.attributes,
            price_currency=shelf_currency,
        ),
        CompetitorCandidate(
            title=facts.name or "",
            category=None,
            form_factor=None,
            spec_tokens=[],
            competitor_price=None if facts.price_amount is None else float(facts.price_amount),
            attributes=page_attributes,
            price_currency=currency,
        ),
        config,
    )
    flags = [*result.flags, *facts.flags]
    if facts.price_amount is not None and currency is None:
        flags.append("currency_unknown")
    ordered = tuple(dict.fromkeys(flags))
    # A boolean is not written into the score. No score means the row cannot be confirmed.
    eligible = result.score is not None and result.decision in {"auto", "review"}
    return {
        "id": f"{product.product_id}|{facts.url}",
        "product_id": product.product_id,
        "sku": product.sku,
        "url": facts.url,
        "brand": facts.brand,
        "name": facts.name,
        "price": None if facts.price_amount is None else str(facts.price_amount),
        "list_price": None if facts.list_price is None else str(facts.list_price),
        "currency": currency,
        "on_promo": bool(facts.on_promo),
        "eligible": eligible,
        "score": result.score,
        "decision": result.decision,
        "flags": ordered,
        "properties": list(facts.additional_properties),
        "observed_at": observed_at,
    }


def _iso_currency(value: str | None) -> bool:
    return isinstance(value, str) and len(value) == 3 and value.isalpha() and value.isupper()


def shelf_from_html(html: str) -> tuple[float, str] | None:
    """Current shelf price from stored page HTML. Does not fetch."""
    facts = page_facts_from_html(html or "")
    if (
        facts.price_amount is None
        or facts.price_amount <= 0
        or not _iso_currency(facts.price_currency)
    ):
        return None
    return float(facts.price_amount), str(facts.price_currency)


def load_shelf_price(session: Any, tenant_id: str, product_id: int, host: str) -> tuple[float, str] | None:
    """Newest stored listing snapshot for this product on this retailer host.

    The snapshot is parsed again. The listing's extracted price is not used,
    because that column has no currency. An older snapshot is not used when
    the newest one has no ISO price.
    """
    from sqlalchemy import select

    from app.models.dimensions import DimCustomer
    from app.models.listing_capture import CustomerListing, ListingObservation

    wanted = _host(host)
    if not wanted:
        return None
    rows = session.execute(
        select(CustomerListing.url, ListingObservation.id)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .join(ListingObservation, ListingObservation.listing_id == CustomerListing.id)
        .where(
            DimCustomer.tenant_id == tenant_id,
            CustomerListing.product_id == product_id,
            ListingObservation.raw_snapshot.is_not(None),
        )
        .order_by(ListingObservation.fetched_at.desc())
    ).all()
    for url, observation_id in rows:
        if _host(urlsplit(str(url)).hostname or "") != wanted:
            continue
        observation = session.get(ListingObservation, observation_id)
        raw = None if observation is None else observation.raw_snapshot
        if not raw:
            return None
        html = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return shelf_from_html(html)
    return None
