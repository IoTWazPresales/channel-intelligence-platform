"""Changed HTML destinations stay on the existing listing. cip_test rollback only."""

from __future__ import annotations

import json
import uuid
from collections import OrderedDict

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_link import LINK_CONFIRMED, LINK_REJECTED, QUEUE_OPEN, ListingLink, ListingLinkQueue
from app.models.listing_site import ListingSite
from app.services.listing_capture.activation import activation_marker, pending_activations, stamp_activation
from app.services.listing_capture.discovery import (
    _SITEMAP_PAGE_CACHE,
    _find_and_propose,
    _propose_cached_pages_for_other_products,
)
from app.services.listing_capture.links import decide_queue, queue_case, remember_link
from app.services.listing_capture.registry import record_observation
from app.services.listing_capture.sites import site_config_from_row

HOST = "https://shop-a.example.test"
GTIN = "4711387767535"
OLD = f"{HOST}/p/{GTIN}"
NEW = f"{HOST}/p/widget-{GTIN}"
OTHER = f"{HOST}/p/other-{GTIN}"


@pytest.fixture()
def db_session():
    from app.core.config import get_settings

    get_settings.cache_clear()
    eng = create_engine(get_settings().database_url_sync.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        conn = eng.connect()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"no database: {type(exc).__name__}")
    db = conn.execute(text("select current_database()")).scalar_one()
    if db != "cip_test":
        conn.close()
        eng.dispose()
        pytest.skip(f"runs on cip_test only (current_database()={db})")
    conn.rollback()
    tx = conn.begin()
    session = Session(bind=conn)
    try:
        yield session
    finally:
        session.close()
        tx.rollback()
        conn.close()
        eng.dispose()


def _page(gtin: str | None = GTIN, price: str | None = "1099.00", model: str | None = None) -> str:
    payload: dict = {"@type": "Product"}
    if gtin:
        payload["gtin13"] = gtin
    if model:
        payload["model"] = model
    if price is not None:
        payload["offers"] = {
            "priceCurrency": "ZAR",
            "price": price,
            "availability": "https://schema.org/InStock",
            "seller": {"name": "Shop A"},
        }
    return (
        '<script type="application/ld+json">'
        + json.dumps(payload)
        + "</script><p>In stock</p>"
    )


def _world(session: Session, *, status: str = "active", confirm: bool = True):
    tag = uuid.uuid4().hex[:8]
    tenant = f"t-dest-{tag}"
    customer = DimCustomer(
        code=f"C-{tag}", name=f"Customer {tag}", customer_status="active", is_key_account=False, tenant_id=tenant
    )
    product = DimProduct(
        tenant_id=tenant, sku=f"SKU-{tag}", name=f"Glide {tag}", ean=GTIN, model_name="GLIDE14", is_active=True
    )
    session.add_all([customer, product])
    session.flush()
    site = ListingSite(
        tenant_id=tenant,
        site_key="shop-a",
        display_name="Shop A",
        adapter_key="html_page",
        product_url_pattern=f"{HOST}/p/{{page_id}}",
        search_url_pattern=f"{HOST}/search?q={{query}}",
        first_party_seller="Shop A",
        rate_limit_seconds=0,
    )
    session.add(site)
    session.flush()
    listing = CustomerListing(
        customer_id=int(customer.id),
        product_id=int(product.id),
        url=OLD,
        marketplace="shop-a",
        status=status,
        source="manual",
        external_id="1",
    )
    session.add(listing)
    session.flush()
    config = site_config_from_row(site)
    if confirm:
        remember_link(
            session,
            site=config,
            product_id=int(product.id),
            url=OLD,
            status=LINK_CONFIRMED,
            evidence={"steward": True},
            actor="steward",
        )
        session.flush()
    return site, product, listing, config, customer


class _Hop:
    def __init__(self, pages: dict[str, tuple], *, final_url: str, permanent: bool, redirected: bool = True):
        self.pages = pages
        self.last_final_url = final_url
        self.last_permanent_redirect = permanent
        self.last_redirected = redirected
        self.last_refused = None
        self.calls: list[str] = []

    def __call__(self, url: str, headers=None):
        self.calls.append(url)
        return self.pages.get(url, (404, ""))


def _open_queue(session: Session, product_id: int) -> ListingLinkQueue | None:
    row = session.scalars(
        select(ListingLinkQueue).where(
            ListingLinkQueue.product_id == int(product_id),
            ListingLinkQueue.status == QUEUE_OPEN,
        )
    ).first()
    return row if isinstance(row, ListingLinkQueue) else None


def test_permanent_redirect_queues_confirmed_replacement_without_rewriting(db_session: Session) -> None:
    site, product, listing, config, _customer = _world(db_session)
    listing_id = int(listing.id)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.id == listing_id
    assert listing.url == OLD
    assert obs.parse_status != "ok"
    assert obs.extracted_price is None
    assert (listing.meta_json or {}).get("url_verified_at") is None
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    assert queued.listing_id == listing_id
    assert queued.reason == "changed_destination"
    assert queued.candidates[0]["url"] == NEW
    confirmed = db_session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product.id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    assert confirmed is not None and confirmed.url == OLD
    decide_queue(db_session, queued, action="confirm", url=NEW, actor="steward")
    db_session.refresh(listing)
    assert listing.id == listing_id
    assert listing.url == NEW
    assert (listing.meta_json or {}).get("original_url") == OLD
    confirmed = db_session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product.id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    assert confirmed is not None and confirmed.url == NEW
    assert db_session.scalar(select(func.count()).select_from(CustomerListing).where(CustomerListing.customer_id == listing.customer_id)) == 1


def test_repeat_redirect_does_not_open_a_second_case(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    record_observation(db_session, listing, http_get=hop, site=config)
    record_observation(db_session, listing, http_get=hop, site=config)
    rows = list(
        db_session.scalars(
            select(ListingLinkQueue).where(
                ListingLinkQueue.product_id == int(product.id),
                ListingLinkQueue.status == QUEUE_OPEN,
            )
        ).all()
    )
    assert len(rows) == 1


def test_conflicting_identity_is_not_queued_or_credited(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    hop = _Hop({OLD: (200, _page(gtin="4006381333931", model="GLIDE14"))}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert _open_queue(db_session, int(product.id)) is None
    confirmed = db_session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product.id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    assert confirmed is not None and confirmed.url == OLD


def test_rejected_replacement_is_not_queued(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    remember_link(
        db_session,
        site=config,
        product_id=int(product.id),
        url=NEW,
        status=LINK_REJECTED,
        evidence={"steward": True},
        actor="steward",
    )
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert _open_queue(db_session, int(product.id)) is None


def test_temporary_redirect_does_not_rewrite_or_queue(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=False)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert _open_queue(db_session, int(product.id)) is None


def test_concurrent_steward_url_edit_skips_the_stale_fetch(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)

    def hop(url: str, headers=None):
        listing.url = OTHER
        db_session.add(listing)
        db_session.flush()
        hop.last_final_url = NEW
        hop.last_redirected = True
        hop.last_permanent_redirect = True
        return 200, _page()

    hop.last_final_url = OLD
    hop.last_redirected = False
    hop.last_permanent_redirect = False
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert obs.parse_status == "skipped"
    assert listing.url == OTHER
    assert _open_queue(db_session, int(product.id)) is None


def test_dead_listing_rediscovery_queues_existing_listing(db_session: Session) -> None:
    site, product, listing, config, customer = _world(db_session, status="dead_link")
    listing_id = int(listing.id)

    def http_get(url: str, headers=None):
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        if "sitemap" in url:
            return 200, f"<urlset><url><loc>{NEW}</loc></url></urlset>"
        if url == OLD:
            return 404, ""
        if url == NEW:
            return 200, _page()
        if "/search" in url:
            return 200, ""
        return 404, ""

    outcome = _find_and_propose(
        db_session,
        customer=customer,
        product=product,
        row=site,
        seed={},
        http_get=http_get,
        apply=True,
        recover_listing=listing,
    )
    db_session.refresh(listing)
    assert outcome["created"] is False
    assert listing.id == listing_id
    assert listing.url == OLD
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    assert queued.listing_id == listing_id
    assert queued.reason == "changed_destination"
    assert queued.candidates[0]["url"] == NEW
    assert queued.evidence.get("confirmed_url") == OLD
    assert db_session.scalar(
        select(func.count()).select_from(CustomerListing).where(CustomerListing.customer_id == listing.customer_id)
    ) == 1
    again = _find_and_propose(
        db_session,
        customer=customer,
        product=product,
        row=site,
        seed={},
        http_get=http_get,
        apply=True,
        recover_listing=listing,
    )
    rows = list(
        db_session.scalars(
            select(ListingLinkQueue).where(
                ListingLinkQueue.product_id == int(product.id),
                ListingLinkQueue.status == QUEUE_OPEN,
            )
        ).all()
    )
    assert again["created"] is False
    assert len(rows) == 1


def test_conflicting_barcode_and_matching_model_do_not_auto_replace(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session, confirm=False)
    hop = _Hop({OLD: (200, _page(gtin="4006381333931", model="GLIDE14"))}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert obs.parse_status != "ok"
    assert _open_queue(db_session, int(product.id)) is None
    assert activation_marker(listing) is None


def test_ambiguous_model_does_not_credit_or_replace(db_session: Session) -> None:
    site, product, listing, config, _customer = _world(db_session, confirm=False)
    twin = DimProduct(
        tenant_id=product.tenant_id, sku=f"{product.sku}-twin", name="Twin", model_name="GLIDE14", is_active=True
    )
    db_session.add(twin)
    db_session.flush()
    hop = _Hop({OLD: (200, _page(gtin=None, model="GLIDE14"))}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert _open_queue(db_session, int(product.id)) is None


def test_exact_barcode_without_confirmed_link_auto_replaces_and_observes(db_session: Session) -> None:
    site, product, listing, config, _customer = _world(db_session, confirm=False)
    stamp_activation(listing, operation="seed")
    db_session.flush()
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    marker = activation_marker(listing)
    assert listing.url == NEW
    assert (listing.meta_json or {}).get("original_url") == OLD
    assert obs.parse_status == "ok"
    assert float(obs.extracted_price) == 1099.0
    assert marker is not None
    assert (obs.parse_flags or {}).get("activation_marker") == marker
    assert pending_activations(db_session, site.tenant_id) == []
    confirmed = db_session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product.id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    assert confirmed is not None and confirmed.url == NEW
    hop.last_final_url = NEW
    hop.last_redirected = False
    hop.last_permanent_redirect = False
    hop.pages[NEW] = (200, _page())
    again = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == NEW
    assert again.parse_status == "ok"
    assert float(again.extracted_price) == 1099.0


def test_auto_replace_without_prior_marker_records_new_activation(db_session: Session) -> None:
    site, _product, listing, config, _customer = _world(db_session, confirm=False)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    marker = activation_marker(listing)
    assert listing.url == NEW
    assert marker is not None
    assert (obs.parse_flags or {}).get("activation_marker") == marker
    assert pending_activations(db_session, site.tenant_id) == []


def test_failed_parse_does_not_auto_replace(db_session: Session) -> None:
    _site, _product, listing, config, _customer = _world(db_session, confirm=False)
    hop = _Hop({OLD: (200, _page(price=None))}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    db_session.refresh(listing)
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert (listing.meta_json or {}).get("original_url") is None


def _assert_open_ambiguous_survives_poll(db_session: Session, *, confirm: bool) -> None:
    site, product, listing, config, customer = _world(db_session, confirm=confirm)
    queue_case(
        db_session,
        site=config,
        product_id=int(product.id),
        customer_id=int(customer.id),
        listing_id=int(listing.id),
        reason="ambiguous",
        candidates=[{"url": OTHER}],
        evidence={"keep": True},
    )
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    assert queued.reason == "ambiguous"
    assert queued.candidates == [{"url": OTHER}]
    assert queued.evidence.get("keep") is True
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert (obs.parse_flags or {}).get("fetch_reason") == "review_pending"
    confirmed = db_session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product.id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    if confirm:
        assert confirmed is not None and confirmed.url == OLD
    else:
        assert confirmed is None


def test_open_ambiguous_case_is_not_replaced_by_poll(db_session: Session) -> None:
    _assert_open_ambiguous_survives_poll(db_session, confirm=True)


def test_open_ambiguous_case_without_confirmed_link_is_not_replaced_by_poll(db_session: Session) -> None:
    _assert_open_ambiguous_survives_poll(db_session, confirm=False)


def test_changed_redirect_during_review_keeps_the_queued_destination(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    record_observation(db_session, listing, http_get=hop, site=config)
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None and queued.candidates[0]["url"] == NEW
    hop.last_final_url = OTHER
    record_observation(db_session, listing, http_get=hop, site=config)
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    assert queued.reason == "changed_destination"
    assert queued.candidates[0]["url"] == NEW
    with pytest.raises(ValueError, match="reviewed destination changed"):
        decide_queue(db_session, queued, action="confirm", url=OTHER, actor="steward")
    db_session.refresh(listing)
    assert listing.url == OLD


def test_confirm_rejects_a_newer_confirmed_decision(db_session: Session) -> None:
    _site, product, listing, config, _customer = _world(db_session)
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    record_observation(db_session, listing, http_get=hop, site=config)
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    remember_link(
        db_session,
        site=config,
        product_id=int(product.id),
        url=OTHER,
        status=LINK_CONFIRMED,
        evidence={"steward": True},
        actor="steward",
    )
    db_session.flush()
    with pytest.raises(ValueError, match="confirmed decision changed since review"):
        decide_queue(db_session, queued, action="confirm", url=NEW, actor="steward")
    db_session.refresh(listing)
    assert listing.url == OLD


def _assert_shared_site_conflict(db_session: Session, *, confirm: bool) -> None:
    site, product, listing, config, customer = _world(db_session, confirm=confirm)
    other = DimCustomer(
        code=f"{customer.code}-b", name="Other", customer_status="active", is_key_account=False, tenant_id=customer.tenant_id
    )
    db_session.add(other)
    db_session.flush()
    other_listing = CustomerListing(
        customer_id=int(other.id),
        product_id=int(product.id),
        url=OTHER,
        marketplace="shop-a",
        status="active",
        source="manual",
        external_id="2",
    )
    db_session.add(other_listing)
    db_session.flush()
    assert queue_case(
        db_session,
        site=config,
        product_id=int(product.id),
        customer_id=int(other.id),
        listing_id=int(other_listing.id),
        reason="ambiguous",
        candidates=[{"url": OTHER}],
        evidence={"owner": "other"},
    ) == "saved"
    hop = _Hop({OLD: (200, _page())}, final_url=NEW, permanent=True)
    obs = record_observation(db_session, listing, http_get=hop, site=config)
    queued = _open_queue(db_session, int(product.id))
    assert queued is not None
    assert queued.customer_id == int(other.id)
    assert queued.reason == "ambiguous"
    assert listing.url == OLD
    assert obs.extracted_price is None
    assert (obs.parse_flags or {}).get("fetch_reason") == "shared_review_pending"


def test_shared_site_conflict_does_not_report_a_queued_replacement(db_session: Session) -> None:
    _assert_shared_site_conflict(db_session, confirm=True)


def test_shared_site_conflict_without_confirmed_link_does_not_auto_replace(db_session: Session) -> None:
    _assert_shared_site_conflict(db_session, confirm=False)


def test_recovery_rejects_conflicting_barcode_with_matching_model(db_session: Session) -> None:
    site, product, listing, _config, customer = _world(db_session, status="dead_link")

    def http_get(url: str, headers=None):
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        if "sitemap" in url:
            return 200, f"<urlset><url><loc>{NEW}</loc></url></urlset>"
        if url == NEW:
            return 200, _page(gtin="4006381333931", model="GLIDE14")
        if "/search" in url:
            return 200, ""
        return 404, ""

    outcome = _find_and_propose(
        db_session, customer=customer, product=product, row=site, seed={}, http_get=http_get, apply=True, recover_listing=listing
    )
    assert outcome["created"] is False
    queued = _open_queue(db_session, int(product.id))
    assert queued is None or queued.reason != "changed_destination"
    db_session.refresh(listing)
    assert listing.url == OLD


def test_recovery_rejects_ambiguous_model(db_session: Session) -> None:
    site, product, listing, _config, customer = _world(db_session, status="dead_link")
    twin = DimProduct(
        tenant_id=product.tenant_id, sku=f"{product.sku}-twin", name="Twin", model_name="GLIDE14", is_active=True
    )
    db_session.add(twin)
    db_session.flush()

    def http_get(url: str, headers=None):
        if url.endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        if "sitemap" in url:
            return 200, f"<urlset><url><loc>{NEW}</loc></url></urlset>"
        if url == NEW:
            return 200, _page(gtin=None, model="GLIDE14")
        if "/search" in url:
            return 200, ""
        return 404, ""

    _find_and_propose(
        db_session, customer=customer, product=product, row=site, seed={}, http_get=http_get, apply=True, recover_listing=listing
    )
    queued = _open_queue(db_session, int(product.id))
    assert queued is None or queued.reason != "changed_destination"
    db_session.refresh(listing)
    assert listing.url == OLD


def _sitemap_http(url: str, headers=None):
    if url.endswith("/robots.txt"):
        return 200, "User-agent: *\nAllow: /\n"
    if "sitemap" in url:
        return 200, f"<urlset><url><loc>{NEW}</loc></url></urlset>"
    if url == NEW:
        return 200, _page()
    if "/search" in url:
        return 200, ""
    return 404, ""


def _direct_recover(session: Session, *, customer, product, site, listing):
    return _find_and_propose(
        session,
        customer=customer,
        product=product,
        row=site,
        seed={},
        http_get=_sitemap_http,
        apply=True,
        recover_listing=listing,
    )


def _cached_recover(session: Session, *, customer, product, site):
    token = _SITEMAP_PAGE_CACHE.set(OrderedDict([(NEW, (200, _page()))]))
    try:
        return _propose_cached_pages_for_other_products(
            session,
            customer=customer,
            row=site,
            remaining=[int(product.id)],
            current_product_id=int(product.id) + 10_000,
            tenant_id=str(product.tenant_id),
            site_key="shop-a",
            http_get=_sitemap_http,
            apply=True,
        )
    finally:
        _SITEMAP_PAGE_CACHE.reset(token)


def _confirmed_url(session: Session, product_id: int) -> str | None:
    row = session.scalars(
        select(ListingLink).where(ListingLink.product_id == int(product_id), ListingLink.status == LINK_CONFIRMED)
    ).first()
    return None if row is None else str(row.url)


def _assert_stale_recovery_confirm_leaves_newer_decision(
    session: Session,
    *,
    recover,
    confirm: bool,
    prior: str | None,
) -> None:
    site, product, listing, config, customer = _world(session, status="dead_link", confirm=confirm)
    recover(session, customer=customer, product=product, site=site, listing=listing)
    queued = _open_queue(session, int(product.id))
    assert queued is not None
    assert queued.reason == "changed_destination"
    assert queued.candidates[0]["url"] == NEW
    assert "confirmed_url" in (queued.evidence or {})
    assert queued.evidence.get("confirmed_url") == prior
    remember_link(
        session,
        site=config,
        product_id=int(product.id),
        url=OTHER,
        status=LINK_CONFIRMED,
        evidence={"steward": True},
        actor="steward",
    )
    session.flush()
    with pytest.raises(ValueError, match="confirmed decision changed since review"):
        decide_queue(session, queued, action="confirm", url=NEW, actor="steward")
    session.refresh(listing)
    session.refresh(queued)
    assert listing.url == OLD
    assert queued.status == QUEUE_OPEN
    assert _confirmed_url(session, int(product.id)) == OTHER


def test_direct_recovery_confirm_rejects_a_newer_confirmed_decision(db_session: Session) -> None:
    _assert_stale_recovery_confirm_leaves_newer_decision(
        db_session,
        recover=_direct_recover,
        confirm=True,
        prior=OLD,
    )


def test_direct_recovery_confirm_rejects_a_new_decision_where_none_existed(db_session: Session) -> None:
    _assert_stale_recovery_confirm_leaves_newer_decision(
        db_session,
        recover=_direct_recover,
        confirm=False,
        prior=None,
    )


def test_cached_recovery_confirm_rejects_a_newer_confirmed_decision(db_session: Session) -> None:
    def recover(session, *, customer, product, site, listing):
        return _cached_recover(session, customer=customer, product=product, site=site)

    _assert_stale_recovery_confirm_leaves_newer_decision(
        db_session,
        recover=recover,
        confirm=True,
        prior=OLD,
    )


def test_cached_recovery_confirm_rejects_a_new_decision_where_none_existed(db_session: Session) -> None:
    def recover(session, *, customer, product, site, listing):
        return _cached_recover(session, customer=customer, product=product, site=site)

    _assert_stale_recovery_confirm_leaves_newer_decision(
        db_session,
        recover=recover,
        confirm=False,
        prior=None,
    )


def test_legacy_changed_destination_without_confirmed_url_is_conservative(db_session: Session) -> None:
    site, product, listing, config, customer = _world(db_session, status="dead_link", confirm=False)
    row = ListingLinkQueue(
        tenant_id=site.tenant_id,
        site_id=int(site.id),
        product_id=int(product.id),
        customer_id=int(customer.id),
        listing_id=int(listing.id),
        reason="changed_destination",
        candidates=[{"url": NEW}],
        status=QUEUE_OPEN,
        evidence={"listing_url": OLD, "corroboration": "barcode"},
    )
    db_session.add(row)
    db_session.flush()
    remember_link(
        db_session,
        site=config,
        product_id=int(product.id),
        url=OTHER,
        status=LINK_CONFIRMED,
        evidence={"steward": True},
        actor="steward",
    )
    db_session.flush()
    with pytest.raises(ValueError, match="confirmed decision changed since review"):
        decide_queue(db_session, row, action="confirm", url=NEW, actor="steward")
    db_session.refresh(listing)
    db_session.refresh(row)
    assert listing.url == OLD
    assert row.status == QUEUE_OPEN
    assert _confirmed_url(db_session, int(product.id)) == OTHER
