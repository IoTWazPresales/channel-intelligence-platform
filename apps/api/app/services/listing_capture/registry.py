"""Listing registry CRUD, CSV import, proposal confirm, scheduler gate (LC-U1)."""

from __future__ import annotations

import csv
import io
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing, ListingObservation
from app.models.listing_site import ListingSite
from app.services.listing_capture.access import (
    pair_scope,
    listing_scope_conditions,
    product_scope_conditions,
    require_customer,
    require_product,
    validate_listing_url,
)
from app.services.listing_capture.activation import (
    activation_marker, mark_observed, resolution_destination, stamp_activation,
)
from app.services.listing_capture.adapters import (
    SiteConfig,
    adapter_module,
    configured_adapter,
    missing_fields,
    seller_role_label,
)
from app.services.listing_capture.marketplace_vocab import (
    LISTING_SOURCE_SET,
    LISTING_STATUS_SET,
    PARSER_VERSION,
)
from app.services.listing_capture.observation import (
    compress_snapshot,
    decompress_snapshot,
    parse_snapshot_text,
    should_backoff_dead_link,
)
from app.services.listing_capture.sites import site_for_customer, site_for_listing

_log = logging.getLogger(__name__)

# Snapshot policy (Warren, 2026-10-08, N-0101; all retailers): store the raw page
# snapshot only when the extracted fields changed versus the listing's previous
# successful observation (HTTP 200 + parse ok), on its first observation, or when the
# fetch or parse failed. An unchanged observation is stored without a payload and says
# so in ``parse_flags.snapshot_skipped`` (re-parse then has nothing to read).
# Snapshots older than 90 days are cleared by ``snapshot_retention`` (payload only).
SNAPSHOT_SKIPPED_UNCHANGED = "unchanged"


def _listing_capture_schedule_enabled_from_env() -> bool:
    """Live env read — `CIP_LISTING_CAPTURE_SCHEDULE` truthy values: 1/true/on."""
    raw = os.environ.get("CIP_LISTING_CAPTURE_SCHEDULE", "")
    return raw.strip().lower() in ("1", "true", "on")


# Tenant gate — default disabled. Evaluated once at import for callers that read the
# module constant directly; `scheduler_should_run` re-reads the env live so tests
# (monkeypatch) and runtime toggles take effect without a process restart.
LISTING_CAPTURE_SCHEDULE_ENABLED = _listing_capture_schedule_enabled_from_env()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lock_registration_pair(session: Session, tenant_id: str, customer_id: int, site_key: str) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"listing-registration:{tenant_id}:{customer_id}:{site_key}"})


def create_listing(
    session: Session,
    *,
    customer_id: int,
    url: str,
    marketplace: str,
    product_id: int | None = None,
    source: str = "manual",
    registered_by: str | None = None,
    external_id: str | None = None,
    notes: str | None = None,
    site: SiteConfig | None = None,
    tenant_id: str | None = None,
) -> CustomerListing:
    """A listing on a site the customer's tenant already has (``listing_site``); the site need not
    have a page reader yet (it is not fetched until it does)."""
    mkt = marketplace.strip().lower()
    src = source.strip().lower()
    if tenant_id is not None:
        require_customer(session, tenant_id, customer_id)
        _lock_registration_pair(session, tenant_id, customer_id, mkt)
        require_customer(session, tenant_id, customer_id)
        if product_id is not None:
            require_product(session, tenant_id, product_id)
    site = site if site is not None else site_for_customer(session, customer_id, mkt)
    if site is None or site.site_key != mkt or (tenant_id is not None and site.tenant_id != tenant_id):
        raise ValueError(f"unknown site: {marketplace} (add it under Sites & sellers first)")
    if not site.is_active:
        raise ValueError(f"site {mkt} is inactive")
    if src not in LISTING_SOURCE_SET:
        raise ValueError(f"unknown source: {source}")
    url_s = url.strip()
    external = (external_id or "").strip() or None
    if external is not None and len(external) > 128:
        raise ValueError("external id is too long")
    if not url_s or len(url_s) > 1024:
        raise ValueError("url required (maximum 1024 characters)")
    if tenant_id is not None:
        url_s = validate_listing_url(session, site, customer_id, url_s)
        if session.scalar(select(CustomerListing.id).where(
            CustomerListing.customer_id == customer_id,
            CustomerListing.url == url_s,
        )) is not None:
            raise ValueError("listing URL already registered for this customer")
        if external is not None and session.scalar(select(CustomerListing.id).where(
            CustomerListing.customer_id == customer_id, CustomerListing.marketplace == mkt,
            CustomerListing.external_id == external,
        )) is not None:
            raise ValueError("external listing identity already registered for this customer and site")
    row = CustomerListing(
        customer_id=int(customer_id),
        product_id=int(product_id) if product_id is not None else None,
        url=url_s,
        marketplace=mkt,
        status="active",
        source=src,
        registered_by=registered_by,
        registered_at=_now(),
        external_id=external,
        notes=notes,
    )
    session.add(row)
    session.flush()
    if tenant_id is not None:
        stamp_activation(row, operation="registration")
    return row


def set_listing_status(
    session: Session,
    listing: CustomerListing,
    *,
    status: str,
    observed_at: datetime | None = None,
) -> CustomerListing:
    st = status.strip().lower()
    if st not in LISTING_STATUS_SET:
        raise ValueError(f"unknown status: {status}")
    listing.status = st
    listing.status_observed_at = observed_at or _now()
    session.add(listing)
    return listing


def import_listings_csv(
    session: Session,
    *,
    csv_text: str,
    registered_by: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Per-row FLAG≠BLOCK — bad rows collected; good rows committed."""
    reader = csv.DictReader(io.StringIO(csv_text))
    created = 0
    activations: list[dict[str, Any]] = []
    flags: list[dict[str, Any]] = []
    indexed = []
    for i, row in enumerate(reader, 1):
        try:
            cid = int(str(row.get("customer_id") or "").strip())
        except ValueError:
            flags.append({"row": i, "error": "invalid customer id"})
            continue
        indexed.append((cid, str(row.get("marketplace") or "").strip().lower(), i, row))
    for cid, mkt, i, row in sorted(indexed, key=lambda item: item[:3]):
        try:
            url = str(row.get("url") or "").strip()
            pid_raw = str(row.get("product_id") or "").strip()
            pid = int(pid_raw) if pid_raw else None
            with session.begin_nested():
                listing = create_listing(
                    session,
                    customer_id=cid,
                    url=url,
                    marketplace=mkt,
                    product_id=pid,
                    source="csv_import",
                    registered_by=registered_by,
                    external_id=str(row.get("external_id") or "").strip() or None,
                    tenant_id=tenant_id,
                )
            created += 1
            if tenant_id is not None:
                activations.extend(stamp_activation(listing, operation="registration"))
        except ValueError as exc:
            flags.append({"row": i, "error": str(exc)})
        except IntegrityError:
            flags.append({"row": i, "error": "listing conflicts with an existing registration"})
    session.flush()
    return {"created": created, "row_flags": sorted(flags, key=lambda flag: flag["row"]), "ok": True, "activations": activations}


def suggested_url_for_seed(session: Session, seed: CstListingSeed) -> str | None:
    """A remembered confirmed product link. The report stock code is never a link."""
    product_id = getattr(seed, "product_id", None)
    if product_id is None:
        return None
    site = site_for_customer(session, getattr(seed, "customer_id", None), getattr(seed, "marketplace", None))
    if site is None or site.id is None:
        return None
    from app.services.listing_capture.links import confirmed_link

    row = confirmed_link(session, site.id, int(product_id))
    return row.url if row is not None else None


def require_owned_seed(
    session: Session,
    *,
    seed_id: int,
    tenant_id: str,
    customer_id: int | None = None,
    site_key: str | None = None,
) -> CstListingSeed:
    """Load a seed only when tenant, customer, site and product ownership match."""
    site_key = pair_scope(customer_id, site_key)
    seed = session.get(CstListingSeed, int(seed_id))
    if seed is None:
        raise ValueError(f"seed {seed_id} not found")
    require_customer(session, tenant_id, seed.customer_id)
    if customer_id is not None and int(seed.customer_id) != int(customer_id):
        raise ValueError("seed scope does not match")
    if (
        site_key is not None
        and str(seed.marketplace).strip().lower() != str(site_key).strip().lower()
    ):
        raise ValueError("seed scope does not match")
    _lock_registration_pair(session, tenant_id, seed.customer_id, str(seed.marketplace).strip().lower())
    if seed.product_id is not None:
        require_product(session, tenant_id, seed.product_id)
        site_id = session.scalar(select(ListingSite.id).where(
            ListingSite.tenant_id == tenant_id,
            ListingSite.site_key == str(seed.marketplace).strip().lower(),
        ))
        if site_id is not None:
            from app.services.listing_capture.links import lock_product_decision

            lock_product_decision(session, int(site_id), seed.product_id)
    target = (seed.customer_id, seed.marketplace, seed.product_id, seed.external_id)
    seed = session.get(CstListingSeed, int(seed_id), with_for_update=True, populate_existing=True)
    if seed is None or (seed.customer_id, seed.marketplace, seed.product_id, seed.external_id) != target:
        raise ValueError("proposal changed since review")
    require_customer(session, tenant_id, seed.customer_id)
    if seed.product_id is not None:
        require_product(session, tenant_id, seed.product_id)
    return seed


def list_proposals(
    session: Session,
    *,
    status: str = "proposed",
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
) -> list[dict[str, Any]]:
    q = (status or "proposed").strip().lower()
    stmt = select(CstListingSeed).order_by(CstListingSeed.id)
    if tenant_id:
        site_key = pair_scope(customer_id, site_key)
        stmt = stmt.join(DimCustomer, DimCustomer.id == CstListingSeed.customer_id).where(
            DimCustomer.tenant_id == str(tenant_id),
            DimCustomer.merged_into_customer_id.is_(None),
            or_(CstListingSeed.product_id.is_(None), CstListingSeed.product_id.in_(
                select(DimProduct.id).where(*product_scope_conditions(tenant_id))
            )),
        )
    if customer_id is not None:
        stmt = stmt.where(CstListingSeed.customer_id == int(customer_id))
    if site_key:
        stmt = stmt.where(func.lower(func.trim(CstListingSeed.marketplace)) == str(site_key).strip().lower())
    if q not in {"all", "*"}:
        stmt = stmt.where(CstListingSeed.status == q)
    rows = list(session.scalars(stmt).all())
    labels = product_labels(session, [r.product_id for r in rows])
    editable_ids = set(session.scalars(select(DimProduct.id).where(
        *product_scope_conditions(tenant_id, editable=True), DimProduct.id.in_(labels),
    )).all()) if tenant_id is not None and labels else set(labels)
    suggestions: dict[tuple[str, int], str] = {}
    if tenant_id is not None and labels:
        from app.models.listing_link import LINK_CONFIRMED, ListingLink

        suggestions = {(key, int(pid)): url for key, pid, url in session.execute(
            select(ListingSite.site_key, ListingLink.product_id, ListingLink.url)
            .join(ListingLink, ListingLink.site_id == ListingSite.id)
            .where(ListingSite.tenant_id == tenant_id, ListingLink.tenant_id == tenant_id,
                   ListingLink.status == LINK_CONFIRMED, ListingLink.product_id.in_(labels),
                   ListingSite.site_key.in_({str(row.marketplace).strip().lower() for row in rows})),
        ).all()}
    out: list[dict[str, Any]] = []
    for r in rows:
        sku, name = (
            labels.get(int(r.product_id), (None, None))
            if r.product_id is not None
            else (None, None)
        )
        out.append(
            {
                "id": r.id,
                "customer_id": r.customer_id,
                "marketplace": r.marketplace,
                "external_id": r.external_id,
                "product_id": r.product_id,
                "product_sku": sku,
                "product_name": name,
                "editable": r.product_id is None or int(r.product_id) in editable_ids,
                "status": r.status,
                "source": "CST feed",
                "import_job_id": r.import_job_id,
                "suggested_url": (suggestions.get((str(r.marketplace).strip().lower(), r.product_id))
                                  if tenant_id is not None else suggested_url_for_seed(session, r)),
            }
        )
    return out


def confirm_proposal(
    session: Session,
    *,
    seed_id: int,
    url: str,
    registered_by: str | None = None,
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
    reviewed: dict[str, Any] | None = None,
) -> CustomerListing:
    """Steward confirm → create listing source=feed_proposal. Never auto-create."""
    if tenant_id:
        seed = require_owned_seed(
            session,
            seed_id=seed_id,
            tenant_id=tenant_id,
            customer_id=customer_id,
            site_key=site_key,
        )
    else:
        seed = session.get(CstListingSeed, seed_id, with_for_update=True, populate_existing=True)
        if seed is None:
            raise ValueError(f"seed {seed_id} not found")
    if seed.status != "proposed":
        raise ValueError(f"seed status is {seed.status}, expected proposed")
    if reviewed is not None and (
        reviewed.get("product_id") != seed.product_id
        or reviewed.get("external_id") != seed.external_id
        or reviewed.get("suggested_url") != suggested_url_for_seed(session, seed)
    ):
        raise ValueError("proposal changed since review; refresh before confirming")
    listing = create_listing(
        session,
        customer_id=int(seed.customer_id),
        url=url,
        marketplace=str(seed.marketplace),
        product_id=int(seed.product_id) if seed.product_id is not None else None,
        source="feed_proposal",
        registered_by=registered_by,
        external_id=str(seed.external_id),
        tenant_id=tenant_id,
    )
    seed.status = "confirmed"
    session.add(seed)
    session.flush()
    return listing


def confirm_suggested_proposals(
    session: Session,
    *,
    registered_by: str | None = None,
    limit: int | None = None,
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
    reviewed: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Confirm proposed seeds that have a suggested product link — skip seeds without one.

    Still steward-initiated (explicit call / UI button). Never invents a URL when
    ``suggested_url_for_seed`` returns None.
    """
    if tenant_id and (customer_id is None or not str(site_key or "").strip()):
        raise ValueError("customer_id and site_key are required")
    stmt = select(CstListingSeed).where(CstListingSeed.status == "proposed")
    if tenant_id:
        site_key = pair_scope(customer_id, site_key)
        require_customer(session, tenant_id, customer_id)
        stmt = stmt.join(DimCustomer, DimCustomer.id == CstListingSeed.customer_id).where(
            DimCustomer.tenant_id == str(tenant_id),
            DimCustomer.merged_into_customer_id.is_(None),
            or_(CstListingSeed.product_id.is_(None), CstListingSeed.product_id.in_(
                select(DimProduct.id).where(*product_scope_conditions(tenant_id, editable=True))
            )),
        )
    if customer_id is not None:
        stmt = stmt.where(CstListingSeed.customer_id == int(customer_id))
    if site_key:
        stmt = stmt.where(func.lower(func.trim(CstListingSeed.marketplace)) == str(site_key).strip().lower())
    count_stmt = select(func.count()).select_from(stmt.subquery())
    if reviewed is not None:
        stmt = stmt.where(CstListingSeed.id.in_(reviewed))
    rows = list(session.scalars(stmt.order_by(CstListingSeed.product_id, CstListingSeed.id).limit(min(limit or 500, 500))).all())
    confirmed = 0
    skipped: list[dict[str, Any]] = []
    activations: list[dict[str, Any]] = []
    for seed in rows:
        if limit is not None and confirmed >= int(limit):
            break
        if customer_id is not None and int(seed.customer_id) != int(customer_id):
            continue
        if site_key and str(seed.marketplace).strip().lower() != str(site_key).strip().lower():
            continue
        seed_id = int(seed.id)
        try:
            with session.begin_nested():
                if tenant_id:
                    seed = require_owned_seed(
                        session, seed_id=seed_id, tenant_id=tenant_id,
                        customer_id=customer_id, site_key=site_key,
                    )
                url = suggested_url_for_seed(session, seed)
                if not url:
                    raise ValueError("no_suggested_url")
                listing = confirm_proposal(
                    session, seed_id=seed_id, url=url, registered_by=registered_by,
                    tenant_id=tenant_id, customer_id=customer_id, site_key=site_key,
                    reviewed=reviewed[seed_id] if reviewed is not None else None,
                )
        except (ValueError, IntegrityError):
            skipped.append({"reason": "proposal_unavailable_or_conflicting"})
            continue
        confirmed += 1
        activations.extend(stamp_activation(listing, operation="registration"))
    session.flush()
    return {
        "confirmed": confirmed,
        "skipped": skipped,
        "proposed_remaining": int(session.scalar(count_stmt) or 0),
        "reviewed_not_available": max(0, min(limit or 500, len(reviewed)) - len(rows)) if reviewed is not None else 0,
        "activations": activations,
    }


def reject_proposal(
    session: Session,
    *,
    seed_id: int,
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
) -> CstListingSeed:
    if tenant_id:
        seed = require_owned_seed(
            session,
            seed_id=seed_id,
            tenant_id=tenant_id,
            customer_id=customer_id,
            site_key=site_key,
        )
    else:
        seed = session.get(CstListingSeed, seed_id, with_for_update=True, populate_existing=True)
        if seed is None:
            raise ValueError(f"seed {seed_id} not found")
    if seed.status != "proposed":
        raise ValueError(f"seed status is {seed.status}, expected proposed")
    seed.status = "rejected"
    session.add(seed)
    return seed


def _write_back_verified_url(
    session: Session,
    listing: CustomerListing,
    *,
    url: str | None,
    verified_at: datetime,
) -> None:
    """Stamp ``meta_json.url_verified_at``; optionally rewrite ``url`` to the resolved one.

    The first replaced value is kept in ``meta_json.original_url`` (never overwritten).
    If another listing of the same customer already holds the resolved URL (two report
    SKUs resolving to one page id; ``uq_customer_listing_customer_url``), nothing is
    rewritten or stamped: the id is recorded in ``meta_json.url_conflict_listing_id``
    and the URL stays unverified. Listings are never merged here.
    """
    meta = listing.meta_json if isinstance(getattr(listing, "meta_json", None), dict) else {}
    meta = dict(meta)
    new_url = (url or "").strip()
    if len(new_url) > 1024:
        meta["url_resolution_refused"] = "url_too_long"
        meta.pop("url_verified_at", None)
        listing.meta_json = meta
        return
    if new_url and new_url != listing.url:
        other = session.scalar(
            select(CustomerListing.id).where(
                CustomerListing.customer_id == listing.customer_id,
                CustomerListing.url == new_url,
                CustomerListing.id != listing.id,
            )
        )
        if other is not None:
            meta["url_conflict_listing_id"] = int(other)
            meta.pop("url_verified_at", None)
            listing.meta_json = meta
            return
        meta.setdefault("original_url", listing.url)
        listing.url = new_url
    meta.pop("url_conflict_listing_id", None)
    meta.pop("url_resolution_refused", None)
    meta["url_verified_at"] = verified_at.isoformat()
    listing.meta_json = meta


def listing_url_verified_at(
    listing: CustomerListing,
    *,
    last_ok_fetch_at: datetime | None = None,
    site: SiteConfig | None = None,
) -> str | None:
    """When the stored URL was last verified to open the product page, else None.

    Definition ("verified"):
    - ``meta_json.url_verified_at`` is set (stamped by ``record_observation`` when the
      stored URL was fetched/resolved successfully); or
    - only when the site's reader fetches the stored URL itself: an observation with HTTP
      200 and parse ``ok`` (``last_ok_fetch_at``). A reader that reads a data endpoint by
      page id does not open the stored URL, so its price observation does NOT verify it.
    A ``dead_link`` status overrides this in the UI.
    """
    meta = listing.meta_json if isinstance(getattr(listing, "meta_json", None), dict) else {}
    activation = meta.get("activation") or {}
    if activation.get("marker") and activation.get("observed_marker") != activation["marker"]:
        return None
    stamped = meta.get("url_verified_at")
    if stamped:
        return str(stamped)
    module = adapter_module(site.adapter_key) if site is not None else None
    if module is not None and module.READS_STORED_URL and last_ok_fetch_at is not None:
        return last_ok_fetch_at.isoformat()
    return None


def last_ok_fetch_by_listing(session: Session, listing_ids: list[int]) -> dict[int, datetime]:
    """Latest HTTP-200 + parse-ok observation time per listing (for URL verification)."""
    ids = sorted({int(i) for i in listing_ids})
    if not ids:
        return {}
    rows = session.execute(
        select(ListingObservation.listing_id, func.max(ListingObservation.fetched_at))
        .where(
            ListingObservation.listing_id.in_(ids),
            ListingObservation.http_status == 200,
            ListingObservation.parse_status == "ok",
        )
        .group_by(ListingObservation.listing_id)
    ).all()
    return {int(lid): at for lid, at in rows if at is not None}


def _listing_meta(listing: Any) -> dict[str, Any]:
    meta = getattr(listing, "meta_json", None)
    return dict(meta) if isinstance(meta, dict) else {}


def listing_consecutive_failures(listing: Any) -> int:
    """Consecutive dead (404/410) results, kept in ``meta_json`` until U2's M4 column."""
    try:
        return max(0, int(_listing_meta(listing).get("consecutive_failures") or 0))
    except (TypeError, ValueError):
        return 0


def _listing_last_failure_at(listing: Any) -> datetime | None:
    raw = _listing_meta(listing).get("last_failure_at")
    if raw:
        try:
            at = datetime.fromisoformat(str(raw))
            return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return getattr(listing, "status_observed_at", None)


def listing_in_dead_link_backoff(listing: Any, *, now: datetime | None = None) -> bool:
    return should_backoff_dead_link(
        consecutive_dead=listing_consecutive_failures(listing),
        last_fetch_at=_listing_last_failure_at(listing),
        now=now,
    )


def _seen_in_stock(availability: str | None) -> bool:
    a = (availability or "").strip().lower().replace("_", " ")
    return "out" not in a and ("in stock" in a or a == "instock")


def previous_successful_observation(session: Session, listing_id: int | None) -> ListingObservation | None:
    """The listing's latest HTTP-200 + parse-ok observation (snapshot payload not loaded)."""
    if listing_id is None:
        return None
    stmt = (
        select(ListingObservation)
        .options(defer(ListingObservation.raw_snapshot))
        .where(
            ListingObservation.listing_id == listing_id,
            ListingObservation.http_status == 200,
            ListingObservation.parse_status == "ok",
        )
        .order_by(ListingObservation.fetched_at.desc(), ListingObservation.id.desc())
        .limit(1)
    )
    prev = session.scalars(stmt).first()
    # Anything that is not a stored observation (e.g. a mocked session) counts as "no
    # previous observation", which keeps the snapshot: the safe direction.
    return prev if isinstance(prev, ListingObservation) else None


def _price_key(value: Any) -> str | None:
    """Price as stored (Numeric(18, 4)), so a float parse and a DB Decimal compare equal."""
    if value is None:
        return None
    try:
        return str(Decimal(str(value)).quantize(Decimal("0.0001")))
    except (InvalidOperation, ValueError):
        return str(value)


def extraction_unchanged(prev: ListingObservation | None, *, parsed: Any, parser_version: str) -> bool:
    """True when ``parsed`` extracts exactly what ``prev`` holds.

    Compared: parser version, price, availability, promo badge, every key the parser
    put in its own flags (method, VAT basis, page id/variant id/SKU, RRP, canonical URL,
    SKU match, ...), and the buy-box seller and offer count when the reader returned offers
    (a seller-only change is evidence for an Own/Competition change). Fetch-side flags,
    CPOR activation and status transitions are not extracted fields and are not compared.
    """
    if prev is None or getattr(parsed, "parse_status", None) != "ok":
        return False
    if (prev.parser_version or "") != (parser_version or ""):
        return False
    if _price_key(prev.extracted_price) != _price_key(parsed.price):
        return False
    if (prev.extracted_availability or None) != (parsed.availability or None):
        return False
    if (prev.extracted_promo_badge or None) != (parsed.promo_badge or None):
        return False
    prev_flags = prev.parse_flags if isinstance(prev.parse_flags, dict) else {}
    for key, value in (parsed.flags or {}).items():
        if prev_flags.get(key) != value:
            return False
    offers = [o for o in (getattr(parsed, "offers", None) or []) if isinstance(o, dict)]
    if offers:
        prev_count = getattr(prev, "offer_count", None)
        if prev_count is not None and int(prev_count) != len(offers):
            return False
        buy = next((o for o in offers if o.get("is_buy_box")), None)
        seller = str((buy or {}).get("seller_name") or "").strip()
        # A reader that names no seller falls back to the site's own seller on write, so only
        # a named seller is compared. A seller the page leaves unknown is not filled in, so it
        # is a change from a stored seller.
        prev_seller = str(getattr(prev, "buy_box_seller", None) or "").strip()
        if seller and seller != prev_seller:
            return False
        if not seller and (buy or {}).get("seller_unknown") and prev_seller:
            return False
    return True


def _attach_offers(session: Session, obs: ListingObservation, listing: Any, site: SiteConfig | None, parsed: Any, captured_at: datetime) -> None:
    """Keep every offer. ``extracted_price`` is already the buy-box price (the shopper's price)."""
    from app.models.listing_offer import ListingOffer

    offers = list(getattr(parsed, "offers", None) or [])
    if not offers and getattr(parsed, "price", None) is not None:
        offers = [
            {
                "seller_name": site.first_party_seller if site is not None else None,
                "seller_id": None,
                "price": parsed.price,
                "availability": parsed.availability,
                "is_buy_box": True,
                "offer_ref": None,
                "condition": None,
            }
        ]
    customer_id = getattr(listing, "customer_id", None)
    buy = next((o for o in offers if o.get("is_buy_box")), None)
    # An unknown seller (the page names sellers, none tied to the price) stays unknown: filling
    # in the own seller would read as Own (Codex review of PR #104, B1).
    if (
        buy is not None
        and not buy.get("seller_name")
        and not buy.get("seller_unknown")
        and site is not None
        and site.first_party_seller
    ):
        buy["seller_name"] = site.first_party_seller
    tenant = site.tenant_id if site is not None else "default"
    if getattr(obs, "id", None) is None:
        return

    def _ownership(offer: dict[str, Any]) -> bool | None:
        # An unknown seller (no name, no id, marked seller_unknown by the reader) has unknown
        # ownership: is_own_seller would answer False for it and the label would read
        # Competition (Codex review of PR #104, round 2 B1).
        if site is None:
            return None
        if offer.get("seller_unknown") and not offer.get("seller_name") and not offer.get("seller_id"):
            return None
        return site.is_own_seller(customer_id, name=offer.get("seller_name"), seller_id=offer.get("seller_id"))

    for offer in offers:
        own = _ownership(offer)
        session.add(
            ListingOffer(
                tenant_id=tenant,
                observation_id=int(obs.id),
                listing_id=int(getattr(listing, "id")),
                seller_name=offer.get("seller_name"),
                seller_id=offer.get("seller_id"),
                price=offer.get("price"),
                availability=offer.get("availability"),
                is_buy_box=bool(offer.get("is_buy_box")),
                is_own_seller=own,
                offer_ref=offer.get("offer_ref"),
                condition=offer.get("condition"),
                captured_at=captured_at,
            )
        )
    obs.offer_count = len(offers)
    if buy is not None:
        obs.buy_box_seller = buy.get("seller_name")
        obs.buy_box_own = _ownership(buy)
    session.add(obs)


def _skipped_observation(session: Session, listing: Any, flags: dict[str, Any]) -> ListingObservation:
    obs = ListingObservation(
        listing_id=listing.id,
        fetched_at=_now(),
        http_status=None,
        raw_snapshot=None,
        parser_version=PARSER_VERSION,
        parse_status="skipped",
        parse_flags=flags,
    )
    session.add(obs)
    session.flush()
    return obs


def _copy_fetch_meta(target, source) -> None:
    for name in (
        "last_refused",
        "last_status",
        "last_final_url",
        "last_redirected",
        "last_permanent_redirect",
    ):
        if hasattr(source, name):
            setattr(target, name, getattr(source, name))


def _with_headers(http_get, headers: dict[str, str]):
    if not headers:
        return http_get

    def _get(url: str) -> tuple[int, str]:
        result = http_get(url, headers=headers)
        _copy_fetch_meta(_get, http_get)
        return result

    return _get


def _destination_key(url: str) -> tuple[str, str, str]:
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    path = (parts.path or "/").rstrip("/") or "/"
    return host, path, parts.query


def _same_destination(left: str, right: str) -> bool:
    return bool(left) and bool(right) and _destination_key(left) == _destination_key(right)


_HTML_DESTINATION_REFUSALS = frozenset({
    "url_outside_site",
    "conflicting_confirmed_page",
    "url_conflict",
    "details_page_id_mismatch",
    "changed_destination",
    "identity_mismatch",
    "temporary_redirect",
    "destination_changed",
    "previously_rejected",
    "review_pending",
    "shared_review_pending",
    "previously_decided",
    "site_not_stored",
})


def _review_html_destination(
    session: Session,
    listing: CustomerListing,
    site: SiteConfig,
    *,
    product: DimProduct | None,
    body: str,
    fetch_flags: dict[str, Any],
) -> str | None:
    """Refuse to credit a moved HTML page. Queue a confirmed replacement for review."""
    stored = str(getattr(listing, "url", "") or "")
    final_url = str(fetch_flags.get("final_url") or stored)
    if _same_destination(stored, final_url):
        return None
    fetch_flags["destination_changed"] = True
    if not isinstance(session, Session) or not isinstance(listing, CustomerListing):
        return "destination_changed"
    if product is None or not isinstance(product, DimProduct) or listing.product_id is None:
        return "destination_changed"
    from app.services.listing_capture.identity import catalogue_corroboration, page_facts_from_html
    from app.services.listing_capture.links import (
        apply_url_to_listing,
        confirmed_link,
        lock_product_decision,
        queue_case,
        remember_link,
        _open_queue,
        _rejected_urls,
        _not_on_site,
    )
    from app.models.listing_link import LINK_CONFIRMED

    try:
        final_url = validate_listing_url(session, site, listing.customer_id, final_url)
    except ValueError:
        return "url_outside_site"
    facts = page_facts_from_html(body)
    from app.services.listing_capture.web_discovery.matching import ArticleCodeIndex

    how = catalogue_corroboration(
        session,
        site.tenant_id,
        product,
        facts,
        codes=ArticleCodeIndex.load(session, str(site.tenant_id), int(listing.customer_id)),
        url=final_url,
    )
    if how is None:
        return "identity_mismatch"
    if site.id is None:
        return "destination_changed"
    lock_product_decision(session, int(site.id), int(listing.product_id))
    session.refresh(listing, with_for_update=True)
    if listing.url != stored or listing.product_id != product.id or listing.status == "delisted":
        return "destination_changed"
    if final_url in _rejected_urls(session, int(site.id), int(listing.product_id)) or _not_on_site(
        session, int(site.id), int(listing.product_id)
    ):
        return "previously_rejected"
    conflict = session.scalar(
        select(CustomerListing.id).where(
            CustomerListing.customer_id == listing.customer_id,
            CustomerListing.url == final_url,
            CustomerListing.id != listing.id,
        )
    )
    if conflict is not None:
        listing.meta_json = {**_listing_meta(listing), "url_conflict_listing_id": int(conflict)}
        return "url_conflict"
    remembered = confirmed_link(session, int(site.id), int(listing.product_id))
    permanent = bool(fetch_flags.get("permanent_redirect"))
    if not permanent:
        return "temporary_redirect"
    pending = _open_queue(session, int(site.id), int(listing.product_id))
    confirmed_conflict = remembered is not None and not _same_destination(remembered.url, final_url)
    if pending is not None or confirmed_conflict:
        outcome = queue_case(
            session,
            site=site,
            product_id=int(listing.product_id),
            customer_id=int(listing.customer_id),
            listing_id=int(listing.id),
            reason="changed_destination",
            candidates=[{"url": final_url}],
            evidence={
                "corroboration": how,
                "final_url": final_url,
                "permanent_redirect": permanent,
                "page_facts": facts,
            },
        )
        if outcome == "saved":
            return "changed_destination"
        return outcome
    previous_url = listing.url
    previous_meta = dict(_listing_meta(listing))
    conflict_reason = apply_url_to_listing(session, listing, final_url)
    if conflict_reason:
        return conflict_reason
    remembered_row = remember_link(
        session,
        site=site,
        product_id=int(listing.product_id),
        url=final_url,
        status=LINK_CONFIRMED,
        evidence={"corroboration": how, "source": "poll_redirect"},
        actor="poll_redirect",
    )
    if remembered_row is None:
        listing.url = previous_url
        listing.meta_json = previous_meta
        session.add(listing)
        return "previously_rejected"
    stamp_activation(listing, operation=f"redirect:{listing.id}")
    return None


def record_observation(
    session: Session,
    listing: CustomerListing,
    *,
    http_get=None,
    consecutive_dead: int | None = None,
    site: SiteConfig | None = None,
) -> ListingObservation:
    """Fetch (mocked) + compress + parse with the site's page reader. Parse failure retains snapshot.

    ``site`` defaults to the listing's site in its customer's tenant. A site without a
    configured reader is not fetched: a ``skipped`` row says ``site_not_configured``.

    Snapshot policy (2026-10-08): the payload is kept on the first observation, when the
    fetch or parse failed, when the extracted fields changed versus the previous
    successful observation, or on a status transition; otherwise the row is stored with
    ``raw_snapshot=None`` and ``parse_flags.snapshot_skipped='unchanged'``. Kept rows say
    why in ``parse_flags.snapshot_stored``.

    ``consecutive_dead`` defaults to the listing's tracked ``meta_json.consecutive_failures``.
    Status transitions are written on the observation as ``parse_flags.status_transition``.
    """
    if consecutive_dead is None:
        consecutive_dead = listing_consecutive_failures(listing)
        backoff_from = _listing_last_failure_at(listing)
    else:
        backoff_from = listing.status_observed_at
    if should_backoff_dead_link(consecutive_dead=consecutive_dead, last_fetch_at=backoff_from):
        return _skipped_observation(session, listing, {"reason": "dead_link_backoff"})

    site = site if site is not None else site_for_listing(session, listing)
    adapter = configured_adapter(site)
    if adapter is None:
        return _skipped_observation(
            session,
            listing,
            {
                "reason": "site_not_configured",
                "marketplace": (listing.marketplace or "").strip().lower(),
                "missing": missing_fields(site) if site is None or site.is_active else ["is_active"],
            },
        )
    if http_get is None:
        raise RuntimeError("Live HTTP disabled in LC-U1 — inject http_get mock")

    preferred_sku = getattr(listing, "external_id", None)
    meta = _listing_meta(listing)
    marker = activation_marker(listing)
    ean = None
    product = None
    product_id = getattr(listing, "product_id", None)
    if product_id is not None:
        loaded = session.get(DimProduct, product_id)
        if isinstance(loaded, DimProduct) or not adapter.READS_STORED_URL:
            product = loaded
        if product is not None and not adapter.READS_STORED_URL:
            ean = getattr(product, "ean", None) or getattr(product, "upc", None)
    from app.services.listing_capture.identity import product_models

    # Snapshot the authorized destination before transport. A steward may link or
    # reactivate the listing while the request is in flight.
    destination = (listing.customer_id, product_id, listing.marketplace, listing.url, marker) if isinstance(listing, CustomerListing) else None
    status, body, fetch_flags = adapter.fetch(
        site,
        url=listing.url,
        http_get=_with_headers(http_get, adapter.request_headers(site)),
        external_id=preferred_sku,
        ean=ean,
        known_page_id=(str(meta.get("page_id") or "") or None
                       if meta.get("page_id_destination") == resolution_destination(listing) else None),
        models=product_models(product) if product is not None else None,
    )
    if destination is not None and isinstance(session, Session):
        session.refresh(listing, with_for_update=True)
        current_destination = (listing.customer_id, listing.product_id, listing.marketplace,
                               listing.url, activation_marker(listing))
        if current_destination != destination or listing.status == "delisted":
            return _skipped_observation(session, listing, {"reason": "listing_changed_during_fetch"})
        meta = _listing_meta(listing)
    blob = compress_snapshot(body)
    # The reader sees only this listing's customer's seller identity (shared sites).
    reader_site = site.for_customer(getattr(listing, "customer_id", None))
    parsed = adapter.parse(
        body, site=reader_site, preferred_sku=preferred_sku, parser_version=PARSER_VERSION
    )
    # A remembered steward decision is authoritative. A different resolved page
    # must reach review before it can satisfy this activation or rewrite its URL.
    resolved_url = None
    if status == 200 and not fetch_flags.get("reason") and parsed.parse_status == "ok" and not adapter.READS_STORED_URL:
        resolved_url = adapter.verified_url(site, fetch_flags, dict(parsed.flags or {}))
        if resolved_url and isinstance(listing, CustomerListing) and isinstance(session, Session):
            from app.services.listing_capture.links import confirmed_link, lock_product_decision
            from app.services.listing_capture.adapters.rest_buybox import page_id_from_url

            try:
                resolved_url = validate_listing_url(session, site, listing.customer_id, resolved_url)
            except ValueError:
                fetch_flags = {**fetch_flags, "reason": "url_outside_site"}
            if site.id is not None and product_id is not None:
                lock_product_decision(session, site.id, product_id)
                remembered = confirmed_link(session, site.id, product_id)
                if remembered is not None and remembered.url != resolved_url:
                    if remembered.url == listing.url and page_id_from_url(site, remembered.url) == fetch_flags.get("resolved_page_id"):
                        resolved_url = remembered.url
                    else:
                        fetch_flags = {**fetch_flags, "reason": "conflicting_confirmed_page"}
        if resolved_url and resolved_url != listing.url and not fetch_flags.get("reason"):
            conflict = session.scalar(select(CustomerListing.id).where(
                CustomerListing.customer_id == listing.customer_id,
                CustomerListing.url == resolved_url,
                CustomerListing.id != listing.id,
            ))
            if conflict is not None:
                listing.meta_json = {**_listing_meta(listing), "url_conflict_listing_id": int(conflict)}
                fetch_flags = {**fetch_flags, "reason": "url_conflict"}
    if (
        adapter.READS_STORED_URL
        and status == 200
        and not fetch_flags.get("reason")
        and isinstance(listing, CustomerListing)
    ):
        stored = str(getattr(listing, "url", "") or "")
        final_url = str(fetch_flags.get("final_url") or stored)
        if not _same_destination(stored, final_url):
            if parsed.parse_status != "ok" or parsed.price is None:
                fetch_flags = {**fetch_flags, "reason": "destination_changed", "destination_changed": True}
            else:
                moved = _review_html_destination(
                    session,
                    listing,
                    site,
                    product=product if isinstance(product, DimProduct) else None,
                    body=body,
                    fetch_flags=fetch_flags,
                )
                if moved:
                    fetch_flags = {**fetch_flags, "reason": moved}
                else:
                    marker = activation_marker(listing)
    elif adapter.READS_STORED_URL and status == 200 and not fetch_flags.get("reason"):
        stored = str(getattr(listing, "url", "") or "")
        final_url = str(fetch_flags.get("final_url") or stored)
        if not _same_destination(stored, final_url):
            fetch_flags = {**fetch_flags, "reason": "destination_changed", "destination_changed": True}
    if fetch_flags.get("reason") in _HTML_DESTINATION_REFUSALS:
        parsed.parse_status = "parse_failed"
        parsed.price = None
        parsed.availability = None
        parsed.offers = None
        refused_meta = _listing_meta(listing)
        refused_meta.pop("url_verified_at", None)
        refused_meta["url_resolution_refused"] = fetch_flags["reason"]
        listing.meta_json = refused_meta
    flags = {**fetch_flags, **dict(parsed.flags or {})}
    if fetch_flags.get("reason"):
        # Parser flags overwrite ``reason``; keep the fetch-side reason for diagnosis.
        flags["fetch_reason"] = fetch_flags["reason"]
    from app.services.listing_capture.cpor_activation import (
        as_of_from_fetched_at,
        evaluate_cpor_activation,
    )

    fetched_at = _now()
    activation = evaluate_cpor_activation(
        session,
        listing,
        listing_price=parsed.price,
        as_of=as_of_from_fetched_at(fetched_at),
    )
    flags["cpor_activation"] = activation

    # Snapshot policy: look up the previous successful observation BEFORE this one is
    # added (autoflush would otherwise let the query find this observation itself).
    fetch_ok = status == 200 and not fetch_flags.get("reason")
    prev_ok = None
    if fetch_ok and parsed.parse_status == "ok":
        prev_ok = previous_successful_observation(session, getattr(listing, "id", None))
    if not fetch_ok:
        snapshot_reason = "fetch_failed"
    elif parsed.parse_status != "ok":
        snapshot_reason = "parse_failed"
    elif prev_ok is None:
        snapshot_reason = "first_observation"
    elif extraction_unchanged(prev_ok, parsed=parsed, parser_version=PARSER_VERSION):
        snapshot_reason = None
    else:
        snapshot_reason = "changed"

    obs = ListingObservation(
        listing_id=listing.id,
        fetched_at=fetched_at,
        http_status=status,
        raw_snapshot=blob,
        parser_version=PARSER_VERSION,
        extracted_price=parsed.price,
        extracted_availability=parsed.availability,
        extracted_promo_badge=parsed.promo_badge,
        parse_status=parsed.parse_status,
        parse_flags=flags,
    )
    session.add(obs)
    if fetch_ok and parsed.parse_status == "ok":
        if adapter.READS_STORED_URL:
            _write_back_verified_url(session, listing, url=None, verified_at=fetched_at)
        else:
            if resolved_url:
                _write_back_verified_url(session, listing, url=resolved_url, verified_at=fetched_at)
                if listing.url == resolved_url and fetch_flags.get("resolved_page_id"):
                    listing.meta_json = {**_listing_meta(listing), "page_id": fetch_flags["resolved_page_id"],
                                         "page_id_destination": resolution_destination(listing)}
    link_dead = adapter.link_dead(fetch_flags, status)
    prev_status = (getattr(listing, "status", None) or "").strip().lower()
    new_status: str | None = None
    reason: str | None = None
    dead = bool(link_dead and parsed.parse_status != "ok")
    if dead:
        new_status, reason = "dead_link", "dead_link"
    elif parsed.availability and "out" in parsed.availability.lower():
        new_status, reason = "out_of_stock", "out_of_stock"
    elif parsed.parse_status == "ok" and prev_status == "out_of_stock" and _seen_in_stock(parsed.availability):
        new_status, reason = "active", "restocked"
    elif parsed.parse_status == "ok" and prev_status == "dead_link":
        new_status, reason = "active", "link_recovered"
    transitioned = False
    if new_status is not None:
        if new_status != prev_status:
            transitioned = True
            obs.parse_flags = {
                **flags,
                "status_transition": {"from": prev_status or None, "to": new_status, "reason": reason},
            }
        set_listing_status(session, listing, status=new_status, observed_at=fetched_at)

    # A status transition keeps the page even when the extracted fields match (e.g. a
    # dead link that recovers with the same price): it is the evidence for the change.
    if snapshot_reason is None and transitioned:
        snapshot_reason = "status_transition"
    obs_flags = dict(obs.parse_flags or {})
    if fetch_ok and parsed.parse_status == "ok" and parsed.price is not None and marker is not None:
        obs_flags["activation_marker"] = marker
        mark_observed(listing, marker)
    if snapshot_reason is None:
        obs.raw_snapshot = None
        obs_flags["snapshot_skipped"] = SNAPSHOT_SKIPPED_UNCHANGED
        obs_flags["unchanged_since_observation_id"] = getattr(prev_ok, "id", None)
    else:
        obs_flags["snapshot_stored"] = snapshot_reason
    obs.parse_flags = obs_flags

    # Consecutive dead results drive the dead-link back-off (should_backoff_dead_link).
    meta = _listing_meta(listing)
    if dead:
        meta["consecutive_failures"] = listing_consecutive_failures(listing) + 1
        meta["last_failure_at"] = fetched_at.isoformat()
        listing.meta_json = meta
    elif parsed.parse_status == "ok" and ("consecutive_failures" in meta or "last_failure_at" in meta):
        meta.pop("consecutive_failures", None)
        meta.pop("last_failure_at", None)
        listing.meta_json = meta
    session.flush()
    _attach_offers(session, obs, listing, site, parsed, fetched_at)
    from app.services.listing_capture.links import note_fetch

    note_fetch(session, listing, site, fetch_flags=fetch_flags, body=body)
    session.flush()
    return obs


def reparse_observation(
    session: Session,
    observation: ListingObservation,
    *,
    site: SiteConfig | None = None,
) -> ListingObservation:
    """Re-run the site's parser on the stored snapshot — no re-fetch. Re-evaluate CPOR activation.

    ``site`` defaults to the observation's listing's site. A site without a reader is
    re-parsed with the generic page parser.

    An observation without a payload (stored unchanged, or cleared after 90 days) is
    skipped: it is returned as it is, so its extracted fields are never overwritten by a
    parse of nothing.
    """
    if not getattr(observation, "raw_snapshot", None):
        flags = observation.parse_flags if isinstance(getattr(observation, "parse_flags", None), dict) else {}
        _log.info(
            "listing capture: reparse skipped for observation %s (no stored snapshot: %s)",
            getattr(observation, "id", None),
            flags.get("snapshot_skipped") or ("cleared" if flags.get("snapshot_cleared") else "none"),
        )
        return observation
    text = decompress_snapshot(observation.raw_snapshot)
    listing_id = getattr(observation, "listing_id", None)
    listing = session.get(CustomerListing, listing_id) if listing_id is not None else None
    if site is None and isinstance(listing, CustomerListing):
        site = site_for_listing(session, listing)
    module = adapter_module(site.adapter_key) if site is not None else None
    preferred_sku = getattr(listing, "external_id", None)
    if module is not None:
        reader_site = site.for_customer(getattr(listing, "customer_id", None))
        parsed = module.parse(
            text, site=reader_site, preferred_sku=preferred_sku, parser_version=PARSER_VERSION
        )
    else:
        parsed = parse_snapshot_text(text, marketplace=(getattr(listing, "marketplace", None) or ""))
    flags = {**(parsed.flags or {}), "reparsed": True}
    if listing is not None:
        from app.services.listing_capture.cpor_activation import (
            as_of_from_fetched_at,
            evaluate_cpor_activation,
        )

        flags["cpor_activation"] = evaluate_cpor_activation(
            session,
            listing,
            listing_price=parsed.price,
            as_of=as_of_from_fetched_at(getattr(observation, "fetched_at", None)),
        )
    product_view = None
    if listing is not None and listing.product_id is not None:
        dim = session.get(DimProduct, int(listing.product_id))
        if dim is not None:
            product_view = {
                "model_name": dim.model_name,
                "marketing_name": dim.marketing_name,
                "sales_model_name": dim.sales_model_name,
            }
    from app.services.listing_capture.quality import evaluate_quality

    flags["quality"] = evaluate_quality(
        text,
        site=site,
        marketplace=getattr(listing, "marketplace", None) or "",
        customer_id=getattr(listing, "customer_id", None),
        product=product_view,
        price=float(parsed.price) if parsed.price is not None else None,
        availability=parsed.availability,
        parse_status=parsed.parse_status,
    )
    observation.parser_version = PARSER_VERSION
    observation.extracted_price = parsed.price
    observation.extracted_availability = parsed.availability
    observation.extracted_promo_badge = parsed.promo_badge
    observation.parse_status = parsed.parse_status
    observation.parse_flags = flags
    session.add(observation)
    return observation


def scheduler_should_run(session: Session, *, schedule_enabled: bool | None = None) -> dict[str, Any]:
    """Beat gate: no-op unless enabled AND at least one listing exists."""
    enabled = _listing_capture_schedule_enabled_from_env() if schedule_enabled is None else schedule_enabled
    n = session.scalar(select(func.count()).select_from(CustomerListing)) or 0
    run = bool(enabled and int(n) > 0)
    return {"enabled": enabled, "listing_count": int(n), "should_run": run}


def product_labels(session: Session, product_ids: list[int | None]) -> dict[int, tuple[str | None, str | None]]:
    wanted = {int(i) for i in product_ids if i is not None}
    if not wanted:
        return {}
    rows = list(session.scalars(select(DimProduct).where(DimProduct.id.in_(wanted))).all())
    return {int(p.id): (p.sku, p.name) for p in rows}


def listing_to_dict(
    row: CustomerListing,
    *,
    products: dict[int, tuple[str | None, str | None]] | None = None,
    last_ok_fetch: dict[int, datetime] | None = None,
    site: SiteConfig | None = None,
) -> dict[str, Any]:
    sku: str | None = None
    name: str | None = None
    if row.product_id is not None and products:
        sku, name = products.get(int(row.product_id), (None, None))
    meta = row.meta_json if isinstance(getattr(row, "meta_json", None), dict) else {}
    return {
        "site_name": site.display_name if site is not None else None,
        "site_configured": configured_adapter(site) is not None,
        "id": row.id,
        "customer_id": row.customer_id,
        "product_id": row.product_id,
        "product_sku": sku,
        "product_name": name,
        "url": row.url,
        "marketplace": row.marketplace,
        "status": row.status,
        "source": row.source,
        "registered_by": row.registered_by,
        "registered_at": row.registered_at.isoformat() if row.registered_at else None,
        "status_observed_at": row.status_observed_at.isoformat() if row.status_observed_at else None,
        "external_id": row.external_id,
        "notes": row.notes,
        "url_verified_at": listing_url_verified_at(
            row,
            last_ok_fetch_at=(last_ok_fetch or {}).get(int(row.id)) if row.id is not None else None,
            site=site,
        ),
        "original_url": meta.get("original_url"),
    }


def observation_to_dict(obs: ListingObservation, listing: CustomerListing | None = None) -> dict[str, Any]:
    flags = obs.parse_flags if isinstance(obs.parse_flags, dict) else {}
    activation = flags.get("cpor_activation") if isinstance(flags.get("cpor_activation"), dict) else {}
    return {
        "id": obs.id,
        "listing_id": obs.listing_id,
        "fetched_at": obs.fetched_at.isoformat() if obs.fetched_at else None,
        "http_status": obs.http_status,
        "parse_status": obs.parse_status,
        "extracted_price": float(obs.extracted_price) if obs.extracted_price is not None else None,
        "shoppers_price": float(obs.extracted_price) if obs.extracted_price is not None else None,
        "buy_box_seller": getattr(obs, "buy_box_seller", None),
        "buy_box_own": getattr(obs, "buy_box_own", None),
        "buy_box_label": seller_role_label(getattr(obs, "buy_box_own", None)),
        "offer_count": getattr(obs, "offer_count", None),
        "extracted_availability": obs.extracted_availability,
        "extracted_promo_badge": obs.extracted_promo_badge,
        "parser_version": obs.parser_version,
        "cpor_activation_status": activation.get("status"),
        "cpor_activation_message": activation.get("message"),
        "cpor_case_id": activation.get("case_id"),
        "cpor_case_price": activation.get("case_price"),
        "marketplace": listing.marketplace if listing else None,
        "listing_url": listing.url if listing else None,
        "external_id": listing.external_id if listing else None,
        "product_id": listing.product_id if listing else None,
        "customer_id": listing.customer_id if listing else None,
    }


def list_recent_observations(
    session: Session,
    *,
    marketplace: str | None = None,
    limit: int = 100,
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    """Latest observations (newest first), optionally filtered by marketplace."""
    stmt = (
        select(ListingObservation, CustomerListing)
        .join(CustomerListing, CustomerListing.id == ListingObservation.listing_id)
        .order_by(ListingObservation.fetched_at.desc(), ListingObservation.id.desc())
        .limit(int(limit))
    )
    if marketplace:
        stmt = stmt.where(CustomerListing.marketplace == marketplace.strip().lower())
    if tenant_id is not None:
        stmt = stmt.where(*listing_scope_conditions(tenant_id))
    rows = list(session.execute(stmt).all())
    return [observation_to_dict(obs, listing) for obs, listing in rows]


# Statuses the poller checks (N-0085 design "Registry"). dead_link listings are retried
# until the back-off (3 consecutive dead results, then 24 h) holds them to once a day.
POLLED_LISTING_STATUSES: tuple[str, ...] = ("active", "out_of_stock", "dead_link")


def _interleave_by_marketplace(listings: list[CustomerListing]) -> list[CustomerListing]:
    """Round-robin across marketplaces, keeping each marketplace's oldest-due order."""
    lanes: dict[str, list[CustomerListing]] = {}
    for listing in listings:
        lanes.setdefault((listing.marketplace or "").strip().lower(), []).append(listing)
    out: list[CustomerListing] = []
    depth = max((len(v) for v in lanes.values()), default=0)
    for i in range(depth):
        for lane in lanes.values():
            if i < len(lane):
                out.append(lane[i])
    return out


def poll_active_listings(
    session: Session,
    *,
    marketplaces: list[str] | None = None,
    http_get=None,
    limit: int | None = None,
    time_limit_seconds: float | None = None,
    pause_store=None,
    clock=None,
    sleep=None,
    now: datetime | None = None,
    exclude_ids: list[int] | None = None,
    log_result: bool = True,
    site_for=None,
    listing_ids: list[int] | None = None,
    tenant_id: str | None = None,
    customer_id: int | None = None,
    site_key: str | None = None,
) -> dict[str, Any]:
    """Synchronous poll — used by API + Celery task.

    - Checks ``active``, ``out_of_stock`` and ``dead_link`` listings (dead links in
      back-off are skipped without writing a row).
    - Oldest-due first (oldest last real observation, never-checked first), then
      round-robin across marketplaces.
    - Spacing is per site (``listing_site.rate_limit_seconds``, default 5 s; time since that
      site's previous request).
    - A listing whose site has no configured page reader is skipped without a request or a
      row (``skipped_not_configured``).
    - A 403/429 from a site pauses that site (``site_pause``): no more requests to it
      this run, and later runs skip it until the pause ends.
    - Stops starting new fetches after ``time_limit_seconds`` (default 10 min).
    - Stock scope (tenant setting ``listing_scope.settings``): historical products are not
      polled and recently-gone products only every ``recent_interval_days``. ``listing_ids``
      (fetch now) polls exactly those listings and ignores the scope.
    """
    import logging
    import time

    from app.services.listing_capture import site_pause
    from app.services.listing_capture.listing_transport import ListingTransport, is_live_http_get, site_http_get
    from app.services.listing_capture.observation import (
        DEFAULT_RATE_LIMIT_SECONDS,
        POLL_RUN_TIME_LIMIT_SECONDS,
        SITE_PAUSE_HTTP_STATUSES,
        default_http_get,
    )
    from app.services.listing_capture.site_fetch import FetchPolicy

    log = logging.getLogger(__name__)
    live = is_live_http_get(http_get)
    getter = http_get or default_http_get
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    store = pause_store if pause_store is not None else site_pause.default_site_pause_store()
    run_now = now or _now()
    limit_s = POLL_RUN_TIME_LIMIT_SECONDS if time_limit_seconds is None else float(time_limit_seconds)
    transport = None
    if live:
        transport = ListingTransport(
            policy=FetchPolicy(
                store=store,
                clock=clock,
                sleep=sleep,
                now=_now,
                time_limit_seconds=limit_s,
            )
        )

    last_seen = (
        select(func.max(ListingObservation.fetched_at))
        .where(
            ListingObservation.listing_id == CustomerListing.id,
            ListingObservation.parse_status != "skipped",
        )
        .correlate(CustomerListing)
        .scalar_subquery()
    )
    stmt = (
        select(CustomerListing)
        .where(CustomerListing.status.in_(POLLED_LISTING_STATUSES))
        .order_by(last_seen.asc().nulls_first(), CustomerListing.id)
    )
    if marketplaces:
        want = {m.strip().lower() for m in marketplaces if m and m.strip()}
        if want:
            stmt = stmt.where(CustomerListing.marketplace.in_(want))
    if exclude_ids:
        stmt = stmt.where(CustomerListing.id.notin_([int(i) for i in exclude_ids]))
    if listing_ids is not None:
        stmt = stmt.where(CustomerListing.id.in_([int(i) for i in listing_ids]))
    scoped = tenant_id is not None or customer_id is not None or site_key is not None
    if scoped:
        tenant = str(tenant_id or "").strip()
        site = str(site_key or "").strip().lower()
        if not tenant or customer_id is None or not site:
            return {
                "polled": 0,
                "failed": 0,
                "listing_count": 0,
                "skipped_backoff": 0,
                "skipped_paused": 0,
                "skipped_not_configured": 0,
                "skipped_scope": {"recent": 0, "historical": 0},
                "not_configured_sites": [],
                "paused_sites": {},
                "stopped_reason": "incomplete_scope",
                "duration_seconds": 0,
                "considered_ids": [],
                "outcomes": {},
                "requested_ids": [int(i) for i in (listing_ids or [])],
            }
        stmt = (
            stmt.join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
            .join(DimProduct, DimProduct.id == CustomerListing.product_id)
            .where(
                DimCustomer.tenant_id == tenant,
                DimCustomer.merged_into_customer_id.is_(None),
                DimProduct.tenant_id == tenant,
                CustomerListing.customer_id == int(customer_id),
                func.lower(func.trim(CustomerListing.marketplace)) == site,
                CustomerListing.product_id.is_not(None),
                CustomerListing.url.is_not(None),
                CustomerListing.url != "",
            )
        )
    due = list(session.scalars(stmt).all())
    scope_skipped = {"recent": 0, "historical": 0}
    if listing_ids is None and due:
        from app.services.listing_capture.stock_scope import scope_due_listings

        seen_rows = session.execute(
            select(ListingObservation.listing_id, func.max(ListingObservation.fetched_at))
            .where(
                ListingObservation.listing_id.in_([int(l.id) for l in due]),
                ListingObservation.parse_status != "skipped",
            )
            .group_by(ListingObservation.listing_id)
        ).all()
        due, scope_skipped = scope_due_listings(
            session, due, now=run_now, last_seen={int(i): t for i, t in seen_rows}
        )
    tenant_for = None
    if site_for is None:
        from app.services.listing_capture.sites import SiteResolver

        resolver = SiteResolver.load(session, due)
        site_for, tenant_for = resolver.site_for, resolver.tenant_for
    # A site without a configured reader is not fetched; its listings never take a batch slot.
    sites: dict[int, SiteConfig] = {}
    skipped_not_configured: dict[str, int] = {}
    not_configured: dict[tuple[str | None, str], dict[str, Any]] = {}
    configured: list[CustomerListing] = []
    for listing in due:
        site = site_for(listing)
        if configured_adapter(site) is None:
            key = (listing.marketplace or "").strip().lower()
            skipped_not_configured[key] = skipped_not_configured.get(key, 0) + 1
            if site is not None:
                tenant = site.tenant_id
            else:
                tenant = tenant_for(listing) if tenant_for else None
            entry = not_configured.setdefault(
                (tenant, key),
                {
                    "site_key": key,
                    "tenant_id": tenant,
                    "listings": 0,
                    "missing": not_configured_reason(site),
                },
            )
            entry["listings"] += 1
            continue
        sites[id(listing)] = site
        configured.append(listing)
    listings = _interleave_by_marketplace(configured)
    if limit is not None:
        listings = listings[: int(limit)]

    started = clock()
    polled = 0
    failed = 0
    skipped_backoff = 0
    skipped_paused: dict[str, int] = {}
    paused_sites: dict[str, dict[str, Any]] = {}
    stopped_reason: str | None = None
    last_fetch_at: dict[str, float] = {}
    pause_checked: set[str] = set()
    had_pause_record: set[str] = set()
    considered_ids: list[int] = []
    traversed_ids: list[int] = []
    outcomes: dict[str, str] = {}
    observed_markers: dict[str, str] = {}
    requested_ids = [int(item.id) for item in listings]
    if listing_ids is not None:
        requested_ids = [int(item) for item in listing_ids]
    if scoped:
        eligible_ids = {int(item.id) for item in due}
        for item in requested_ids:
            if item not in eligible_ids:
                outcomes[str(item)] = "ineligible"
    for listing in due:
        if configured_adapter(site_for(listing) if site_for else None) is None:
            outcomes[str(int(listing.id))] = "skipped"

    for listing in listings:
        if clock() - started >= limit_s:
            stopped_reason = "time_limit"
            break
        mkt = (listing.marketplace or "").strip().lower()
        site = sites[id(listing)]
        if mkt not in pause_checked:
            pause_checked.add(mkt)
            until = site_pause.paused_until(store, mkt, now=run_now)
            if until is not None:
                paused_sites[mkt] = {"until": until.isoformat(), "paused_this_run": False}
            elif site_pause.has_pause_record(store, mkt):
                had_pause_record.add(mkt)
        if mkt in paused_sites:
            skipped_paused[mkt] = skipped_paused.get(mkt, 0) + 1
            outcomes[str(int(listing.id))] = "skipped"
            traversed_ids.append(int(listing.id))
            continue
        if listing_in_dead_link_backoff(listing, now=run_now):
            skipped_backoff += 1
            outcomes[str(int(listing.id))] = "skipped"
            traversed_ids.append(int(listing.id))
            continue
        considered_ids.append(int(listing.id))

        spacing = float(
            site.rate_limit_seconds if site.rate_limit_seconds is not None else DEFAULT_RATE_LIMIT_SECONDS
        )
        # Live fetches space every hop on the site gate. Injected test getters keep
        # the listing-level wait so existing spacing proofs stay on that path.
        if not live and mkt in last_fetch_at and spacing > 0:
            wait = spacing - (clock() - last_fetch_at[mkt])
            if wait > 0:
                if clock() - started + wait >= limit_s:
                    stopped_reason = "time_limit"
                    considered_ids.pop()
                    break
                sleep(wait)

        traversed_ids.append(int(listing.id))
        refused: list[int] = []
        listing_get = (
            site_http_get(transport, site, listing_url=getattr(listing, "url", None))
            if live and transport is not None
            else getter
        )

        def guarded_get(url: str, headers=None, _refused: list[int] = refused, _get=listing_get) -> tuple[int, str]:
            # After a refusal, send nothing more to this site (one check can make 2-3 calls).
            if _refused:
                return _refused[0], ""
            status, body = _get(url, headers=headers) if headers else _get(url)
            _copy_fetch_meta(guarded_get, _get)
            if status in SITE_PAUSE_HTTP_STATUSES:
                # A refusal page is not a product page: never parse a price from it.
                _refused.append(int(status))
                return status, ""
            return status, body

        obs = None
        try:
            # Back-off was decided above (consecutive_dead=0 stops a second, clock-skewed check).
            obs = record_observation(session, listing, http_get=guarded_get, consecutive_dead=0, site=site)
            flags = obs.parse_flags if isinstance(getattr(obs, "parse_flags", None), dict) else {}
            if refused or getattr(obs, "http_status", None) in SITE_PAUSE_HTTP_STATUSES:
                outcomes[str(int(listing.id))] = "refused"
                failed += 1
            elif str(getattr(obs, "parse_status", "") or "") == "skipped":
                outcomes[str(int(listing.id))] = "skipped"
            elif (
                str(getattr(obs, "parse_status", "") or "") == "ok"
                and getattr(obs, "extracted_price", None) is not None
                and getattr(obs, "http_status", None) == 200
                and not flags.get("fetch_reason")
                and flags.get("snapshot_stored") != "fetch_failed"
            ):
                outcomes[str(int(listing.id))] = (
                    "unchanged" if flags.get("snapshot_skipped") == "unchanged" else "observed"
                )
                if isinstance(flags.get("activation_marker"), str):
                    observed_markers[str(int(listing.id))] = flags["activation_marker"]
                polled += 1
            else:
                outcomes[str(int(listing.id))] = "error"
                failed += 1
        except Exception:  # noqa: BLE001
            failed += 1
            outcomes[str(int(listing.id))] = "error"
            log.warning("listing capture: listing %s poll failed", getattr(listing, "id", None), exc_info=True)
        last_fetch_at[mkt] = clock()

        if refused:
            existing_until = site_pause.paused_until(store, mkt, now=_now())
            if existing_until is None:
                record = site_pause.pause_site(store, mkt, http_status=refused[0], now=_now())
            else:
                record = store.get(mkt) or {
                    "marketplace": mkt,
                    "http_status": refused[0],
                    "until": existing_until.isoformat(),
                }
            paused_sites[mkt] = {**record, "paused_this_run": True}
            if obs is not None:
                flags = obs.parse_flags if isinstance(getattr(obs, "parse_flags", None), dict) else {}
                obs.parse_flags = {**flags, "site_paused": record}
        elif mkt in had_pause_record and obs is not None and getattr(obs, "http_status", None) == 200:
            site_pause.clear_site_pause(store, mkt)
            had_pause_record.discard(mkt)

    session.flush()
    result = {
        "polled": polled,
        "failed": failed,
        "listing_count": len(listings),
        "skipped_backoff": skipped_backoff,
        "skipped_paused": skipped_paused,
        "skipped_not_configured": skipped_not_configured,
        "skipped_scope": scope_skipped,
        "not_configured_sites": sorted(
            not_configured.values(), key=lambda e: (str(e["tenant_id"] or ""), e["site_key"])
        ),
        "paused_sites": paused_sites,
        "stopped_reason": stopped_reason,
        "duration_seconds": round(clock() - started, 3),
        "considered_ids": considered_ids,
        "traversed_ids": traversed_ids,
        "outcomes": outcomes,
        "observed_markers": observed_markers,
        "requested_ids": requested_ids,
    }
    for item in requested_ids:
        outcomes.setdefault(str(int(item)), "unvisited")
    if log_result:
        log.info("listing capture poll: %s", {k: v for k, v in result.items() if k != "considered_ids"})
        warn_not_configured_sites(result, log)
    return result


def not_configured_reason(site: SiteConfig | None) -> list[str]:
    """Why a site has no reader: the empty required columns, ``is_active``, or ``site`` (no row)."""
    if site is not None and not site.is_active:
        return ["is_active"]
    return missing_fields(site)


def warn_not_configured_sites(record: dict[str, Any], log=None) -> None:
    """One WARNING per site whose due listings were not polled because it has no reader."""
    log = log or _log
    for entry in record.get("not_configured_sites") or []:
        log.warning(
            "listing capture: site %s (tenant %s): %s listings not polled - "
            "no reader configured (missing: %s)",
            entry.get("site_key"),
            entry.get("tenant_id") or "unknown",
            entry.get("listings"),
            ", ".join(entry.get("missing") or []) or "unknown",
        )


# One Celery task handles about this many listings, then yields so an import
# queued behind it can start. The next batch is a new task on the same run.
LISTING_POLL_BATCH_SIZE = 5


def fresh_listing_poll_run() -> dict[str, Any]:
    return {
        "polled": 0,
        "failed": 0,
        "listing_count": 0,
        "skipped_backoff": 0,
        "skipped_paused": {},
        "skipped_not_configured": {},
        "not_configured_sites": [],
        "paused_sites": {},
        "stopped_reason": None,
        "duration_seconds": 0.0,
        "visited_ids": [],
    }


def merge_listing_poll_batch(run: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    """Add one batch onto the single run record. Duration and skip counts sum."""
    skipped_paused = dict(run.get("skipped_paused") or {})
    for mkt, count in (batch.get("skipped_paused") or {}).items():
        skipped_paused[mkt] = int(skipped_paused.get(mkt, 0)) + int(count)
    # Every batch sees the same unconfigured listings (they are never visited): keep the latest count.
    skipped_not_configured = dict(batch.get("skipped_not_configured") or run.get("skipped_not_configured") or {})
    not_configured_sites = list(
        batch.get("not_configured_sites") or run.get("not_configured_sites") or []
    )
    paused_sites = dict(run.get("paused_sites") or {})
    for mkt, record in (batch.get("paused_sites") or {}).items():
        paused_sites.setdefault(mkt, record)
    visited = [int(i) for i in (run.get("visited_ids") or [])]
    visited.extend(
        int(i)
        for i in (batch.get("traversed_ids") or batch.get("considered_ids") or [])
    )
    stopped = batch.get("stopped_reason") or run.get("stopped_reason")
    return {
        "polled": int(run.get("polled") or 0) + int(batch.get("polled") or 0),
        "failed": int(run.get("failed") or 0) + int(batch.get("failed") or 0),
        "listing_count": int(run.get("listing_count") or 0) + int(batch.get("listing_count") or 0),
        "skipped_backoff": int(run.get("skipped_backoff") or 0) + int(batch.get("skipped_backoff") or 0),
        "skipped_paused": skipped_paused,
        "skipped_not_configured": skipped_not_configured,
        "not_configured_sites": not_configured_sites,
        "paused_sites": paused_sites,
        "stopped_reason": stopped,
        "duration_seconds": round(
            float(run.get("duration_seconds") or 0) + float(batch.get("duration_seconds") or 0),
            3,
        ),
        "visited_ids": visited,
    }


def listing_poll_run_record(run: dict[str, Any]) -> dict[str, Any]:
    """Backoff, pause, stopped_reason and duration for the whole run. No batch cursor."""
    return {k: v for k, v in run.items() if k != "visited_ids"}


def finish_listing_poll_run(run: dict[str, Any], log=None, *, run_store=None) -> dict[str, Any]:
    """Log the run record once, warn per site not polled for want of a reader, and keep it
    as the latest poll run (read by capture health)."""
    from app.services.listing_capture.site_pause import RUN_POLL, save_run_state

    log = log or _log
    record = listing_poll_run_record(run)
    log.info("listing capture poll: %s", record)
    warn_not_configured_sites(record, log)
    save_run_state(RUN_POLL, {**record, "finished_at": _now().isoformat()}, store=run_store)
    return record


def more_due_listings(session: Session, visited_ids: list[int]) -> bool:
    stmt = select(CustomerListing.id).where(CustomerListing.status.in_(POLLED_LISTING_STATUSES)).limit(1)
    if visited_ids:
        stmt = stmt.where(CustomerListing.id.notin_([int(i) for i in visited_ids]))
    return session.scalar(stmt) is not None
