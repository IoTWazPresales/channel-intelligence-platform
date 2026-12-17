"""Find the sites that might be a customer's web shop, and load their home pages.

Sources, all keyed by host (lower-cased, ``www.`` stripped):

- ``on_file``: confirmed ``customer_web_site`` rows and the hosts of ``customer_listing.url``.
  ``listing_seed`` is not a source.
- ``email``: the domain part of its active contact addresses. A domain that appears on contacts of
  two or more different customers in the tenant is not proposed (this removes shared webmail
  without a hard-coded list). Only the domain is kept, never an address.
- ``name_search``: its name variants plus the tenant country: the stored name, the name without
  legal-form suffixes (the existing customer-name normaliser), its approved global aliases and the
  names of customers merged into it, each quoted and unquoted, at most ``MAX_NAME_SEARCHES``
  searches.
- ``guess``: a checked name guess. A domain built from the stored name's variants (legal form
  stripped, trading-as parts) and each tenant domain ending (``incredible-connection`` +
  ``.co.za``), proposed only when it resolves, at most ``MAX_NAME_GUESSES``. Aliases and merged-in
  names are not guessed: the home-page match compares the stored name only, so such a guess could
  never be kept (BACKLOG-312). Scoring keeps one only when its fetched home page names the customer, and
  then only for review: a guess is never auto-accepted. "Free search only" (27 Nov) meant no paid
  search key; Warren approved checked guesses on 17 Dec (D-0154).
- ``product_search``: up to 3 of its products. Each product is searched separately by sales model
  and part code, plus the tenant country. The first 3 hosts of each result are kept. The product
  description is not searched: it is an internal text and finds unrelated sellers.
- ``user``: a domain a steward typed. This scope starts from that domain only.

On file, email, name search and checked guesses are the own-site pass (``own_site_candidates``); product search is a
separate pass (``product_search_candidates``). Preview runs the own-site pass for every customer
before any product search, so the run's time limit cannot starve a customer's own-site search.

The database reads are in ``read_context``; the assembly functions are pure (an injected
``search``), so tests need no database or network.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupLine
from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_web_site import WEB_SITE_CONFIRMED, WEB_SITE_REJECTED, CustomerWebSite
from app.models.dimensions import CustomerContact, DimCustomer, DimProduct
from app.models.facts import FactSalesSellout
from app.models.lineup import FactLineupPlanItem
from app.models.listing_capture import CustomerListing
from app.models.import_distributor_si import CustomerSourceTokenAlias
from app.models.listing_site import ListingSite
from app.services.customer_reporting import is_reporting
from app.services.imports.dsi_customer_name_normalization import customer_similarity_lookup_keys
from app.services.listing_capture import discovery
from app.services.listing_capture.site_onboarding import SiteOnboardError, normalize_domain
from app.services.listing_capture.web_discovery.homepage import HomeSignals, parse_home
from app.services.listing_capture.web_discovery.page_facts import shop_evidence_from_html
from app.services.listing_capture.web_discovery.polite import (
    DEFAULT_SPACING_SECONDS,
    REFUSED_ROBOTS_REDIRECT,
    Fetched,
)
from app.services.listing_capture.web_discovery.search_parsers import detect_block
from app.services.listing_capture.web_discovery.scoring import (
    OUTCOME_DROPPED,
    OUTCOME_MONITORED,
    SOURCE_EMAIL,
    SOURCE_GUESS,
    SOURCE_NAME_SEARCH,
    SOURCE_ON_FILE,
    SOURCE_PRODUCT_SEARCH,
    SOURCE_USER,
    host_from_url,
    normalize_host,
)
from app.services.listing_capture.web_discovery.settings import DiscoverySettings

MAX_PRODUCTS_SEARCHED = 3
# Warren's "top 2–3" result cap. A system bound on a search result, not a tenant rate.
HOSTS_PER_QUERY = 3
MAX_HOMEPAGES_PER_CUSTOMER = 25
# Name searches per customer (variants x quoted/unquoted). Each search waits for the tenant's
# search spacing, so this bounds the own-site pass for an all-customers run.
MAX_NAME_SEARCHES = 4
# Checked name guesses per customer. Each is resolved first and only a resolving host is loaded.
MAX_NAME_GUESSES = 6
_MIN_GUESS_LABEL = 3
_MERGE_CHAIN_DEPTH = 5
_MAX_ALIASES = 10
_PRODUCT_SOURCE_LIMIT = 500

DROP_ROBOTS = "robots_disallowed"
DROP_UNREACHABLE = "unreachable"
DROP_OTHER_CUSTOMER_SITE = "site_of_other_customer"
DROP_NOT_CHECKED = "not_checked_over_limit"
DROP_PROVIDER_HOST = "search_provider_host"

Search = Callable[[str], Any]
Resolve = Callable[[str], list[str]]


@dataclass
class ProductInfo:
    id: int
    sales_model_name: str | None = None
    part_number: str | None = None
    name: str = ""
    source_index: int = 0

    @property
    def label(self) -> str:
        return (self.sales_model_name or self.part_number or self.name or str(self.id))[:80]


@dataclass
class Candidate:
    host: str
    sources: set[str] = field(default_factory=set)
    # Product-search hits and the like, gathered before the home page is read.
    product_hits: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    gate_key: str = ""
    outcome_hint: str | None = None  # already_monitored | dropped
    drop_reason: str | None = None
    # Filled by ``load_homepages``.
    http_status: int | None = None
    final_url: str | None = None
    robots: str = "unknown"
    home: HomeSignals | None = None
    redirected_from: str | None = None

    def __post_init__(self) -> None:
        if not self.gate_key:
            self.gate_key = f"host:{self.host}"


@dataclass
class CustomerContext:
    """Customer context from ``read_context``; tests build it by hand."""

    customer_id: int
    name: str
    # Ignored. listing_seed is not a source. The field remains so older callers can still pass it.
    seed_host: str | None = None
    confirmed_hosts: list[str] = field(default_factory=list)
    rejected_hosts: set[str] = field(default_factory=set)
    listing_hosts: list[str] = field(default_factory=list)
    # host -> listing_site.site_key for this customer's own sites.
    own_site_hosts: dict[str, str] = field(default_factory=dict)
    # host -> site_key for the tenant's other listing sites (not this customer's).
    other_site_hosts: dict[str, str] = field(default_factory=dict)
    # site_key -> stored search_url_pattern, for the sites above and this customer's own.
    site_search_patterns: dict[str, str | None] = field(default_factory=dict)
    # True when the customer is a reporting customer.
    reporting: bool = False
    contact_domains: list[str] = field(default_factory=list)
    shared_contact_domains: set[str] = field(default_factory=set)
    products: list[ProductInfo] = field(default_factory=list)
    # Approved global customer aliases (no source, no distributor), then the names of customers
    # merged into this one. Source tokens such as "Q3 <name> RFP" are report labels, not names,
    # and are not searched.
    aliases: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- database reads


def _host_of(value: str | None) -> str:
    return host_from_url(value)


def _site_hosts(site: ListingSite) -> set[str]:
    return {
        host
        for host in (
            _host_of(getattr(site, field_name, None))
            for field_name in ("product_url_pattern", "search_url_pattern", "details_url_pattern")
        )
        if host
    }


def _contact_domain(email: str | None) -> str | None:
    text = (email or "").strip()
    if "@" not in text:
        return None
    try:
        return normalize_host(normalize_domain(text.rsplit("@", 1)[1]))
    except SiteOnboardError:
        return None


def _product_info(row: DimProduct, source_index: int) -> ProductInfo:
    return ProductInfo(
        id=int(row.id),
        sales_model_name=(row.sales_model_name or "").strip() or None,
        part_number=(row.part_number or "").strip() or None,
        name=str(row.name or ""),
        source_index=source_index,
    )


def _product_ids_by_source(
    session: Session, tenant_id: str, customer_id: int
) -> list[tuple[int, int]]:
    """Product ids in source order: catalogue, line-up plan, commercial line-up, sell-out."""
    found: list[tuple[int, int]] = []
    seen: set[int] = set()

    def add(index: int, ids: list[int | None]) -> None:
        for pid in ids:
            if pid is not None and int(pid) not in seen:
                seen.add(int(pid))
                found.append((index, int(pid)))

    add(
        0,
        list(
            discovery._catalogue_product_ids(session, tenant_id=tenant_id, customer_id=customer_id)
        ),
    )  # noqa: SLF001
    add(
        1,
        list(
            session.scalars(
                select(FactLineupPlanItem.product_id)
                .where(FactLineupPlanItem.customer_id == customer_id)
                .distinct()
                .order_by(FactLineupPlanItem.product_id)
                .limit(_PRODUCT_SOURCE_LIMIT)
            ).all()
        ),
    )
    add(
        2,
        list(
            session.scalars(
                select(CommercialLineupLine.product_id)
                .where(
                    CommercialLineupLine.customer_id == customer_id,
                    CommercialLineupLine.product_id.is_not(None),
                )
                .distinct()
                .order_by(CommercialLineupLine.product_id)
                .limit(_PRODUCT_SOURCE_LIMIT)
            ).all()
        ),
    )
    add(
        3,
        list(
            session.scalars(
                select(FactSalesSellout.product_id)
                .where(
                    FactSalesSellout.tenant_id == tenant_id,
                    FactSalesSellout.customer_id == customer_id,
                )
                .distinct()
                .order_by(FactSalesSellout.product_id)
                .limit(_PRODUCT_SOURCE_LIMIT)
            ).all()
        ),
    )
    return found


def read_context(session: Session, customer: DimCustomer) -> CustomerContext:
    """Read everything the candidate step needs about one customer. Reads only."""
    tenant_id = str(customer.tenant_id)
    customer_id = int(customer.id)
    ctx = CustomerContext(customer_id=customer_id, name=str(customer.name or ""))

    config = session.scalar(
        select(CustomerReportConfig).where(CustomerReportConfig.customer_id == customer_id)
    )
    seed = discovery._seed(config) if isinstance(config, CustomerReportConfig) else {}  # noqa: SLF001

    web_rows = session.execute(
        select(CustomerWebSite.domain, CustomerWebSite.status).where(
            CustomerWebSite.tenant_id == tenant_id, CustomerWebSite.customer_id == customer_id
        )
    ).all()
    ctx.confirmed_hosts = [
        normalize_host(d) for d, status in web_rows if status == WEB_SITE_CONFIRMED
    ]
    ctx.rejected_hosts = {
        normalize_host(d) for d, status in web_rows if status == WEB_SITE_REJECTED
    }

    urls = session.scalars(
        select(CustomerListing.url).where(CustomerListing.customer_id == customer_id)
    ).all()
    ctx.listing_hosts = sorted({host for host in (_host_of(u) for u in urls) if host})

    own_keys = set(
        discovery._site_keys(session, tenant_id=tenant_id, customer_id=customer_id, seed=seed)  # noqa: SLF001
    )
    for site in session.scalars(
        select(ListingSite).where(ListingSite.tenant_id == tenant_id)
    ).all():
        hosts = _site_hosts(site)
        ctx.site_search_patterns[str(site.site_key)] = site.search_url_pattern
        for host in hosts:
            if str(site.site_key) in own_keys:
                ctx.own_site_hosts[host] = str(site.site_key)
            else:
                ctx.other_site_hosts[host] = str(site.site_key)
    for host in ctx.own_site_hosts:
        ctx.other_site_hosts.pop(host, None)
    ctx.reporting = isinstance(config, CustomerReportConfig) and is_reporting(config, customer)

    emails = session.scalars(
        select(CustomerContact.email).where(
            CustomerContact.customer_id == customer_id,
            CustomerContact.is_active.is_(True),
            CustomerContact.email.is_not(None),
        )
    ).all()
    ctx.contact_domains = sorted({d for d in (_contact_domain(e) for e in emails) if d})
    ctx.aliases = [
        str(token)
        for token in session.scalars(
            select(CustomerSourceTokenAlias.raw_token)
            .where(
                CustomerSourceTokenAlias.tenant_id == tenant_id,
                CustomerSourceTokenAlias.customer_id == customer_id,
                CustomerSourceTokenAlias.status == "approved",
                CustomerSourceTokenAlias.source_definition_id.is_(None),
                CustomerSourceTokenAlias.distributor_id.is_(None),
            )
            .order_by(CustomerSourceTokenAlias.id)
            .limit(_MAX_ALIASES)
        ).all()
        if token
    ] + merged_customer_names(session, tenant_id, customer_id)
    if ctx.contact_domains:
        domain_expr = func.lower(func.split_part(CustomerContact.email, "@", 2))
        shared = session.execute(
            select(domain_expr)
            .join(DimCustomer, DimCustomer.id == CustomerContact.customer_id)
            .where(DimCustomer.tenant_id == tenant_id, domain_expr.in_(ctx.contact_domains))
            .group_by(domain_expr)
            .having(func.count(distinct(CustomerContact.customer_id)) > 1)
        ).all()
        ctx.shared_contact_domains = {normalize_host(str(row[0])) for row in shared}

    pairs = _product_ids_by_source(session, tenant_id, customer_id)
    if pairs:
        from app.services.listing_capture.stock_scope import TIER_ACTIVE, product_tiers

        tiers = product_tiers(session, tenant_id, [pid for _i, pid in pairs])
        if tiers is not None:  # stock scope on: discovery searches for active products only
            pairs = [(i, pid) for i, pid in pairs if tiers.get(int(pid)) == TIER_ACTIVE]
    if pairs:
        by_id = {
            int(p.id): p
            for p in session.scalars(
                select(DimProduct).where(
                    DimProduct.tenant_id == tenant_id, DimProduct.id.in_([pid for _i, pid in pairs])
                )
            ).all()
        }
        ctx.products = [_product_info(by_id[pid], idx) for idx, pid in pairs if pid in by_id]
    return ctx


def merged_customer_names(session: Session, tenant_id: str, customer_id: int) -> list[str]:
    """Names of the customers merged into ``customer_id``, following merge chains (oldest id
    first). A merge seals the loser's name as an alias, but older merges may not have."""
    names: list[str] = []
    seen = {int(customer_id)}
    frontier = {int(customer_id)}
    for _ in range(_MERGE_CHAIN_DEPTH):
        rows = session.execute(
            select(DimCustomer.id, DimCustomer.name)
            .where(
                DimCustomer.tenant_id == tenant_id,
                DimCustomer.merged_into_customer_id.in_(sorted(frontier)),
            )
            .order_by(DimCustomer.id)
            .limit(_MAX_ALIASES)
        ).all()
        frontier = {int(row.id) for row in rows} - seen
        seen |= frontier
        names += [str(row.name) for row in rows if row.name and int(row.id) in frontier]
        if not frontier or len(names) >= _MAX_ALIASES:
            break
    return names[:_MAX_ALIASES]


def rejected_hosts(session: Session, tenant_id: str, customer_id: int) -> set[str]:
    rows = session.scalars(
        select(CustomerWebSite.domain).where(
            CustomerWebSite.tenant_id == tenant_id,
            CustomerWebSite.customer_id == int(customer_id),
            CustomerWebSite.status == WEB_SITE_REJECTED,
        )
    ).all()
    return {normalize_host(str(d)) for d in rows}


# --------------------------------------------------------------------------- pure assembly


def choose_products(products: list[ProductInfo]) -> list[ProductInfo]:
    """Up to 3 products: by source order, then products that have a sales model name, then id."""
    seen: set[int] = set()
    unique: list[ProductInfo] = []
    for product in products:
        if product.id not in seen:
            seen.add(product.id)
            unique.append(product)
    unique.sort(key=lambda p: (p.source_index, p.sales_model_name is None, p.id))
    return unique[:MAX_PRODUCTS_SEARCHED]


def product_queries(product: ProductInfo, country_name: str) -> list[str]:
    """Separate searches for the sales model and the part code. The description is not searched."""
    queries: list[str] = []
    if product.sales_model_name:
        queries.append(f'"{product.sales_model_name}" {country_name}')
    if product.part_number and product.part_number != product.sales_model_name:
        queries.append(f'"{product.part_number}" {country_name}')
    return queries


def name_query(name: str, country_name: str) -> str:
    return f'"{name.strip()}" {country_name}'


def name_variants(name: str, aliases: list[str] | None = None) -> list[str]:
    """The stored name, the name without legal-form suffixes (existing normaliser), then approved
    aliases. Case-insensitively unique, whitespace collapsed, order kept."""
    out: list[str] = []
    seen: set[str] = set()

    def add(value: str | None) -> None:
        text = " ".join((value or "").split())
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)

    add(name)
    for key in customer_similarity_lookup_keys(name):
        add(key)
    for alias in aliases or []:
        add(alias)
    return out


def name_queries(
    name: str, aliases: list[str] | None, country_name: str, limit: int = MAX_NAME_SEARCHES
) -> list[str]:
    """Every variant quoted first, then unquoted, capped at ``limit`` searches."""
    variants = name_variants(name, aliases)
    queries = [name_query(v, country_name) for v in variants]
    queries += [f"{v} {country_name}" for v in variants]
    unique: list[str] = []
    for query in queries:
        if query not in unique:
            unique.append(query)
    return unique[: max(0, limit)]


def name_guess_hosts(name: str, endings: list[str], limit: int = MAX_NAME_GUESSES) -> list[str]:
    """Domains built from the stored name and the tenant's domain endings: the name without its
    legal form and its trading-as parts (the existing normaliser), the words joined
    (``computermania``) and, for a multi-word name, hyphenated (``computer-mania``). Unique, at
    most ``limit``; a label shorter than 3 characters is not guessed."""
    labels: list[str] = []
    for key in customer_similarity_lookup_keys(name) or [name]:
        words = re.findall(r"[a-z0-9]+", key.lower())
        for label in ("".join(words), "-".join(words)):
            if len(label) >= _MIN_GUESS_LABEL and label not in labels:
                labels.append(label)
    suffixes = ["." + ending.strip().lstrip(".").lower() for ending in endings if ending.strip(" .")]
    hosts: list[str] = []
    for label in labels:
        for suffix in suffixes:
            host = label + suffix
            if host not in hosts and _usable_hostname(host):
                hosts.append(host)
    return hosts[: max(0, limit)]


def _result_hosts(outcome: Any, limit: int = HOSTS_PER_QUERY) -> list[tuple[str, int, str]]:
    """The first ``limit`` distinct result hosts with their rank (from 1)."""
    found: list[tuple[str, int]] = []
    for index, result in enumerate(getattr(outcome, "results", None) or [], start=1):
        host = normalize_host(
            getattr(result, "host", None)
            or urlsplit(getattr(result, "url", "") or "").hostname
            or ""
        )
        if not host or any(host == existing for existing, _rank, _url in found):
            continue
        found.append((host, int(getattr(result, "rank", None) or index), str(getattr(result, "url", "") or "")))
        if len(found) >= limit:
            break
    return found


def _usable_hostname(host: str) -> bool:
    try:
        return normalize_domain(host) == host
    except SiteOnboardError:
        return False


class _Pool:
    def __init__(
        self, ctx: CustomerContext, settings: DiscoverySettings, engine_hosts: frozenset[str]
    ) -> None:
        self.ctx = ctx
        self.items: dict[str, Candidate] = {}
        self.excluded = [d.lower() for d in settings.excluded_domains]
        self.engine_hosts = engine_hosts

    def _provider_host(self, host: str) -> bool:
        return any(host == engine or host.endswith("." + engine) for engine in self.engine_hosts)

    def _skip(self, host: str) -> bool:
        if not host or not _usable_hostname(host):
            return True
        return any(host == domain or host.endswith("." + domain) for domain in self.excluded)

    def add(
        self,
        raw_host: str,
        source: str,
        *,
        hit: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        host = normalize_host(raw_host)
        if self._provider_host(host):
            item = self.items.get(host)
            if item is None:
                item = Candidate(host=host, outcome_hint=OUTCOME_DROPPED, drop_reason=DROP_PROVIDER_HOST)
                item.extra["provider_host"] = True
                self.items[host] = item
            return
        if self._skip(host):
            return
        item = self.items.get(host)
        if item is None:
            item = Candidate(host=host)
            self.items[host] = item
        item.sources.add(source)
        if hit is not None:
            item.product_hits.append(hit)
        if extra:
            item.extra.update(extra)

    def finish(self) -> list[Candidate]:
        ctx = self.ctx
        for host, item in self.items.items():
            if host in ctx.own_site_hosts:
                item.gate_key = ctx.own_site_hosts[host]
                item.outcome_hint = OUTCOME_MONITORED
            elif host in ctx.confirmed_hosts:
                item.outcome_hint = OUTCOME_MONITORED
            elif host in ctx.other_site_hosts and SOURCE_USER not in item.sources:
                # Shown, not proposed. A steward who types the domain still reuses that site.
                item.outcome_hint = OUTCOME_DROPPED
                item.drop_reason = DROP_OTHER_CUSTOMER_SITE
        return sorted(self.items.values(), key=lambda c: (-len(c.sources), c.host))


def _add_own_site(
    pool: _Pool,
    ctx: CustomerContext,
    settings: DiscoverySettings,
    search: Search | None,
    resolve: Resolve | None = None,
) -> None:
    # 1. on file. listing_seed is not a source.
    for host in ctx.confirmed_hosts:
        pool.add(host, SOURCE_ON_FILE, extra={"on_file_via": "confirmed"})
    for host in ctx.listing_hosts:
        pool.add(host, SOURCE_ON_FILE, extra={"on_file_via": "listing"})

    # 2. contact email domains (the domain only)
    for domain in ctx.contact_domains:
        if domain in ctx.shared_contact_domains:
            continue
        pool.add(domain, SOURCE_EMAIL)

    # 3. name search: every variant, quoted and unquoted, capped.
    country_name = settings.country_name or ""
    if search is not None and country_name and ctx.name.strip():
        for query in name_queries(ctx.name, ctx.aliases, country_name):
            for host, rank, _url in _result_hosts(search(query)):
                item = pool.items.get(normalize_host(host))
                if item is not None and "name_search_rank" in item.extra:
                    pool.add(host, SOURCE_NAME_SEARCH)  # keep the first query's rank
                else:
                    pool.add(
                        host,
                        SOURCE_NAME_SEARCH,
                        extra={"name_search_rank": rank, "name_search_query": query},
                    )

    # 4. checked name guesses: only a host that resolves; scoring keeps it only on a home page
    # that names the customer, and only for review.
    if resolve is not None and ctx.name.strip():
        for host in name_guess_hosts(ctx.name, settings.domain_endings):
            if host in pool.items or not resolve(host):
                continue
            pool.add(host, SOURCE_GUESS, extra={"name_guess": True})


def _add_product_search(
    pool: _Pool,
    ctx: CustomerContext,
    settings: DiscoverySettings,
    search: Search | None,
    notes: list[str] | None,
) -> None:
    country_name = settings.country_name or ""
    if not ctx.products and notes is not None:
        notes.append("No products on record for this customer")
    if search is None or not country_name:
        return
    for product in choose_products(ctx.products):
        for query in product_queries(product, country_name):
            for host, rank, url in _result_hosts(search(query)):
                pool.add(
                    host,
                    SOURCE_PRODUCT_SEARCH,
                    hit={
                        "product_id": product.id,
                        "product_label": product.label,
                        "query": query,
                        "rank": rank,
                        "url": url,
                    },
                )


def own_site_candidates(
    ctx: CustomerContext,
    settings: DiscoverySettings,
    *,
    search: Search | None,
    engine_hosts: frozenset[str] = frozenset(),
    user_domain: str | None = None,
    resolve: Resolve | None = None,
) -> list[Candidate]:
    """The own-site pass: on file, contact email domains, name search and checked name guesses.
    Pure given ``search`` and ``resolve``."""
    pool = _Pool(ctx, settings, engine_hosts)
    if user_domain:
        pool.add(user_domain, SOURCE_USER)
    else:
        _add_own_site(pool, ctx, settings, search, resolve)
    return pool.finish()


def product_search_candidates(
    ctx: CustomerContext,
    settings: DiscoverySettings,
    *,
    search: Search | None,
    engine_hosts: frozenset[str] = frozenset(),
    notes: list[str] | None = None,
) -> list[Candidate]:
    """The product-search pass: sales model and part code of up to 3 products. Pure."""
    pool = _Pool(ctx, settings, engine_hosts)
    _add_product_search(pool, ctx, settings, search, notes)
    return pool.finish()


def assemble_candidates(
    ctx: CustomerContext,
    settings: DiscoverySettings,
    *,
    search: Search | None,
    resolve: Resolve,
    engine_hosts: frozenset[str] = frozenset(),
    user_domain: str | None = None,
    notes: list[str] | None = None,
) -> list[Candidate]:
    """Both passes for one customer, own sites first. Pure given ``search`` and ``resolve``
    (``resolve`` checks a name guess before its home page is loaded)."""
    pool = _Pool(ctx, settings, engine_hosts)
    if user_domain:
        pool.add(user_domain, SOURCE_USER)
        return pool.finish()
    _add_own_site(pool, ctx, settings, search, resolve)
    _add_product_search(pool, ctx, settings, search, notes)
    return pool.finish()


def merge_product_candidates(
    existing: list[Candidate], found: list[Candidate]
) -> list[Candidate]:
    """Fold product-search hits into candidates the own-site pass already holds (matched by host or
    by the host they redirected from). Returns the hosts that are new and still need loading."""
    by_host: dict[str, Candidate] = {}
    for item in existing:
        by_host[item.host] = item
        if item.redirected_from:
            by_host.setdefault(item.redirected_from, item)
    new: list[Candidate] = []
    for item in found:
        held = by_host.get(item.host)
        if held is None:
            new.append(item)
            continue
        held.sources |= item.sources
        held.product_hits.extend(item.product_hits)
        for key, value in item.extra.items():
            held.extra.setdefault(key, value)
    return new


def gather_candidates(
    session: Session,
    customer: DimCustomer,
    settings: DiscoverySettings,
    *,
    search: Search | None,
    resolve: Resolve,
    engine_hosts: frozenset[str] = frozenset(),
    user_domain: str | None = None,
    notes: list[str] | None = None,
) -> tuple[list[Candidate], CustomerContext]:
    """Read the customer, then assemble its candidates. Reads only; writes nothing."""
    ctx = read_context(session, customer)
    items = assemble_candidates(
        ctx,
        settings,
        search=search,
        resolve=resolve,
        engine_hosts=engine_hosts,
        user_domain=user_domain,
        notes=notes,
    )
    return items, ctx


# --------------------------------------------------------------------------- home pages


def _apply_fetch(item: Candidate, fetched: Fetched) -> None:
    item.http_status = int(fetched.status or 0)
    item.final_url = fetched.final_url
    if fetched.refused == REFUSED_ROBOTS_REDIRECT:
        target = urlsplit(fetched.final_url or "")
        where = (target.path or "/") + ("?…" if target.query else "")
        item.drop_reason = (
            f"The site redirected the check to {target.netloc}{where}, which its robots.txt disallows. "
            "The home page itself was not refused."
        )
        item.robots = "allowed"
        item.extra["redirect_refusal"] = {"requested": item.host, "redirected_to_host": target.netloc, "path": target.path or "/"}
        return
    if fetched.refused is not None:
        item.drop_reason = DROP_ROBOTS if fetched.refused == "robots" else str(fetched.refused)
        item.robots = "disallowed" if fetched.refused == "robots" else "unknown"
        return
    body = fetched.body or ""
    if detect_block(item.http_status, body):
        # A challenge page is not a loaded shop, and its title is not identity evidence.
        item.extra["blocked_by_site"] = True
        item.home = None
        item.robots = "allowed" if item.http_status == 200 else "unknown"
        return
    if item.http_status == 0:
        item.drop_reason = DROP_UNREACHABLE
        return
    if item.http_status != 200:
        item.drop_reason = f"http_{item.http_status}"
        return
    item.robots = "allowed"
    item.home = parse_home(body)
    item.extra["shop"] = shop_evidence_from_html(body, fetched.final_url or "")


def _product_page_url(item: Candidate) -> str | None:
    """The first product-search URL on this host. A hit without a URL has no page to parse."""
    for hit in item.product_hits:
        url = str(hit.get("url") or "")
        if not url:
            continue
        try:
            host = normalize_host(urlsplit(url).hostname or "")
        except ValueError:
            continue
        if host == item.host or host.endswith("." + item.host):
            return url
    return None


def _check_product_page(item: Candidate, getter: Any) -> None:
    """Parse one product-search page when the homepage had neither a Product/Offer nor a price."""
    shop = item.extra.get("shop")
    if not isinstance(shop, dict):
        return
    if shop.get("has_product_or_offer") or shop.get("has_price"):
        return
    url = _product_page_url(item)
    if url is None:
        return
    fetched = getter.get(url, gate_key=item.gate_key, spacing=DEFAULT_SPACING_SECONDS)
    if fetched.refused is not None:
        return
    body = fetched.body or ""
    if detect_block(int(fetched.status or 0), body):
        item.extra["blocked_by_site"] = True
        return
    if int(fetched.status or 0) != 200 or not body:
        return
    page_shop = shop_evidence_from_html(body, fetched.final_url or url)
    if page_shop["has_product_or_offer"] or page_shop["has_price"]:
        item.extra["shop"] = page_shop


def check_product_pages(candidates: list[Candidate], getter: Any) -> None:
    """After the product pass: a loaded candidate that gained product hits gets the product-page
    shop check its home page could not answer."""
    for item in candidates:
        if (
            item.product_hits
            and item.drop_reason is None
            and item.home is not None
            and item.extra.get("blocked_by_site") is not True
        ):
            _check_product_page(item, getter)


def load_homepages(
    candidates: list[Candidate],
    getter: Any,
    *,
    limit: int = MAX_HOMEPAGES_PER_CUSTOMER,
) -> list[Candidate]:
    """Load undecided candidate home pages through the polite getter.

    A candidate that is unreachable, robots-disallowed or not 200 gets a ``drop_reason`` (shown in a
    Preview, never saved). A redirect to a different host replaces the host (``redirected_from``)
    and merges into any candidate already on that host.
    """
    loaded = 0
    for item in candidates:
        if item.outcome_hint == OUTCOME_DROPPED:
            continue
        if loaded >= limit:
            item.outcome_hint = OUTCOME_DROPPED
            item.drop_reason = DROP_NOT_CHECKED
            continue
        loaded += 1
        fetched = getter.get(
            f"https://{item.host}/", gate_key=item.gate_key, spacing=DEFAULT_SPACING_SECONDS
        )
        _apply_fetch(item, fetched)
        if item.drop_reason is None and item.extra.get("blocked_by_site") is not True:
            _check_product_page(item, getter)
        if item.drop_reason is not None and item.outcome_hint != OUTCOME_MONITORED:
            item.outcome_hint = OUTCOME_DROPPED
    return merge_redirects(candidates)


def merge_redirects(candidates: list[Candidate]) -> list[Candidate]:
    """Replace a candidate's host by its final host after a redirect, merging duplicates."""
    merged: dict[str, Candidate] = {}
    for item in candidates:
        if item.http_status == 200 and item.final_url and item.drop_reason is None:
            final_host = normalize_host(urlsplit(item.final_url).hostname or "")
            if final_host and final_host != item.host:
                item.redirected_from = item.host
                item.host = final_host
                if item.gate_key == f"host:{item.redirected_from}":
                    item.gate_key = f"host:{final_host}"
        existing = merged.get(item.host)
        if existing is None:
            merged[item.host] = item
            continue
        # Two candidates ended on one host: keep the one whose home page loaded, union the evidence.
        item_loaded = item.drop_reason is None
        winner, loser = (
            (item, existing)
            if (existing.drop_reason is not None and item_loaded)
            else (existing, item)
        )
        winner.sources |= loser.sources
        winner.product_hits.extend(loser.product_hits)
        for key, value in loser.extra.items():
            winner.extra.setdefault(key, value)
        if winner.redirected_from is None:
            winner.redirected_from = loser.redirected_from
        merged[item.host] = winner
    return list(merged.values())
