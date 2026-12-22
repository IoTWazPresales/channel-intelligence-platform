"""Learn refusal must not rewrite listing_link_queue. cip_test rollback only."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_link import QUEUE_OPEN, ListingLink, ListingLinkQueue
from app.models.listing_site import ListingSite
from app.services.listing_capture.links import learn_link, queue_case
from app.services.listing_capture.listing_transport import ListingTransport, site_http_get
from app.services.listing_capture.site_fetch import FetchPolicy
from app.services.listing_capture.site_pause import MemorySitePauseStore
from app.services.listing_capture.sites import site_config_from_row
from tests.listing_site_fixtures import REST_API, REST_HOST

HOST = "https://shop-a.example.test"
PUBLIC = "8.8.8.8"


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


def _html_world(session: Session):
    tag = uuid.uuid4().hex[:8]
    tenant = f"t-learn-{tag}"
    customer = DimCustomer(code=f"C-{tag}", name=f"Customer {tag}", customer_status="active", is_key_account=False, tenant_id=tenant)
    product = DimProduct(tenant_id=tenant, sku=f"SKU-{tag}", name=f"Glide {tag}", ean="4711387767535", model_name="GLIDE14", is_active=True)
    session.add_all([customer, product])
    session.flush()
    site = ListingSite(
        tenant_id=tenant,
        site_key="shop-a",
        display_name="Shop A",
        adapter_key="html_page",
        product_url_pattern=f"{HOST}/p/{{page_id}}",
        first_party_seller="Shop A",
    )
    session.add(site)
    session.flush()
    listing = CustomerListing(
        customer_id=int(customer.id),
        product_id=int(product.id),
        url=f"{HOST}/p/1",
        marketplace="shop-a",
        status="active",
        source="manual",
        external_id="1",
    )
    session.add(listing)
    session.flush()
    return site, product, listing


def _rest_world(session: Session):
    tag = uuid.uuid4().hex[:8]
    tenant = f"t-learn-{tag}"
    customer = DimCustomer(code=f"C-{tag}", name=f"Customer {tag}", customer_status="active", is_key_account=False, tenant_id=tenant)
    product = DimProduct(tenant_id=tenant, sku=f"SKU-{tag}", name=f"Glide {tag}", ean="4711387767535", model_name="GLIDE14", is_active=True)
    session.add_all([customer, product])
    session.flush()
    site = ListingSite(
        tenant_id=tenant,
        site_key="market-b",
        display_name="Market B",
        adapter_key="rest_buybox_json",
        product_url_pattern=f"{REST_HOST}/x/ID{{page_id}}",
        page_id_pattern=r"ID(\d{5,12})",
        details_url_pattern=f"{REST_API}/rest/details/ID{{page_id}}?platform=desktop",
        search_url_pattern=f"{REST_API}/rest/search?q={{query}}",
        first_party_seller="Market B Retail",
    )
    session.add(site)
    session.flush()
    listing = CustomerListing(
        customer_id=int(customer.id),
        product_id=int(product.id),
        url=f"{REST_HOST}/ID222547542",
        marketplace="market-b",
        status="active",
        source="manual",
        external_id="222547542",
    )
    session.add(listing)
    session.flush()
    return site, product, listing


def _open_review(session: Session, site, product, listing) -> ListingLinkQueue:
    queue_case(
        session,
        site=site_config_from_row(site),
        product_id=int(product.id),
        customer_id=int(listing.customer_id),
        listing_id=int(listing.id),
        reason="ambiguous",
        candidates=[{"url": f"{listing.url}-alt", "title": "kept"}],
        evidence={"keep": True, "http_status": 200},
    )
    row = session.scalars(
        select(ListingLinkQueue).where(
            ListingLinkQueue.site_id == site.id,
            ListingLinkQueue.product_id == product.id,
            ListingLinkQueue.status == QUEUE_OPEN,
        )
    ).one()
    return row


def _snapshot(row: ListingLinkQueue | None):
    if row is None:
        return None
    return (row.reason, list(row.candidates or []), dict(row.evidence or {}), row.status)


class FakeHop:
    def __init__(self, pages: dict[str, tuple]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str, headers=None):
        self.calls.append(url)
        value = self.pages.get(url, (404, "", None))
        if len(value) == 2:
            return value[0], value[1], None
        return value


@pytest.mark.parametrize("kind", ["html", "rest"])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("refusal", ["429", "robots"])
def test_learn_refusal_does_not_write_queue(db_session: Session, kind: str, existing: bool, refusal: str) -> None:
    site_row, product, listing = _html_world(db_session) if kind == "html" else _rest_world(db_session)
    site = site_config_from_row(site_row)
    row = _open_review(db_session, site_row, product, listing) if existing else None
    before = _snapshot(row)
    hop = None
    calls: list[str] = []
    details = f"{REST_API}/rest/details/ID222547542?platform=desktop"
    search = f"{REST_API}/rest/search?q=4711387767535"
    if refusal == "429":
        def http_get(url: str, headers=None):
            calls.append(url)
            return 429, "slow down"
    else:
        pages = {
            f"{HOST}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
            f"{HOST}/p/1": (200, "<html>barcode 4711387767535</html>", None),
            f"{REST_HOST}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
            f"{REST_API}/robots.txt": (200, "User-agent: *\nDisallow: /\n", None),
            details: (200, "{}", None),
            search: (200, "{}", None),
        }
        hop = FakeHop(pages)
        transport = ListingTransport(
            policy=FetchPolicy(store=MemorySitePauseStore(), sleep=lambda _s: None),
            raw_get=hop,
            resolve=lambda _host: [PUBLIC],
        )
        http_get = site_http_get(transport, site, listing_url=listing.url)

    result = learn_link(db_session, listing, site, http_get=http_get)
    assert result["status"] == "refused"
    db_session.flush()
    open_rows = list(
        db_session.scalars(
            select(ListingLinkQueue).where(
                ListingLinkQueue.site_id == site_row.id,
                ListingLinkQueue.product_id == product.id,
            )
        ).all()
    )
    links = list(db_session.scalars(select(ListingLink).where(ListingLink.product_id == product.id)).all())
    assert links == []
    if existing:
        assert len(open_rows) == 1
        assert _snapshot(open_rows[0]) == before
    else:
        assert open_rows == []
    if kind == "rest" and refusal == "429":
        assert calls == [details]
        assert search not in calls
    if refusal == "robots":
        assert hop is not None
        assert listing.url not in hop.calls
        assert details not in hop.calls
        assert search not in hop.calls


@pytest.mark.parametrize("kind", ["html", "rest"])
@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("status", [0, 503])
def test_learn_read_failure_does_not_write_queue(
    db_session: Session, kind: str, existing: bool, status: int
) -> None:
    site_row, product, listing = _html_world(db_session) if kind == "html" else _rest_world(db_session)
    site = site_config_from_row(site_row)
    row = _open_review(db_session, site_row, product, listing) if existing else None
    before = _snapshot(row)
    calls: list[str] = []
    details = f"{REST_API}/rest/details/ID222547542?platform=desktop"
    search = f"{REST_API}/rest/search?q=4711387767535"

    def http_get(url: str, headers=None):
        calls.append(url)
        return status, "unavailable"

    result = learn_link(db_session, listing, site, http_get=http_get)
    assert result["status"] == "read_failed"
    db_session.flush()
    open_rows = list(
        db_session.scalars(
            select(ListingLinkQueue).where(
                ListingLinkQueue.site_id == site_row.id,
                ListingLinkQueue.product_id == product.id,
            )
        ).all()
    )
    links = list(db_session.scalars(select(ListingLink).where(ListingLink.product_id == product.id)).all())
    assert links == []
    if existing:
        assert len(open_rows) == 1
        assert _snapshot(open_rows[0]) == before
    else:
        assert open_rows == []
    if kind == "rest":
        assert calls == [details]
        assert search not in calls
