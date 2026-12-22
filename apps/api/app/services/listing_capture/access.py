"""Ownership and product-line authorization for listing decisions."""

from __future__ import annotations

from ipaddress import ip_address
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.product_line_scope import (
    ALL_PRODUCT_LINES,
    NO_PRODUCT_LINES,
    request_editable_product_lines,
    request_product_lines,
)
from app.models.customer_web_site import WEB_SITE_CONFIRMED, CustomerWebSite
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.services.listing_capture.adapters import SiteConfig
from app.services.listing_capture.web_discovery.scoring import normalize_host


def product_visible(product: DimProduct | None, *, editable: bool = False) -> bool:
    if product is None:
        return False
    scope = request_editable_product_lines.get() if editable else request_product_lines.get()
    if scope is None or scope == ALL_PRODUCT_LINES:
        return True
    if not scope or NO_PRODUCT_LINES in scope:
        return False
    return str(product.product_line or "").strip() in scope


def product_scope_conditions(tenant_id: str, *, editable: bool = False) -> list:
    conditions = [DimProduct.tenant_id == tenant_id]
    scope = request_editable_product_lines.get() if editable else request_product_lines.get()
    if scope is not None and scope != ALL_PRODUCT_LINES:
        conditions.append(func.trim(DimProduct.product_line).in_(scope - {NO_PRODUCT_LINES}))
    return conditions


def listing_scope_conditions(tenant_id: str) -> list:
    return [
        CustomerListing.customer_id.in_(
            select(DimCustomer.id).where(
                DimCustomer.tenant_id == tenant_id,
                DimCustomer.merged_into_customer_id.is_(None),
            )
        ),
        or_(
            CustomerListing.product_id.is_(None),
            CustomerListing.product_id.in_(
                select(DimProduct.id).where(*product_scope_conditions(tenant_id)),
            ),
        ),
    ]


def require_product(
    session: Session, tenant_id: str, product_id: int, *, editable: bool = True
) -> DimProduct:
    product = session.get(DimProduct, int(product_id), populate_existing=True)
    if product is None or str(product.tenant_id) != str(tenant_id) or not product_visible(product):
        raise ValueError("product not available in this scope")
    if editable and not product_visible(product, editable=True):
        raise ValueError("product is not editable")
    return product


def require_customer(session: Session, tenant_id: str, customer_id: int) -> DimCustomer:
    customer = session.get(DimCustomer, int(customer_id), populate_existing=True)
    if (
        customer is None
        or str(customer.tenant_id) != str(tenant_id)
        or customer.merged_into_customer_id is not None
    ):
        raise ValueError("customer not available in this scope")
    return customer


def require_listing(
    session: Session,
    tenant_id: str,
    listing_id: int,
    *,
    lock: bool = True,
    editable: bool = True,
) -> CustomerListing:
    stmt = (
        select(CustomerListing)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(
            CustomerListing.id == listing_id,
            DimCustomer.tenant_id == tenant_id,
            DimCustomer.merged_into_customer_id.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(of=CustomerListing)
    listing = session.scalar(stmt)
    if listing is None:
        raise ValueError("listing not available in this scope")
    if listing.product_id is not None:
        require_product(session, tenant_id, listing.product_id, editable=editable)
    return listing


def pair_scope(customer_id: int | None, site_key: str | None) -> str | None:
    normalized = str(site_key or "").strip().lower()
    if customer_id is None and site_key is None:
        return None
    if customer_id is None or not normalized:
        raise ValueError("customer_id and site_key are required together")
    return normalized


def validate_listing_url(
    session: Session, site: SiteConfig, customer_id: int | None, url: str
) -> str:
    """Validate against persisted site evidence without a network request."""
    value = url.strip()
    try:
        parts = urlsplit(value)
        host = normalize_host(parts.hostname or "")
        from app.services.listing_capture.site_onboarding import normalize_domain

        normalize_domain(host)
        try:
            public = ip_address(host).is_global
        except ValueError:
            public = True  # Domain DNS and each redirect are checked by the fetcher.
        valid = (
            len(value) <= 1024
            and parts.scheme in {"https", "http"}
            and host
            and public
            and parts.port in {None, 80, 443}
            and parts.username is None
            and parts.password is None
            and not any(c.isspace() or ord(c) < 32 for c in value)
            and "\\" not in value
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("a valid HTTP(S) product URL of at most 1024 characters is required")

    def evidence_host(value: str) -> str:
        try:
            return normalize_host(urlsplit(value).hostname or "")
        except ValueError:
            return ""

    hosts = {
        evidence_host(pattern)
        for pattern in (
            site.product_url_pattern,
            site.search_url_pattern,
        )
        if pattern
    }
    assoc = select(CustomerWebSite.domain).where(
        CustomerWebSite.tenant_id == site.tenant_id,
        CustomerWebSite.site_id == site.id,
        CustomerWebSite.status == WEB_SITE_CONFIRMED,
    )
    listings = (
        select(CustomerListing.url)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(
            DimCustomer.tenant_id == site.tenant_id,
            DimCustomer.merged_into_customer_id.is_(None),
            CustomerListing.marketplace == site.site_key,
        )
    )
    if customer_id is not None:
        assoc = assoc.where(CustomerWebSite.customer_id == customer_id)
        listings = listings.where(CustomerListing.customer_id == customer_id)
    hosts.update(normalize_host(domain) for domain in session.scalars(assoc).all())
    # Legacy manually registered pairs can predate a site association and a learned
    # pattern. Once stronger site evidence exists it defines the permitted host.
    if not hosts - {""}:
        hosts.update(evidence_host(existing) for existing in session.scalars(listings).all())
    if host not in hosts:
        raise ValueError("product URL does not belong to the confirmed site")
    return value
