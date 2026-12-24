"""Decide what to do with a candidate site. Pure: no database, no network, no clock.

A site is saved automatically only on exact evidence from three independent signals:

- ``name_exact``: the domain's name part equals one of the customer's name keys (exact string
  equality, never a fuzzy score),
- ``country_match``: the tenant's country, from the domain ending or the home page,
- ``found_by_product_search``: a web search for one of the customer's products returned the site.

A review queue holds only a site with an exact identity signal for that customer. A product-search
hit with no identity is another seller, unless the checked page has no shop evidence, in which
case it is dropped. A loaded page with no shop evidence is dropped. The ranking of the queue is a
display order, not a score.

A site that blocks automated checks (a challenge page, or a home page that redirects to a path its
robots.txt disallows) goes to review when its domain name and its country ending both match the
customer; it is never auto-accepted and no block is bypassed. When two or more sites claim one
customer, the weaker ones carry ``possible_lookalike`` and go to review, never auto-accept.

A checked name guess (a domain built from the customer's name and a tenant domain ending, with no
other own-site source) is never auto-accepted (D-0154). On its own it is kept only when its fetched
home page names the customer, and then goes to review. When a product search also found it, the
ordinary rules apply (including the blocked-site review) with auto-accept capped at review.

The customer's other approved names (aliases, dealer groups, merged-in names, and any name exactly
as written, "Acme Corp" -> ``acmecorp``) identify a site by the same key equality, for review only:
they never count as ``name_exact``, so they never lead to auto-accept (``names.py`` builds them).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from tldextract import TLDExtract

from app.services.imports.dsi_customer_name_normalization import (
    customer_similarity_lookup_keys,
    split_trading_as_raw_parts,
)
from app.services.listing_capture.web_discovery.homepage import HomeSignals

OUTCOME_AUTO = "auto_accept"
OUTCOME_USER = "user_confirmed"
OUTCOME_QUEUE = "steward_queue"
OUTCOME_MONITORED = "already_monitored"
OUTCOME_REJECTED = "already_rejected"
OUTCOME_DROPPED = "dropped"
OUTCOME_BLOCKED = "blocked_by_site"
OUTCOME_OTHER_SELLER = "other_seller"

REASON_BLOCKED = "This site blocks automated checks"
REASON_NO_SHOP = "no shop evidence"
REASON_PROVIDER_HOST = "This host is the search provider"
REASON_OTHER_SELLER = "Found only by a product search"
REASON_NO_IDENTITY = "No exact identity for this customer"
REASON_GUESS_MATCH = "Domain built from the customer name; its home page names this customer"
REASON_GUESS_NO_MATCH = "Domain built from the customer name; its home page does not name this customer"
LOOKALIKE_PREFIX = "Possible lookalike of "

SOURCE_ON_FILE = "on_file"
SOURCE_EMAIL = "email"
SOURCE_PRODUCT_SEARCH = "product_search"
SOURCE_NAME_SEARCH = "name_search"
SOURCE_GUESS = "guess"
SOURCE_USER = "user"

MAX_QUEUED_PER_CUSTOMER = 5

HOW_CCTLD = "cctld"
HOW_ADDRESS = "address_country"
HOW_LOCALE = "page_locale"

# "Acme | Shop", "Acme - Shop", "Shop: Acme", "Acme · Shop". A hyphen or dash splits only when
# spaces surround it, so "e-shop" stays one word.
_TITLE_SPLIT = re.compile(r"\s*[|:·]\s*|\s+[–—-]\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]")
_WORDS = re.compile(r"[a-z0-9]+")


# No suffix downloads or disk cache: use the package's bundled PSL snapshot.
_DOMAIN_EXTRACTOR = TLDExtract(suffix_list_urls=(), cache_dir=None)


@lru_cache(maxsize=32)
def _extractor_for_endings(endings: tuple[str, ...]) -> TLDExtract:
    return TLDExtract(suffix_list_urls=(), cache_dir=None, extra_suffixes=endings)


def host_from_url(value: str | None) -> str:
    """Extract a host while preserving its subdomains; no network or suffix refresh."""
    parts = _DOMAIN_EXTRACTOR(value or "")
    return normalize_host(
        ".".join(part for part in (parts.subdomain, parts.domain, parts.suffix) if part)
    )


def normalize_host(host: str) -> str:
    return (host or "").strip().lower().rstrip(".").removeprefix("www.")


def customer_keys(name: str | None) -> list[str]:
    """Customer name keys from the existing normaliser, reduced to non-empty ``a-z0-9``."""
    out: list[str] = []
    for key in customer_similarity_lookup_keys(name):
        reduced = _NON_ALNUM.sub("", key.lower())
        if reduced and reduced not in out:
            out.append(reduced)
    return out


def written_keys(name: str | None) -> list[str]:
    """Keys for the name as written, legal words kept ("Acme Corp" -> ``acmecorp``): one for each
    part of a trading-as name, else one for the whole name."""
    out: list[str] = []
    for part in split_trading_as_raw_parts(name) or (name or "",):
        key = _NON_ALNUM.sub("", part.lower())
        if key and key not in out:
            out.append(key)
    return out


def matched_ending(host: str, endings: list[str]) -> str | None:
    """The longest configured ending the host ends with (with a name part before it)."""
    host = normalize_host(host)
    for ending in sorted(endings, key=len, reverse=True):
        if host.endswith(ending) and len(host) > len(ending):
            return ending
    return None


def domain_key(host: str, endings: list[str]) -> str:
    """The registrable name from the offline PSL, extended by tenant-configured endings.

    Unknown suffixes retain S1's last-label fallback. Tenant endings are still
    the sole source for ending/country evidence; the PSL never supplies country.
    """
    host = normalize_host(host)
    ending = matched_ending(host, endings)
    extractor = _extractor_for_endings((ending.lstrip("."),)) if ending else _DOMAIN_EXTRACTOR
    parts = extractor(host)
    if not parts.suffix and parts.subdomain:
        # tldextract puts an unknown final label in domain. Treat that label as
        # an extra suffix, preserving S1 without manually splitting the host.
        parts = _extractor_for_endings((parts.domain,))(host)
    return parts.domain.replace("-", "")


def leading_keys(name: str | None) -> list[str]:
    """Keys for the leading whole words of a multi-word name, shortest first.

    "Alpha Beta Gamma" gives ``alpha`` and ``alphabeta``. The full name is not included (that is
    ``customer_keys``), and a single-word name has none. Whole words only: no substring or
    similarity score.
    """
    words = _WORDS.findall((name or "").lower())
    out: list[str] = []
    for count in range(1, len(words)):
        key = "".join(words[:count])
        if key and key not in out:
            out.append(key)
    return out


def name_match(
    host: str,
    name: str | None,
    endings: list[str],
    other_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``other_names`` is key -> approved name (``names.HeldNames.match``). ``alias`` is the name
    whose key equals the domain when the stored name's keys do not: review only."""
    keys = customer_keys(name)
    dk = domain_key(host, endings)
    exact = bool(dk) and dk in keys
    # Weaker than exact: the domain is the start of the name. Review queue only, never auto-saved.
    leading = bool(dk) and not exact and dk in leading_keys(name)
    alias = (other_names or {}).get(dk) if dk and not exact else None
    return {
        "exact": exact,
        "leading": leading,
        "alias": alias,
        "customer_keys": keys,
        "domain_key": dk,
    }


def country_match(
    host: str,
    endings: list[str],
    country: dict[str, str] | None,
    home: HomeSignals | None,
) -> dict[str, Any]:
    """``{"value": bool, "how": "cctld"|"address_country"|"page_locale"|None}``."""
    if not country:
        return {"value": False, "how": None}
    code = country["code"].lower()
    ending = matched_ending(host, endings)
    if ending is not None:
        last = ending.rsplit(".", 1)[-1]
        if len(last) == 2 and last == code:
            return {"value": True, "how": HOW_CCTLD}
    if home is not None:
        wanted = {country["code"].casefold(), country["name"].casefold()}
        if any(value.casefold() in wanted for value in home.address_countries):
            return {"value": True, "how": HOW_ADDRESS}
        for tag in (home.html_lang, home.og_locale):
            parts = re.split(r"[-_]", tag or "")
            if any(len(part) == 2 and part.lower() == code for part in parts[1:]):
                return {"value": True, "how": HOW_LOCALE}
    return {"value": False, "how": None}


def _segment_keys(text: str | None) -> set[str]:
    return set(customer_keys(text)) if text else set()


def homepage_match(
    home: HomeSignals | None,
    keys: list[str],
    leading: list[str] | None = None,
    other_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The home page names the customer: ``og:site_name``, a JSON-LD organisation name, or a title
    segment whose normalised key equals one of the customer's keys (or, for the review queue, the
    leading whole words of a multi-word name). Failing that, one of its other approved names
    (``other_names``, key -> name), reported in ``alias``."""
    if home is None:
        return {"match": False, "via": None, "alias": None}
    said = [("og_site_name", home.og_site_name)]
    said += [("org_name", org) for org in home.org_names]
    said += [("title", segment) for segment in _TITLE_SPLIT.split(home.title or "")]
    wanted = set(keys) | set(leading or [])
    for via, text in said:
        if _segment_keys(text) & wanted:
            return {"match": True, "via": via, "alias": None}
    if other_names:
        for via, text in said:
            for key in [*written_keys(text), *customer_keys(text)]:
                if key in other_names:
                    return {"match": True, "via": via, "alias": other_names[key]}
    return {"match": False, "via": None, "alias": None}


def build_evidence(
    *,
    host: str,
    customer_name: str | None,
    sources: set[str],
    endings: list[str],
    country: dict[str, str] | None,
    home: HomeSignals | None,
    http_status: int | None,
    final_url: str | None,
    robots: str,
    product_hits: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
    other_names: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The evidence shown in a Preview and stored with a saved site. No email address, ever."""
    names = name_match(host, customer_name, endings, other_names)
    matched = homepage_match(home, names["customer_keys"], leading_keys(customer_name), other_names)
    evidence: dict[str, Any] = {
        "sources": sorted(sources),
        "name_match": names,
        "ending_match": matched_ending(host, endings),
        "country_match": country_match(host, endings, country, home),
        "homepage": {
            "http_status": http_status,
            "final_url": final_url,
            "title": home.title if home else None,
            "org_name": (home.org_names[0] if home and home.org_names else None)
            or (home.og_site_name if home else None),
            "match": matched["match"],
            "via": matched["via"],
            "alias": matched["alias"],
        },
        "product_search_hits": list(product_hits),
        "robots": robots,
    }
    if home is not None:
        # Kept so Apply can re-derive the decision from what the page said.
        evidence["home_signals"] = home.to_dict()
    if extra:
        evidence.update(extra)
    return evidence


def _bool(value: Any) -> bool:
    return value is True


def _sources(evidence: dict[str, Any]) -> set[str]:
    return {str(item) for item in (evidence.get("sources") or [])}


def has_exact_identity(evidence: dict[str, Any]) -> bool:
    """Exact signals only: domain-name equality, the homepage name match, or a known source.

    Homepage match is ``og:site_name``, an organisation name, or a title segment, each compared
    by the existing key equality. Nothing here is a substring or a similarity score.
    """
    names = evidence.get("name_match") or {}
    keys = [str(key) for key in names.get("customer_keys") or []]
    domain_key = str(names.get("domain_key") or "")
    if domain_key and domain_key in keys:
        return True
    if names.get("leading") is True or names.get("alias"):
        return True
    if (evidence.get("homepage") or {}).get("match") is True:
        return True
    return bool(_sources(evidence) & {SOURCE_ON_FILE, SOURCE_EMAIL, SOURCE_USER})


def site_blocks_checks(evidence: dict[str, Any]) -> bool:
    """A challenge page, or a home page redirected to a path its robots.txt disallows."""
    return (
        evidence.get("blocked_by_site") is True
        or (evidence.get("homepage") or {}).get("blocked") is True
        or isinstance(evidence.get("redirect_refusal"), dict)
    )


def own_site_blocked(evidence: dict[str, Any]) -> bool:
    """A blocking site whose domain name (exact, leading words or another approved name) and
    country ending match."""
    if not site_blocks_checks(evidence):
        return False
    names = evidence.get("name_match") or {}
    keys = [str(key) for key in names.get("customer_keys") or []]
    domain_key = str(names.get("domain_key") or "")
    name_ok = (
        (bool(domain_key) and domain_key in keys)
        or names.get("leading") is True
        or bool(names.get("alias"))
    )
    country = evidence.get("country_match") or {}
    return name_ok and country.get("value") is True and country.get("how") == HOW_CCTLD


def guess_only(evidence: dict[str, Any]) -> bool:
    """A checked name guess with no other own-site source (on file, email, steward, name search).
    A product-search hit on the same host does not lift it out of review."""
    sources = _sources(evidence)
    return SOURCE_GUESS in sources and not (
        sources & {SOURCE_ON_FILE, SOURCE_EMAIL, SOURCE_USER, SOURCE_NAME_SEARCH}
    )


def has_steward_provenance(evidence: dict[str, Any]) -> bool:
    """On file, from a contact email, or entered by a steward."""
    return bool(_sources(evidence) & {SOURCE_ON_FILE, SOURCE_EMAIL, SOURCE_USER})


def lookalike_strength(evidence: dict[str, Any]) -> tuple[int, int, int, int]:
    """Evidence order for sites claiming one customer (higher is stronger): exact domain name,
    country ending, home page names the customer, robots allowed."""
    names = evidence.get("name_match") or {}
    keys = [str(key) for key in names.get("customer_keys") or []]
    domain_key = str(names.get("domain_key") or "")
    country = evidence.get("country_match") or {}
    return (
        1 if bool(domain_key) and domain_key in keys else 0,
        1 if country.get("value") is True and country.get("how") == HOW_CCTLD else 0,
        1 if (evidence.get("homepage") or {}).get("match") is True else 0,
        1 if evidence.get("robots") == "allowed" else 0,
    )


def _lookalike_of(evidence: dict[str, Any]) -> str | None:
    flag = evidence.get("possible_lookalike")
    if isinstance(flag, dict) and flag.get("stronger"):
        return str(flag["stronger"])
    return None


def _queue_reason(evidence: dict[str, Any]) -> str:
    names = evidence.get("name_match") or {}
    if names.get("exact") is True:
        return "The domain name matches this customer"
    if names.get("alias"):
        return f"The domain name matches “{names['alias']}”, an approved name for this customer"
    if names.get("leading") is True:
        return "The domain name is the start of this customer's name"
    homepage = evidence.get("homepage") or {}
    if homepage.get("match") is True:
        if homepage.get("alias"):
            return f"The home page names “{homepage['alias']}”, an approved name for this customer"
        via = homepage.get("via")
        if via == "og_site_name":
            return "The home page site name matches this customer"
        if via == "org_name":
            return "The home page organisation name matches this customer"
        if via == "title":
            return "The home page title matches this customer"
        return "The home page names this customer"
    sources = _sources(evidence)
    if SOURCE_ON_FILE in sources:
        return "This domain is on file for this customer"
    if SOURCE_EMAIL in sources:
        return "This domain is on an email for this customer"
    if SOURCE_USER in sources:
        return "Entered for this customer"
    return "Exact identity is on file for this customer"


def _shop_missing(evidence: dict[str, Any]) -> bool:
    """True when a checked page had neither a Product/Offer nor a parsed price.

    A product-search hit is not shop evidence until its page has been parsed into ``shop``.
    """
    shop = evidence.get("shop")
    if not isinstance(shop, dict) or shop.get("checked") is not True:
        return False
    return shop.get("has_product_or_offer") is not True and shop.get("has_price") is not True


def explain(
    evidence: dict[str, Any],
    *,
    user_entered: bool = False,
    rejected: bool = False,
    already_monitored: bool = False,
) -> tuple[str, str | None]:
    """Outcome and the plain reason. Preview, Apply and the queue read all use this.

    A stored plan cannot raise an item to ``auto_accept`` by editing its outcome: the outcome is
    derived from the evidence. Exact identity, country, a product-search hit, a loaded home page
    and robots allowed still auto-accept, unless the site blocked the fetch or the host is the
    search provider.
    """
    if rejected:
        return OUTCOME_REJECTED, None
    if already_monitored:
        return OUTCOME_MONITORED, None
    stronger = _lookalike_of(evidence)
    if evidence.get("provider_host") is True and not user_entered:
        return OUTCOME_DROPPED, REASON_PROVIDER_HOST
    if guess_only(evidence) and not user_entered:
        sources = _sources(evidence)
        if SOURCE_PRODUCT_SEARCH in sources:
            # Found by a product search too: the rules without the guess, never above review.
            searched_only = dict(evidence, sources=sorted(sources - {SOURCE_GUESS}))
            outcome, reason = explain(searched_only)
            if outcome == OUTCOME_AUTO:
                return OUTCOME_QUEUE, (LOOKALIKE_PREFIX + stronger) if stronger else _queue_reason(evidence)
            return outcome, reason
        # A guess alone is kept only on a loaded home page that names the customer, for review.
        homepage = evidence.get("homepage") or {}
        if homepage.get("match") is not True or int(homepage.get("http_status") or 0) != 200:
            return OUTCOME_DROPPED, REASON_GUESS_NO_MATCH
        return OUTCOME_QUEUE, (LOOKALIKE_PREFIX + stronger) if stronger else REASON_GUESS_MATCH
    if own_site_blocked(evidence) and not user_entered:
        # Review only: the name and the country ending match, but the site refused the check.
        return OUTCOME_QUEUE, (LOOKALIKE_PREFIX + stronger) if stronger else REASON_BLOCKED
    if evidence.get("blocked_by_site") is True or (evidence.get("homepage") or {}).get("blocked") is True:
        return OUTCOME_BLOCKED, REASON_BLOCKED
    if evidence.get("provider_host") is True:
        return OUTCOME_DROPPED, REASON_PROVIDER_HOST
    if not has_exact_identity(evidence) and SOURCE_PRODUCT_SEARCH in _sources(evidence):
        # Same shop check as the later drop: a checked page with neither a Product/Offer
        # nor a parsed price is not another seller.
        if _shop_missing(evidence):
            return OUTCOME_DROPPED, REASON_NO_SHOP
        return OUTCOME_OTHER_SELLER, REASON_OTHER_SELLER
    names = evidence.get("name_match") or {}
    keys = [str(key) for key in names.get("customer_keys") or []]
    domain_key = str(names.get("domain_key") or "")
    exact = bool(domain_key) and domain_key in keys
    country = _bool((evidence.get("country_match") or {}).get("value"))
    searched = bool(evidence.get("product_search_hits"))
    home_ok = int((evidence.get("homepage") or {}).get("http_status") or 0) == 200
    robots_ok = evidence.get("robots") == "allowed"
    # A retailer home page rarely carries a price or Product markup, so its absence never removes a
    # site that has identity. Shop evidence only separates other sellers (above).
    if user_entered:
        return OUTCOME_USER, "Entered for this customer"
    if stronger is not None and has_exact_identity(evidence):
        return OUTCOME_QUEUE, LOOKALIKE_PREFIX + stronger
    if exact and country and searched and home_ok and robots_ok:
        return OUTCOME_AUTO, None
    if not has_exact_identity(evidence):
        if _shop_missing(evidence):
            return OUTCOME_DROPPED, REASON_NO_SHOP
        return OUTCOME_DROPPED, REASON_NO_IDENTITY
    return OUTCOME_QUEUE, _queue_reason(evidence)


def decide(
    evidence: dict[str, Any],
    *,
    user_entered: bool = False,
    rejected: bool = False,
    already_monitored: bool = False,
) -> str:
    """The outcome for a candidate that loaded."""
    return explain(
        evidence,
        user_entered=user_entered,
        rejected=rejected,
        already_monitored=already_monitored,
    )[0]


def rank_key(evidence: dict[str, Any]) -> tuple[int, int, int, int, int, int, int]:
    """Sort key (ascending = best first): not a lookalike, name, country, product hits, home page,
    on file, email.

    A display order for the review queue, not a score."""
    sources = set(evidence.get("sources") or [])
    names = evidence.get("name_match") or {}
    return (
        1 if _lookalike_of(evidence) else 0,
        0 if names.get("exact") else (1 if names.get("alias") or names.get("leading") else 2),
        0 if (evidence.get("country_match") or {}).get("value") else 1,
        -len(evidence.get("product_search_hits") or []),
        0 if (evidence.get("homepage") or {}).get("match") else 1,
        0 if SOURCE_ON_FILE in sources else 1,
        0 if SOURCE_EMAIL in sources else 1,
    )
