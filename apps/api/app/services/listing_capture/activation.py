"""Durable per-listing activation evidence for the pair continuation owner."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.listing_capture import CustomerListing
from app.services.listing_capture.access import listing_scope_conditions


def clear_destination_resolution(listing: CustomerListing) -> None:
    """Discard evidence tied to a previous listing destination."""
    meta = dict(listing.meta_json or {})
    for key in ("page_id", "page_id_destination", "url_verified_at", "url_resolution_refused",
                "url_conflict_listing_id", "consecutive_failures", "last_failure_at"):
        meta.pop(key, None)
    listing.meta_json = meta


def resolution_destination(listing: CustomerListing) -> list[Any]:
    return [listing.url, getattr(listing, "product_id", None)]


def activation_marker(listing: CustomerListing) -> str | None:
    meta = getattr(listing, "meta_json", None)
    activation = meta.get("activation") if isinstance(meta, dict) else None
    marker = activation.get("marker") if isinstance(activation, dict) else None
    return marker if isinstance(marker, str) else None


def stamp_activation(listing: CustomerListing, *, operation: str) -> list[dict[str, Any]]:
    """Record the actual activation in the same transaction as the business decision."""
    if listing.product_id is None or listing.status not in {"active", "out_of_stock", "dead_link"}:
        return []
    marker = sha256(f"{operation}:{listing.id}".encode()).hexdigest()
    if activation_marker(listing) != marker:
        if (listing.meta_json or {}).get("page_id_destination") != resolution_destination(listing):
            clear_destination_resolution(listing)
        meta = dict(listing.meta_json or {})
        meta["activation"] = {"marker": marker}
        meta.pop("url_verified_at", None)
        listing.meta_json = meta
    return [
        {
            "customer_id": listing.customer_id,
            "site_key": listing.marketplace,
            "listing_id": listing.id,
            "marker": marker,
        }
    ]


def mark_observed(listing: CustomerListing, marker: str | None) -> None:
    """Only the observation of the current activation can satisfy its intent."""
    if marker is None or marker != activation_marker(listing):
        return
    meta = dict(listing.meta_json or {})
    meta["activation"] = {"marker": marker, "observed_marker": marker}
    listing.meta_json = meta


def pending_activations(
    session: Session, tenant_id: str, *, customer_id: int | None = None, site_key: str | None = None
) -> list[dict[str, Any]]:
    """Recover committed intent even if the broker or continuation store failed."""
    stmt = select(
        CustomerListing.id,
        CustomerListing.customer_id,
        CustomerListing.marketplace,
        CustomerListing.meta_json,
    ).where(
        *listing_scope_conditions(tenant_id),
        CustomerListing.product_id.is_not(None),
        CustomerListing.status.in_(("active", "out_of_stock", "dead_link")),
        CustomerListing.meta_json["activation"]["marker"].astext.is_not(None),
    )
    if customer_id is not None:
        stmt = stmt.where(CustomerListing.customer_id == customer_id)
    if site_key is not None:
        stmt = stmt.where(CustomerListing.marketplace == site_key)
    result = []
    for listing_id, cid, key, meta in session.execute(stmt).all():
        activation = (meta or {}).get("activation") or {}
        marker = activation.get("marker")
        if isinstance(marker, str) and marker != activation.get("observed_marker"):
            result.append(
                {"listing_id": listing_id, "customer_id": cid, "site_key": key, "marker": marker}
            )
    return result
