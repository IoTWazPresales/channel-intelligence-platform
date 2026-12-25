"""Learn a product page link, then remember the decision.

Order: the stored confirmed link, then the registered URL when the page's barcode or model
matches the product, then a barcode search, then a model search. A single corroborated match
is stored confirmed. Anything else waits for a steward. A reject and "not on this site" are
remembered. A report stock code is never the link and never the match.

A confirmed link whose page later shows a different product is marked stale and learned again.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.services.listing_capture.activation import clear_destination_resolution, activation_marker
from app.models.listing_site import ListingSite
from app.models.listing_link import (
    LINK_CONFIRMED,
    LINK_REJECTED,
    LINK_STALE,
    QUEUE_CONFIRMED,
    QUEUE_NOT_ON_SITE,
    QUEUE_OPEN,
    QUEUE_REJECTED,
    ListingLink,
    ListingLinkQueue,
)
from app.services.listing_capture.adapters import SiteConfig, adapter_module
from app.services.listing_capture.access import require_customer, require_listing, require_product, validate_listing_url
from app.services.listing_capture.adapters.rest_buybox import fetch as rest_fetch
from app.services.listing_capture.adapters.rest_buybox import parse_body, product_url
from app.services.listing_capture.identity import (
    corroboration,
    page_facts_from_html,
    page_facts_from_json,
    product_models,
)
from app.services.listing_capture.web_discovery.matching import page_identity
from app.services.steward_audit import record_steward_audit_sync


def confirmed_link(session: Session, site_id: int, product_id: int) -> ListingLink | None:
    row = session.scalars(
        select(ListingLink).where(
            ListingLink.site_id == int(site_id),
            ListingLink.product_id == int(product_id),
            ListingLink.status == LINK_CONFIRMED,
        ).execution_options(populate_existing=True)
    ).first()
    return row if isinstance(row, ListingLink) else None


def _rejected_urls(session: Session, site_id: int, product_id: int) -> set[str]:
    rows = session.scalars(
        select(ListingLink.url).where(
            ListingLink.site_id == int(site_id),
            ListingLink.product_id == int(product_id),
            ListingLink.status == LINK_REJECTED,
        )
    ).all()
    return {str(u) for u in rows if isinstance(u, str)}


def _not_on_site(session: Session, site_id: int, product_id: int) -> bool:
    row = session.scalars(
        select(ListingLinkQueue.id).where(
            ListingLinkQueue.site_id == int(site_id),
            ListingLinkQueue.product_id == int(product_id),
            ListingLinkQueue.status == QUEUE_NOT_ON_SITE,
        )
    ).first()
    return row is not None


def _open_queue(
    session: Session,
    site_id: int,
    product_id: int | None,
    *,
    listing_id: int | None = None,
) -> ListingLinkQueue | None:
    if product_id is None:
        if listing_id is None:
            return None
        target = (
            ListingLinkQueue.product_id.is_(None),
            ListingLinkQueue.listing_id == int(listing_id),
        )
    else:
        target = (ListingLinkQueue.product_id == int(product_id),)
    row = session.scalars(
        select(ListingLinkQueue).where(
            ListingLinkQueue.site_id == int(site_id),
            *target,
            ListingLinkQueue.status == QUEUE_OPEN,
        ).execution_options(populate_existing=True)
    ).first()
    return row if isinstance(row, ListingLinkQueue) else None


def lock_product_decision(session: Session, site_id: int, product_id: int) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"listing-link:{site_id}:{product_id}"})


def _validate_site_product(session: Session, site: SiteConfig, product_id: int) -> None:
    stored = session.get(ListingSite, int(site.id), populate_existing=True)
    if stored is None or stored.tenant_id != site.tenant_id or stored.site_key != site.site_key:
        raise ValueError("site not available in this scope")
    require_product(session, site.tenant_id, product_id)


def _candidate_urls(candidates: list[dict[str, Any]] | None) -> list[str]:
    return [
        str(candidate.get("url") or "")
        for candidate in candidates or []
        if isinstance(candidate, dict)
    ]


def _same_open_case(
    row: ListingLinkQueue,
    *,
    reason: str,
    listing_id: int | None,
    candidates: list[dict[str, Any]],
) -> bool:
    return (
        row.reason == reason
        and row.listing_id == listing_id
        and _candidate_urls(row.candidates) == _candidate_urls(candidates)
    )


def queue_case(
    session: Session,
    *,
    site: SiteConfig,
    product_id: int,
    customer_id: int | None,
    listing_id: int | None,
    reason: str,
    candidates: list[dict[str, Any]],
    evidence: dict[str, Any],
) -> str:
    if site.id is None:
        return "site_not_stored"
    lock_product_decision(session, site.id, product_id)
    _validate_site_product(session, site, product_id)
    if customer_id is not None:
        require_customer(session, site.tenant_id, customer_id)
    if _not_on_site(session, site.id, product_id):
        return "previously_decided"
    rejected = _rejected_urls(session, site.id, product_id)
    allowed_candidates = [candidate for candidate in candidates if candidate.get("url") not in rejected]
    if candidates and not allowed_candidates:
        return "previously_decided"
    candidates = allowed_candidates
    row = _open_queue(session, site.id, product_id)
    if row is not None and (row.customer_id != customer_id or row.listing_id != listing_id):
        return "shared_review_pending"
    evidence = deepcopy(evidence)
    if reason == "changed_destination":
        remembered = confirmed_link(session, int(site.id), int(product_id))
        evidence["confirmed_url"] = None if remembered is None else remembered.url
    if listing_id is not None:
        listing = session.get(CustomerListing, int(listing_id))
        if not isinstance(listing, CustomerListing) or listing.customer_id != customer_id or listing.marketplace != site.site_key or listing.product_id != product_id:
            raise ValueError("listing and review target do not match")
        if not candidates and listing.url in rejected:
            return "previously_decided"
        evidence["listing_url"] = listing.url
    elif not candidates and rejected:
        return "previously_decided"
    if row is None:
        row = ListingLinkQueue(
            tenant_id=site.tenant_id,
            site_id=int(site.id),
            product_id=int(product_id),
            customer_id=int(customer_id) if customer_id is not None else None,
            listing_id=int(listing_id) if listing_id is not None else None,
            reason=reason,
            candidates=candidates,
            status=QUEUE_OPEN,
            evidence=evidence,
        )
        session.add(row)
    elif _same_open_case(row, reason=reason, listing_id=listing_id, candidates=candidates):
        session.flush()
        return "saved"
    else:
        return "review_pending"
    session.flush()
    return "saved"


def queue_listing_case(
    session: Session,
    *,
    site: SiteConfig,
    listing: CustomerListing,
    reason: str,
    candidates: list[dict[str, Any]],
    evidence: dict[str, Any],
) -> ListingLinkQueue:
    """Queue a listing that has no product, without inventing a product target."""
    customer = require_customer(session, site.tenant_id, int(listing.customer_id))
    listing = require_listing(session, site.tenant_id, int(listing.id))
    if (
        site.id is None
        or not isinstance(customer, DimCustomer)
        or str(customer.tenant_id) != site.tenant_id
        or listing.product_id is not None
        or str(listing.marketplace).strip().lower() != site.site_key
    ):
        raise ValueError("listing and site must belong to the same tenant and site")
    stored = session.get(ListingSite, int(site.id), populate_existing=True)
    if stored is None or stored.tenant_id != site.tenant_id or stored.site_key != site.site_key:
        raise ValueError("site not available in this scope")
    row = _open_queue(session, site.id, None, listing_id=int(listing.id))
    if row is None:
        row = ListingLinkQueue(
            tenant_id=site.tenant_id,
            site_id=int(site.id),
            product_id=None,
            customer_id=int(listing.customer_id),
            listing_id=int(listing.id),
            status=QUEUE_OPEN,
            reason=reason,
            candidates=deepcopy(candidates),
            evidence=deepcopy(evidence),
        )
    else:
        row.reason = reason
        row.candidates = deepcopy(candidates)
        row.evidence = deepcopy(evidence)
    session.add(row)
    session.flush()
    return row


def remember_link(
    session: Session,
    *,
    site: SiteConfig,
    product_id: int,
    url: str,
    status: str,
    evidence: dict[str, Any],
    actor: str | None,
) -> ListingLink | None:
    """Store a confirm, reject, or stale decision. One confirmed link per site and product."""
    if site.id is None or not url:
        return None
    lock_product_decision(session, site.id, product_id)
    _validate_site_product(session, site, product_id)
    try:
        url = validate_listing_url(session, site, None, url)
    except ValueError:
        if evidence.get("steward"):
            raise
        return None
    if status == LINK_REJECTED and url in _rejected_urls(session, site.id, product_id):
        return None
    if status == LINK_CONFIRMED:
        if url in _rejected_urls(session, site.id, product_id) or _not_on_site(session, site.id, product_id):
            return None
        current = confirmed_link(session, site.id, product_id)
        if current is not None and current.url != url:
            if not evidence.get("steward"):
                return None
            current.status = LINK_STALE
            session.add(current)
            # Release the partial unique key before inserting the replacement.
            session.flush()
        elif current is not None:
            if not evidence.get("steward") and not evidence.get("undo"):
                # Repeated capture corroboration must not erase an explicit review or
                # the reversible Apply evidence for the same destination.
                return current
            current.evidence = evidence
            current.decided_by = actor
            session.add(current)
            session.flush()
            return current
    row = session.scalars(
        select(ListingLink).where(
            ListingLink.site_id == int(site.id),
            ListingLink.product_id == int(product_id),
            ListingLink.url == url,
        )
    ).first()
    if isinstance(row, ListingLink):
        row.status = status
        row.evidence = evidence
        row.decided_by = actor
    else:
        row = ListingLink(
            tenant_id=site.tenant_id,
            site_id=int(site.id),
            product_id=int(product_id),
            url=url,
            status=status,
            evidence=evidence,
            decided_by=actor,
        )
        session.add(row)
    session.flush()
    return row


def apply_url_to_listing(session: Session, listing: CustomerListing, url: str) -> str | None:
    """Point the listing at a confirmed product page. A URL another listing already holds is left."""
    new_url = url.strip()
    if not new_url or len(new_url) > 1024:
        return "url_invalid"
    if new_url == listing.url:
        return None
    other = session.scalar(
        select(CustomerListing.id).where(
            CustomerListing.customer_id == listing.customer_id,
            CustomerListing.url == new_url,
            CustomerListing.id != listing.id,
        )
    )
    if other is not None:
        return "url_conflict"
    meta = dict(listing.meta_json or {})
    meta.setdefault("original_url", listing.url)
    listing.url = new_url
    listing.meta_json = meta
    clear_destination_resolution(listing)
    session.add(listing)
    return None


def learn_link(
    session: Session,
    listing: CustomerListing,
    site: SiteConfig,
    *,
    http_get,
    actor: str | None = None,
) -> dict[str, Any]:
    """Find or reuse the product page. Does not build a URL from the report stock code."""
    product_id = getattr(listing, "product_id", None)
    if product_id is None or site.id is None:
        return {"status": "skipped", "reason": "no_product" if product_id is None else "site_not_stored"}
    product = session.get(DimProduct, int(product_id))
    if not isinstance(product, DimProduct):
        return {"status": "skipped", "reason": "no_product"}
    if str(product.tenant_id) != site.tenant_id:
        raise ValueError("product not available in this scope")
    require_product(session, site.tenant_id, int(product_id))
    original = listing_link_state(listing)

    def lock_target() -> bool:
        current_listing = require_listing(session, site.tenant_id, int(listing.id))
        if listing_link_state(current_listing) != original:
            return False
        lock_product_decision(session, int(site.id), int(product_id))
        return True

    if _not_on_site(session, site.id, product.id):
        return {"status": "not_on_site"}
    current = confirmed_link(session, site.id, product.id)
    if current is not None:
        if not lock_target():
            return {"status": "pending", "reason": "listing_changed_during_learning"}
        current = confirmed_link(session, site.id, product.id)
        if current is None or _not_on_site(session, site.id, product.id):
            return {"status": "pending", "reason": "link_changed_during_learning"}
        validate_listing_url(session, site, listing.customer_id, current.url)
        changed = listing.url != current.url
        conflict = apply_url_to_listing(session, listing, current.url)
        if conflict:
            return {"status": "pending", "reason": conflict}
        return {"status": "confirmed", "url": current.url, "source": "remembered", "activation_changed": changed}

    rejected = _rejected_urls(session, site.id, product.id)
    module = adapter_module(site.adapter_key)

    def _refusal(status: int, flags: dict[str, Any] | None = None) -> dict[str, Any] | None:
        refused = getattr(http_get, "last_refused", None)
        if not refused and int(status or 0) in (403, 429):
            refused = "site_paused"
        if not refused and isinstance(flags, dict) and flags.get("reason") in {
            "site_paused",
            "robots",
            "robots_after_redirect",
            "host_not_allowed",
            "private_address",
            "bad_url",
            "read_failed",
        }:
            refused = str(flags.get("reason"))
        code = int(status or 0)
        if not refused and (code == 0 or 500 <= code <= 599):
            return {"status": "read_failed", "reason": "read_failed", "http_status": code}
        if not refused:
            return None
        if refused == "read_failed":
            return {"status": "read_failed", "reason": "read_failed", "http_status": code}
        return {"status": "refused", "reason": str(refused), "http_status": code}

    if module is not None and module.READS_STORED_URL:
        status, body = http_get(listing.url)
        refused = _refusal(status)
        if refused is not None:
            return refused
        if not lock_target() or confirmed_link(session, site.id, product.id) is not None or _not_on_site(session, site.id, product.id):
            return {"status": "pending", "reason": "listing_or_link_changed_during_learning"}
        rejected = _rejected_urls(session, site.id, product.id)
        facts = page_facts_from_html(body)
        how = page_identity(session, tenant_id=site.tenant_id, customer_id=listing.customer_id,
                            product=product, facts=facts)
        if status == 200 and how and listing.url not in rejected:
            validate_listing_url(session, site, listing.customer_id, listing.url)
            remember_link(
                session,
                site=site,
                product_id=int(product.id),
                url=listing.url,
                status=LINK_CONFIRMED,
                evidence={"corroboration": how, "stock_code": listing.external_id},
                actor=actor or "learned",
            )
            _close_open(session, site.id, product.id, QUEUE_CONFIRMED, actor, listing=listing)
            return {"status": "confirmed", "url": listing.url, "corroboration": how, "activation_changed": True}
        queued = queue_case(
            session,
            site=site,
            product_id=int(product.id),
            customer_id=listing.customer_id,
            listing_id=listing.id,
            reason="not_corroborated" if (facts["barcodes"] or facts["models"]) else "no_match",
            candidates=[],
            evidence={"http_status": status, "stock_code": listing.external_id},
        )
        return {"status": "queued" if queued == "saved" else "pending", "reason": ("not_corroborated" if facts["barcodes"] or facts["models"] else "no_match") if queued == "saved" else queued}

    status, body, flags = rest_fetch(
        site,
        url=listing.url,
        http_get=http_get,
        external_id=None,
        ean=product.ean or product.upc,
        known_page_id=None,
        models=product_models(product),
    )
    refused = _refusal(status, flags)
    if refused is not None:
        return refused
    if not lock_target() or confirmed_link(session, site.id, product.id) is not None or _not_on_site(session, site.id, product.id):
        return {"status": "pending", "reason": "listing_or_link_changed_during_learning"}
    rejected = _rejected_urls(session, site.id, product.id)
    data = parse_body(body)
    page_url = None
    if flags.get("resolved_page_id"):
        canon = (data or {}).get("desktop_href") if isinstance(data, dict) else None
        page_url = product_url(site, str(flags["resolved_page_id"]), canonical_url=str(canon) if canon else None)
    how = flags.get("corroboration")
    if status == 200 and how and page_url and page_url not in rejected and isinstance(data, dict):
        facts = page_facts_from_json(data)
        if corroboration(facts, product) == how:
            validate_listing_url(session, site, listing.customer_id, page_url)
            conflict = apply_url_to_listing(session, listing, page_url)
            if conflict:
                return {"status": "pending", "reason": conflict}
            remember_link(
                session,
                site=site,
                product_id=int(product.id),
                url=page_url,
                status=LINK_CONFIRMED,
                evidence={"corroboration": how, "stock_code": listing.external_id, "page_facts": facts},
                actor=actor or "learned",
            )
            _close_open(session, site.id, product.id, QUEUE_CONFIRMED, actor, listing=listing)
            return {"status": "confirmed", "url": page_url, "corroboration": how, "conflict": None, "activation_changed": True}

    reason = "not_corroborated" if flags.get("reason") == "barcode_hit_not_corroborated" else (
        "ambiguous" if int(flags.get("barcode_result_count") or 0) > 1 else "no_match"
    )
    candidates = []
    for hit in flags.get("candidates") or []:
        if isinstance(hit, dict) and hit.get("page_id"):
            built = product_url(site, str(hit["page_id"]), slug=hit.get("slug"))
            if built and built not in rejected:
                candidates.append({"url": built, "title": hit.get("title"), "page_id": hit["page_id"]})
    queued = queue_case(
        session,
        site=site,
        product_id=int(product.id),
        customer_id=listing.customer_id,
        listing_id=listing.id,
        reason=reason,
        candidates=candidates,
        evidence={"fetch_reason": flags.get("reason"), "http_status": status, "stock_code": listing.external_id},
    )
    return {"status": "queued" if queued == "saved" else "pending", "reason": reason if queued == "saved" else queued, "candidates": candidates if queued == "saved" else []}


def note_fetch(
    session: Session,
    listing: Any,
    site: SiteConfig | None,
    *,
    fetch_flags: dict[str, Any],
    body: str,
) -> None:
    """Remember a corroborated page from a fetch that already happened, or queue the miss.

    No extra request. A report stock code is stored on the evidence and is not the link.
    """
    if not isinstance(listing, CustomerListing) or site is None or site.id is None or not listing.product_id:
        return
    product = session.get(DimProduct, int(listing.product_id))
    if not isinstance(product, DimProduct):
        return
    if fetch_flags.get("destination_changed") or fetch_flags.get("reason") in {
        "details_page_id_mismatch",
        "url_outside_site",
        "url_conflict",
        "conflicting_confirmed_page",
        "changed_destination",
        "identity_mismatch",
        "temporary_redirect",
        "destination_changed",
        "previously_rejected",
    }:
        pass
    else:
        mark_stale_if_page_disagrees(session, listing, site, body)
    how = fetch_flags.get("corroboration")
    page_id = fetch_flags.get("resolved_page_id")
    if how in {"barcode", "model"} and page_id:
        data = parse_body(body) or {}
        canon = data.get("desktop_href") if isinstance(data, dict) else None
        url = product_url(site, str(page_id), canonical_url=str(canon) if canon else None)
        if url and url not in _rejected_urls(session, site.id, product.id):
            try:
                url = validate_listing_url(session, site, listing.customer_id, url)
            except ValueError:
                return
            lock_product_decision(session, site.id, product.id)
            current = confirmed_link(session, site.id, product.id)
            if current is not None and current.url != url:
                queue_case(session, site=site, product_id=int(product.id), customer_id=listing.customer_id,
                           listing_id=listing.id, reason="conflicting_confirmed_page", candidates=[{"url": url}],
                           evidence={"corroboration": how})
                return
            if url in _rejected_urls(session, site.id, product.id) or _not_on_site(session, site.id, product.id):
                return
            if apply_url_to_listing(session, listing, url):
                return
            remembered = remember_link(
                session,
                site=site,
                product_id=int(product.id),
                url=url,
                status=LINK_CONFIRMED,
                evidence={"corroboration": how, "stock_code": listing.external_id},
                actor="learned",
            )
            if remembered is not None:
                _close_open(session, site.id, product.id, QUEUE_CONFIRMED, "learned", listing=listing)
        return
    reason_flag = fetch_flags.get("reason")
    if reason_flag == "barcode_hit_not_corroborated":
        reason = "not_corroborated"
    elif reason_flag == "barcode_not_unique_or_missing" and int(fetch_flags.get("barcode_result_count") or 0) > 1:
        reason = "ambiguous"
    elif reason_flag == "barcode_not_unique_or_missing":
        reason = "no_match"
    else:
        return
    candidates = []
    for hit in fetch_flags.get("candidates") or []:
        if isinstance(hit, dict) and hit.get("page_id"):
            built = product_url(site, str(hit["page_id"]), slug=hit.get("slug"))
            if built:
                candidates.append({"url": built, "title": hit.get("title"), "page_id": hit["page_id"]})
    queue_case(
        session,
        site=site,
        product_id=int(product.id),
        customer_id=listing.customer_id,
        listing_id=listing.id,
        reason=reason,
        candidates=candidates,
        evidence={"fetch_reason": reason_flag, "stock_code": listing.external_id},
    )


def mark_stale_if_page_disagrees(
    session: Session,
    listing: CustomerListing,
    site: SiteConfig | None,
    body: str,
) -> None:
    """A confirmed link whose page is a different product is stale, and goes back to the queue."""
    if site is None or site.id is None or not getattr(listing, "product_id", None):
        return
    if not isinstance(listing, CustomerListing):
        return
    product = session.get(DimProduct, int(listing.product_id))
    if not isinstance(product, DimProduct):
        return
    lock_product_decision(session, site.id, product.id)
    current = confirmed_link(session, site.id, product.id)
    if current is None or current.url != listing.url:
        return
    data = parse_body(body)
    facts = page_facts_from_json(data) if isinstance(data, dict) else page_facts_from_html(body)
    if not facts["barcodes"] and not facts["models"]:
        return
    if page_identity(session, tenant_id=site.tenant_id, customer_id=listing.customer_id,
                     product=product, facts=facts, url=listing.url):
        return
    current.status = LINK_STALE
    session.add(current)
    queue_case(
        session,
        site=site,
        product_id=int(product.id),
        customer_id=listing.customer_id,
        listing_id=listing.id,
        reason="stale",
        candidates=[{"url": current.url}],
        evidence={"page_facts": facts},
    )


def _close_open(session: Session, site_id: int, product_id: int, status: str, actor: str | None, *, listing: CustomerListing) -> None:
    row = _open_queue(session, site_id, product_id)
    if row is None or row.customer_id != listing.customer_id or row.listing_id != listing.id:
        return
    row.status = status
    row.updated_by = actor
    session.add(row)


def link_product(
    session: Session,
    row: ListingLinkQueue,
    *,
    product_id: int,
    actor: str | None,
) -> ListingLinkQueue:
    """Resolve a NULL-product queue item using an explicit steward choice."""
    if row.status != QUEUE_OPEN or row.product_id is not None or row.listing_id is None:
        raise ValueError("link_product requires an open listing with no product")
    from app.services.listing_capture.sites import get_site, site_config_from_row

    site_row = get_site(session, int(row.site_id))
    product = require_product(session, str(row.tenant_id), int(product_id))
    listing = session.scalar(
        select(CustomerListing)
        .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
        .where(
            CustomerListing.id == int(row.listing_id),
            DimCustomer.tenant_id == row.tenant_id,
            DimCustomer.merged_into_customer_id.is_(None),
        )
        .with_for_update(of=CustomerListing)
        .execution_options(populate_existing=True)
    )
    if (
        site_row is None
        or str(site_row.tenant_id) != str(row.tenant_id)
        or listing is None
    ):
        raise ValueError("listing, site and product must belong to this tenant")
    if (
        listing.product_id is not None
        or listing.customer_id != row.customer_id
        or str(listing.marketplace).strip().lower() != site_row.site_key
    ):
        raise ValueError("listing changed since it was queued")
    evidence = dict(row.evidence or {})
    queued_url = evidence.get("listing_url")
    if queued_url is not None and queued_url != listing.url:
        raise ValueError("listing changed since it was queued")
    site = site_config_from_row(site_row)
    if not site.is_active:
        raise ValueError("site is inactive")
    validate_listing_url(session, site, listing.customer_id, listing.url)
    lock_product_decision(session, int(site.id), int(product.id))
    current = confirmed_link(session, int(site.id), int(product.id))
    if current is not None and current.url != listing.url:
        raise ValueError("product already has a different confirmed page")
    if listing.url in _rejected_urls(session, int(site.id), int(product.id)) or _not_on_site(session, int(site.id), int(product.id)):
        raise ValueError("product page was previously rejected")
    listing.product_id = int(product.id)
    meta = dict(listing.meta_json or {})
    meta.pop("discovery_link_undo", None)
    listing.meta_json = meta
    session.add(listing)
    remember_link(
        session,
        site=site,
        product_id=int(product.id),
        url=listing.url,
        status=LINK_CONFIRMED,
        evidence={
            **evidence,
            "queue_id": int(row.id),
            "steward": True,
            "selected_product_id": int(product.id),
        },
        actor=actor,
    )
    # Keep the queue's original NULL target: it records a listing-level decision.
    row.status = QUEUE_CONFIRMED
    row.updated_by = actor
    row.evidence = {
        **evidence,
        "selected_product_id": int(product.id),
        "listing_url": listing.url,
    }
    session.add(row)
    session.flush()
    return row


def decide_queue(
    session: Session,
    row: ListingLinkQueue,
    *,
    action: str,
    url: str | None,
    actor: str | None,
    product_id: int | None = None,
) -> ListingLinkQueue:
    target = (row.tenant_id, row.site_id, row.customer_id, row.product_id, row.listing_id)
    listing = require_listing(session, str(row.tenant_id), int(row.listing_id)) if row.listing_id is not None else None
    if row.product_id is not None:
        lock_product_decision(session, int(row.site_id), int(row.product_id))
    row = session.get(ListingLinkQueue, int(row.id), with_for_update=True, populate_existing=True)
    if row is None:
        raise ValueError("queue item not found")
    if (row.tenant_id, row.site_id, row.customer_id, row.product_id, row.listing_id) != target:
        raise ValueError("queue item changed since review")
    if row.status != QUEUE_OPEN:
        raise ValueError(f"queue item is {row.status}")
    if action == "link_product":
        if product_id is None:
            raise ValueError("product_id required")
        return link_product(session, row, product_id=product_id, actor=actor)
    site_row_id = int(row.site_id)
    from app.services.listing_capture.sites import get_site, site_config_from_row

    site_row = get_site(session, site_row_id)
    if site_row is None or str(site_row.tenant_id) != str(row.tenant_id):
        raise ValueError("site not found")
    site = site_config_from_row(site_row)
    if row.customer_id is not None:
        require_customer(session, str(row.tenant_id), row.customer_id)
    if row.product_id is not None:
        require_product(session, str(row.tenant_id), row.product_id)
    if listing is not None:
        if (listing.customer_id != row.customer_id or listing.marketplace != site.site_key
            or listing.product_id != row.product_id
            or (row.evidence or {}).get("listing_url") != listing.url):
            raise ValueError("listing changed since it was queued")
    if action == "not_on_site":
        row.status = QUEUE_NOT_ON_SITE
        row.updated_by = actor
        session.add(row)
        session.flush()
        return row
    if row.product_id is None:
        raise ValueError("choose link_product or not_on_site for a listing with no product")
    chosen = (url or "").strip()
    if not chosen:
        raise ValueError("url required")
    chosen = validate_listing_url(session, site, row.customer_id, chosen)
    if action == "confirm" and row.reason == "changed_destination":
        reviewed = _candidate_urls(row.candidates)
        if chosen not in reviewed:
            raise ValueError("reviewed destination changed")
        evidence = row.evidence or {}
        current = confirmed_link(session, site.id, int(row.product_id))
        listing_url = listing.url if listing is not None else None
        if "confirmed_url" not in evidence:
            allowed = {chosen}
            if listing_url:
                allowed.add(listing_url)
            if current is not None and current.url not in allowed:
                raise ValueError("confirmed decision changed since review")
        else:
            prior = evidence.get("confirmed_url")
            if prior is None:
                if current is not None and current.url != chosen:
                    raise ValueError("confirmed decision changed since review")
            elif current is None or (current.url != prior and current.url != chosen):
                raise ValueError("confirmed decision changed since review")
    if action == "reject":
        remember_link(
            session,
            site=site,
            product_id=int(row.product_id),
            url=chosen,
            status=LINK_REJECTED,
            evidence={"queue_id": row.id},
            actor=actor,
        )
        row.status = QUEUE_REJECTED
    elif action == "confirm":
        if not site.is_active:
            raise ValueError("site is inactive")
        target_id = int(row.product_id)
        if product_id is not None and int(product_id) != target_id:
            # One page with several likely products: the steward picks one of those listed.
            offered = {
                candidate.get("product_id")
                for candidate in row.candidates or []
                if isinstance(candidate, dict) and candidate.get("url") == chosen
            }
            if listing is not None or int(product_id) not in offered:
                raise ValueError("choose one of the likely products for this page")
            target_id = int(product_id)
            require_product(session, str(row.tenant_id), target_id)
            lock_product_decision(session, int(site.id), target_id)
            row.evidence = {**(row.evidence or {}), "selected_product_id": target_id}
        if chosen in _rejected_urls(session, site.id, target_id) or _not_on_site(session, site.id, target_id):
            raise ValueError("product page was previously rejected")
        if listing is not None and apply_url_to_listing(session, listing, chosen):
            raise ValueError("listing URL already registered for this customer")
        link = remember_link(
            session,
            site=site,
            product_id=target_id,
            url=chosen,
            status=LINK_CONFIRMED,
            evidence={"queue_id": row.id, "steward": True},
            actor=actor,
        )
        if link is None:
            raise ValueError("confirmed page changed since review")
        row.status = QUEUE_CONFIRMED
    else:
        raise ValueError(f"unknown action: {action}")
    row.updated_by = actor
    session.add(row)
    session.flush()
    return row


def list_open_queue(
    session: Session, tenant_id: str | None = None
) -> list[ListingLinkQueue]:
    statement = select(ListingLinkQueue).where(ListingLinkQueue.status == QUEUE_OPEN)
    if tenant_id is not None:
        statement = statement.where(ListingLinkQueue.tenant_id == tenant_id)
    rows = list(session.scalars(statement.order_by(ListingLinkQueue.id)).all())
    return [r for r in rows if isinstance(r, ListingLinkQueue)]


def listing_link_state(listing: CustomerListing) -> dict[str, Any]:
    """Fields needed to detect edits between Preview, Apply and Undo."""
    return {
        "id": int(listing.id),
        "customer_id": int(listing.customer_id),
        "product_id": listing.product_id,
        "url": listing.url,
        "marketplace": listing.marketplace,
        "external_id": listing.external_id,
        "status": listing.status,
        "notes": listing.notes,
        "meta_json": deepcopy(listing.meta_json),
        "updated_at": listing.updated_at.isoformat() if listing.updated_at else None,
    }


def _undo_listing_matches(listing: CustomerListing, after: dict[str, Any]) -> bool:
    # Older receipts did not distinguish the activation generation from general
    # row updates. Keep their original strict comparison when no marker exists.
    expected_meta = after.get("meta_json") or {}
    marker = (expected_meta.get("activation") or {}).get("marker")
    current = listing_link_state(listing)
    if marker is None:
        return all(current.get(key) == value for key, value in after.items())
    return (
        all(current.get(key) == after.get(key) for key in
            ("id", "customer_id", "product_id", "url", "marketplace", "external_id", "notes") if key in after)
        and activation_marker(listing) == marker
        and (listing.meta_json or {}).get("steward_status_revision") == expected_meta.get("steward_status_revision")
        and listing.status != "delisted"
    )


def proposal_link_state(seed: CstListingSeed) -> dict[str, Any]:
    return {
        "id": int(seed.id),
        "customer_id": int(seed.customer_id),
        "product_id": seed.product_id,
        "marketplace": seed.marketplace,
        "external_id": seed.external_id,
        "status": seed.status,
        "raw_json": deepcopy(seed.raw_json),
        "updated_at": seed.updated_at.isoformat() if seed.updated_at else None,
    }


def undo_auto_link(
    session: Session,
    *,
    tenant_id: str,
    link_id: int,
    user: dict,
) -> dict[str, Any]:
    """Reverse an S4 automatic link without overwriting subsequent steward work.

    The caller commits. All guards run before any reversal is written. Evidence
    remains on the link and is also recorded in the steward audit.
    """
    link = session.scalar(
        select(ListingLink)
        .where(ListingLink.id == link_id, ListingLink.tenant_id == tenant_id)
        .execution_options(populate_existing=True)
    )
    if link is None:
        raise LookupError("link not found")
    require_product(session, tenant_id, link.product_id)
    site = session.get(ListingSite, int(link.site_id))
    if site is None or str(site.tenant_id) != str(tenant_id):
        raise ValueError("site not available in this scope")
    evidence = deepcopy(link.evidence or {})
    undo = evidence.get("undo")
    if evidence.get("source") != "discovery_v2" or not isinstance(undo, dict):
        raise ValueError("this link has no automatic discovery action to undo")
    result = {
        "id": int(link.id),
        "status": link.status,
        "undone": True,
        "listing_ids": [int(item["after"]["id"]) for item in undo.get("listings", [])],
    }
    if undo.get("undone_at"):
        lock_product_decision(session, int(link.site_id), int(link.product_id))
        return result
    if link.status != LINK_CONFIRMED:
        raise ValueError("link changed since apply")

    listings = []
    for item in sorted(undo.get("listings", []), key=lambda value: value["after"]["id"]):
        after = item["after"]
        listing = session.scalar(
            select(CustomerListing)
            .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
            .where(
                CustomerListing.id == int(after["id"]),
                DimCustomer.tenant_id == tenant_id,
                DimCustomer.merged_into_customer_id.is_(None),
            )
            .with_for_update(of=CustomerListing)
            .execution_options(populate_existing=True)
        )
        if listing is None or not _undo_listing_matches(listing, after):
            raise ValueError("listing changed since apply")
        if item["before"].get("product_id") is not None:
            require_product(session, tenant_id, int(item["before"]["product_id"]))
        if listing.marketplace != site.site_key or listing.product_id != link.product_id:
            raise ValueError("listing changed since apply")
        listings.append((listing, item["before"], bool(item.get("created"))))

    lock_product_decision(session, int(link.site_id), int(link.product_id))
    link = session.scalar(select(ListingLink).where(ListingLink.id == link_id, ListingLink.tenant_id == tenant_id)
                          .with_for_update().execution_options(populate_existing=True))
    if link is None or link.status != LINK_CONFIRMED or (link.evidence or {}) != evidence:
        raise ValueError("link changed since apply")
    proposals = []
    for item in sorted(undo.get("proposals", []), key=lambda value: value["after"]["id"]):
        after = item["after"]
        seed = session.scalar(
            select(CstListingSeed)
            .join(DimCustomer, DimCustomer.id == CstListingSeed.customer_id)
            .where(
                CstListingSeed.id == int(after["id"]),
                DimCustomer.tenant_id == tenant_id,
                DimCustomer.merged_into_customer_id.is_(None),
            )
            .with_for_update(of=CstListingSeed)
            .execution_options(populate_existing=True)
        )
        if (
            seed is None
            or seed.status != ("confirmed" if item.get("confirmed") else "proposed")
            or proposal_link_state(seed) != after
            or seed.product_id != link.product_id
            or seed.marketplace != site.site_key
        ):
            raise ValueError("proposal changed or was registered since apply")
        proposals.append((seed, item.get("before")))

    actor = str(user.get("email") or user.get("id") or "unknown")[:256]
    for listing, before, created in listings:
        listing.product_id = before["product_id"]
        if created:
            # The automatic link registered this listing. Its price history stays; reading stops.
            listing.status = "delisted"
        meta = deepcopy(listing.meta_json or {})
        meta.pop("activation", None)
        # These fields describe the identity just undone. Observation rows and
        # unrelated current metadata remain intact for audit and later review.
        for key in ("page_id", "page_id_destination", "url_verified_at", "url_conflict_listing_id", "url_resolution_refused"):
            meta.pop(key, None)
        meta["discovery_link_undo"] = {
            "link_id": int(link.id),
            "url": listing.url,
            "product_id": int(link.product_id),
        }
        listing.meta_json = meta
        session.add(listing)
    for seed, before in proposals:
        if before is None:
            session.delete(seed)
        else:
            seed.raw_json = deepcopy(before["raw_json"])
            seed.status = before.get("status") or seed.status
            session.add(seed)

    previous = undo.get("previous_link")
    link.status = previous["status"] if previous is not None else LINK_REJECTED
    link.decided_by = actor
    undo["undone_at"] = datetime.now(UTC).isoformat()
    undo["undone_by"] = actor
    evidence["undo"] = undo
    link.evidence = evidence
    session.add(link)
    session.flush()
    record_steward_audit_sync(
        {**user, "tenant_id": tenant_id},
        action="discovery_auto_link_undo",
        importer="listing_discovery",
        target_dim="listing_link",
        target_id=int(link.id),
        payload={"link_id": int(link.id), "evidence": evidence},
        db=session,
    )
    return {**result, "status": link.status}
