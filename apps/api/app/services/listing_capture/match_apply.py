"""What the automatic matching run writes: a link, or a case in the existing review queue.

One link is one savepoint. It stores the evidence it was made from and everything Undo needs
(``links.undo_auto_link``). A person's earlier decision always wins: a rejected page, a product
marked "not on this site", a delisted listing and an undone link are left as they are.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer
from app.models.listing_capture import CustomerListing
from app.models.listing_link import LINK_CONFIRMED, QUEUE_CONFIRMED, QUEUE_OPEN, ListingLinkQueue
from app.models.listing_site import ListingSite
from app.services.listing_capture.access import require_product, validate_listing_url
from app.services.listing_capture.activation import stamp_activation
from app.services.listing_capture.links import (
    _open_queue,
    confirmed_link,
    listing_link_state,
    lock_product_decision,
    proposal_link_state,
    queue_case,
    queue_listing_case,
    remember_link,
)
from app.services.listing_capture.registry import create_listing
from app.services.listing_capture.sites import site_config_from_row
from app.services.listing_capture.web_discovery.linking import (
    LinkDecision,
    _previously_decided,
    previously_rejected,
)

ACTOR = "listing-matching"
LISTING_SOURCE = "discovery"
# ``undo_auto_link`` and the review screen already know this source.
EVIDENCE_SOURCE = "discovery_v2"

LINKED = "linked"
REVIEW = "review"
ALREADY = "already_linked"
OTHER_PAGE = "other_page"
REJECTED = "rejected_before"
IN_REVIEW = "in_review"
LISTING_EXISTS = "listing_exists"
OUTSIDE_SITE = "url_outside_site"
CONFLICT = "changed_meanwhile"


@dataclass
class Written:
    outcome: str
    link_id: int | None = None
    activations: list[dict[str, Any]] = field(default_factory=list)


class _Stop(Exception):
    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def live_listing(
    session: Session, customer_id: int, site_key: str, product_id: int
) -> CustomerListing | None:
    return session.scalars(
        select(CustomerListing)
        .where(
            CustomerListing.customer_id == int(customer_id),
            CustomerListing.product_id == int(product_id),
            func.lower(func.trim(CustomerListing.marketplace)) == site_key,
        )
        .order_by(CustomerListing.id)
        .limit(1)
    ).first()


def link_blocker(
    session: Session,
    *,
    site: ListingSite,
    customer_id: int,
    product_id: int,
    url: str,
    listing: CustomerListing | None = None,
) -> str | None:
    """Why this exact match may not be linked, or None. Reads only; the dry run uses it too."""
    if previously_rejected(
        session,
        tenant_id=str(site.tenant_id),
        site_id=int(site.id),
        site_key=str(site.site_key),
        customer_id=int(customer_id),
        product_id=int(product_id),
        url=url,
        external_id=listing.external_id if listing is not None else None,
    ):
        return REJECTED
    if listing is not None and _previously_decided(session, listing, int(site.id)):
        return REJECTED
    current = confirmed_link(session, int(site.id), int(product_id))
    if current is not None and current.url != url:
        return OTHER_PAGE
    if listing is None:
        existing = session.scalars(
            select(CustomerListing).where(
                CustomerListing.customer_id == int(customer_id), CustomerListing.url == url
            )
        ).first()
        if existing is not None:
            return ALREADY if existing.product_id == int(product_id) else LISTING_EXISTS
        if live_listing(session, customer_id, str(site.site_key), product_id) is not None:
            return OTHER_PAGE
    row = _open_queue(session, int(site.id), int(product_id))
    if row is not None and not _own_case(row, customer_id):
        return IN_REVIEW
    return None


def _own_case(row: ListingLinkQueue, customer_id: int) -> bool:
    """A case the matching run opened itself may be closed by a later exact match."""
    return bool((row.evidence or {}).get("matching")) and row.customer_id == int(customer_id)


def _seed_for(
    session: Session, *, customer_id: int, site_key: str, product_id: int, listing: Any
) -> CstListingSeed | None:
    query = select(CstListingSeed).where(
        CstListingSeed.customer_id == int(customer_id),
        CstListingSeed.marketplace == site_key,
        CstListingSeed.product_id == int(product_id),
        CstListingSeed.status == "proposed",
    )
    if listing is not None:
        if not listing.external_id:
            return None
        query = query.where(CstListingSeed.external_id == listing.external_id)
    return session.scalars(query.order_by(CstListingSeed.id).limit(1).with_for_update()).first()


def link_match(
    session: Session,
    *,
    site: ListingSite,
    customer: DimCustomer,
    url: str,
    decision: LinkDecision,
    run_id: str,
    listing: CustomerListing | None = None,
) -> Written:
    """Link one exact match and, when it has no listing yet, register it so its price is read."""
    try:
        with session.begin_nested():
            return _link(
                session,
                site=site,
                customer=customer,
                url=url,
                decision=decision,
                run_id=run_id,
                listing=listing,
            )
    except _Stop as stop:
        return Written(stop.outcome)
    except (ValueError, IntegrityError):
        return Written(CONFLICT)


def _link(
    session: Session,
    *,
    site: ListingSite,
    customer: DimCustomer,
    url: str,
    decision: LinkDecision,
    run_id: str,
    listing: CustomerListing | None,
) -> Written:
    tenant_id = str(site.tenant_id)
    product_id = int(decision.product_id or 0)
    require_product(session, tenant_id, product_id)
    config = site_config_from_row(site)
    try:
        url = validate_listing_url(session, config, int(customer.id), url)
    except ValueError as exc:
        raise _Stop(OUTSIDE_SITE) from exc
    if listing is not None:
        listing = session.get(
            CustomerListing, int(listing.id), with_for_update=True, populate_existing=True
        )
        if listing is None or listing.product_id is not None or listing.url != url:
            raise _Stop(CONFLICT)
    lock_product_decision(session, int(site.id), product_id)
    blocked = link_blocker(
        session,
        site=site,
        customer_id=int(customer.id),
        product_id=product_id,
        url=url,
        listing=listing,
    )
    if blocked is not None:
        raise _Stop(blocked)

    current = confirmed_link(session, int(site.id), product_id)
    old_evidence = deepcopy(current.evidence or {}) if current is not None else {}
    undo: dict[str, Any] = {
        "preview_id": run_id,
        "previous_link": None
        if current is None
        else {
            "status": current.status,
            "evidence": old_evidence,
            "decided_by": current.decided_by,
        },
        "listings": [],
        "proposals": [],
        "items": [
            {"item_id": run_id, "how": decision.how, "evidence": deepcopy(decision.evidence)}
        ],
    }
    seed = _seed_for(
        session,
        customer_id=int(customer.id),
        site_key=str(site.site_key),
        product_id=product_id,
        listing=listing,
    )
    if listing is None:
        listing = create_listing(
            session,
            customer_id=int(customer.id),
            url=url,
            marketplace=str(site.site_key),
            product_id=product_id,
            source=LISTING_SOURCE,
            registered_by=ACTOR,
            external_id=str(seed.external_id) if seed is not None else None,
            tenant_id=tenant_id,
        )
        before = {**listing_link_state(listing), "product_id": None}
        created = True
    else:
        before = listing_link_state(listing)
        listing.product_id = product_id
        session.add(listing)
        created = False
    activations = stamp_activation(listing, operation=f"match:{run_id}")
    session.flush()
    session.refresh(listing)
    undo["listings"].append(
        {"before": before, "after": listing_link_state(listing), "created": created}
    )
    if seed is not None:
        seed_before = proposal_link_state(seed)
        seed.status = "confirmed"
        session.flush()
        session.refresh(seed)
        undo["proposals"].append(
            {"before": seed_before, "after": proposal_link_state(seed), "confirmed": True}
        )
    for row in session.scalars(
        select(ListingLinkQueue).where(
            ListingLinkQueue.site_id == int(site.id),
            ListingLinkQueue.status == QUEUE_OPEN,
            (ListingLinkQueue.product_id == product_id)
            | (
                ListingLinkQueue.product_id.is_(None)
                & (ListingLinkQueue.listing_id == int(listing.id))
            ),
        )
    ).all():
        row.status = QUEUE_CONFIRMED
        row.updated_by = ACTOR
        row.evidence = {**(row.evidence or {}), "selected_product_id": product_id}
    link = remember_link(
        session,
        site=config,
        product_id=product_id,
        url=url,
        status=LINK_CONFIRMED,
        evidence={
            **old_evidence,
            "source": EVIDENCE_SOURCE,
            "matching": True,
            "how": decision.how,
            "facts": deepcopy(decision.evidence.get("facts") or {}),
            "evidence": deepcopy(decision.evidence),
            "undo": undo,
        },
        actor=(current.decided_by if current is not None else None) or ACTOR,
    )
    if link is None:
        raise _Stop(CONFLICT)
    return Written(LINKED, link_id=int(link.id), activations=activations)


def register_confirmed_page(
    session: Session, row: ListingLinkQueue, *, actor: str | None
) -> list[dict[str, Any]]:
    """A person confirmed a page the matching run found: register it so its price is read too."""
    evidence = row.evidence or {}
    if not evidence.get("matching") or row.customer_id is None or row.listing_id is not None:
        return []
    product_id = int(evidence.get("selected_product_id") or row.product_id or 0)
    site = session.get(ListingSite, int(row.site_id))
    link = confirmed_link(session, int(row.site_id), product_id)
    if site is None or link is None:
        return []
    listing = session.scalars(
        select(CustomerListing).where(
            CustomerListing.customer_id == int(row.customer_id), CustomerListing.url == link.url
        )
    ).first()
    if listing is None:
        listing = create_listing(
            session,
            customer_id=int(row.customer_id),
            url=str(link.url),
            marketplace=str(site.site_key),
            product_id=product_id,
            source=LISTING_SOURCE,
            registered_by=actor,
            tenant_id=str(site.tenant_id),
        )
    elif listing.product_id is None:
        listing.product_id = product_id
        session.add(listing)
    elif listing.product_id != product_id:
        raise ValueError("this page is already registered for another product")
    return stamp_activation(listing, operation=f"queue:{row.id}")


def review_listing(
    session: Session,
    *,
    site: ListingSite,
    listing: CustomerListing,
    decision: LinkDecision,
    candidates: list[dict[str, Any]],
) -> str:
    """Put an unlinked listing in the review queue, or refresh the case the run opened before."""
    if _previously_decided(session, listing, int(site.id)):
        return REJECTED
    row = _open_queue(session, int(site.id), None, listing_id=int(listing.id))
    if row is not None and not _own_case(row, int(listing.customer_id)):
        return IN_REVIEW
    try:
        with session.begin_nested():
            queue_listing_case(
                session,
                site=site_config_from_row(site),
                listing=listing,
                reason=str(decision.reason),
                candidates=candidates,
                evidence={
                    **decision.evidence,
                    "source": EVIDENCE_SOURCE,
                    "matching": True,
                    "listing_url": listing.url,
                },
            )
    except (ValueError, IntegrityError):
        return CONFLICT
    return REVIEW


def review_page(
    session: Session,
    *,
    site: ListingSite,
    customer: DimCustomer,
    url: str,
    product_id: int,
    decision: LinkDecision,
    candidates: list[dict[str, Any]],
) -> str:
    """Put a found page in the review queue under its first likely product."""
    try:
        with session.begin_nested():
            validate_listing_url(session, site_config_from_row(site), int(customer.id), url)
            saved = queue_case(
                session,
                site=site_config_from_row(site),
                product_id=int(product_id),
                customer_id=int(customer.id),
                listing_id=None,
                reason=str(decision.reason),
                candidates=[{"url": url, **candidate} for candidate in candidates]
                or [{"url": url}],
                evidence={**decision.evidence, "source": EVIDENCE_SOURCE, "matching": True},
            )
    except (ValueError, IntegrityError):
        return CONFLICT
    if saved == "saved":
        return REVIEW
    return REJECTED if saved == "previously_decided" else IN_REVIEW
