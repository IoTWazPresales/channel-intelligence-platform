"""A confirmed site with no seed origin is searched from its confirmed domain. cip_test only."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.models.customer_report_config import CustomerReportConfig
from app.models.customer_web_site import WEB_SITE_CONFIRMED, WEB_SOURCE_STEWARD, CustomerWebSite
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.models.listing_capture import CustomerListing
from app.models.listing_site import ListingSite
from app.services.listing_capture.discovery import discover_reporting_customers

_DOMAIN = "origin-shop.example.test"
_SITE = "origin-shop-example-test"
_EAN = "9990001112228"


def _sync_url() -> str:
    from sqlalchemy.engine import make_url

    from app.core.config import get_settings

    get_settings.cache_clear()
    url = get_settings().database_url_sync
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    parsed = make_url(url)
    if (parsed.database or "").casefold() == "cip":
        parsed = parsed.set(database="cip_test")
    return parsed.render_as_string(hide_password=False)


@pytest.fixture()
def db_session():
    url = _sync_url()
    eng = create_engine(url)
    try:
        conn = eng.connect()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"no database: {type(exc).__name__}")
    db = conn.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    if db != "cip_test":
        conn.close()
        eng.dispose()
        pytest.skip(f"confirm origin test runs on cip_test only (current_database()={db})")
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


def test_confirmed_domain_is_fetched_when_the_seed_names_no_origin(db_session: Session) -> None:
    db = db_session.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    assert db == "cip_test"

    tenant = f"t-origin-{uuid.uuid4().hex[:8]}"
    customer = DimCustomer(
        code=f"origin-{uuid.uuid4().hex[:8]}",
        name="Origin Shop",
        customer_status="active",
        is_key_account=False,
        tenant_id=tenant,
    )
    product = DimProduct(
        tenant_id=tenant,
        sku=f"sku-{uuid.uuid4().hex[:8]}",
        name="Catalogue item",
        ean=_EAN,
        model_name="ORIGIN14",
        is_active=True,
    )
    db_session.add_all([customer, product])
    db_session.flush()
    site = ListingSite(
        tenant_id=tenant,
        site_key=_SITE,
        display_name="Origin Storefront",
        is_active=True,
    )
    db_session.add(site)
    db_session.flush()
    db_session.add_all(
        [
            CustomerReportConfig(
                customer_id=int(customer.id),
                reports_expected=True,
                feed_profile_json={},
            ),
            CustomerWebSite(
                tenant_id=tenant,
                customer_id=int(customer.id),
                domain=_DOMAIN,
                site_id=int(site.id),
                status=WEB_SITE_CONFIRMED,
                source=WEB_SOURCE_STEWARD,
            ),
            FactCustomerSellthrough(
                source_key=f"origin-{uuid.uuid4().hex}",
                tenant_id=tenant,
                customer_id=int(customer.id),
                product_id=int(product.id),
                period_start_date=date(2026, 12, 1),
                period_type="week",
                units_sold=1,
                reported_soh=2,
            ),
        ]
    )
    db_session.flush()

    seen: list[str] = []

    def http_get(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 404, ""

    discover_reporting_customers(db_session, tenant_id=tenant, http_get=http_get)
    assert any(_DOMAIN in url for url in seen)
    db_session.refresh(site)
    assert site.first_party_seller == "Origin Shop"


def test_confirmed_shop_does_not_become_the_marketplace_seller(db_session: Session) -> None:
    db = db_session.execute(text("select current_database()")).scalar_one()
    print("current_database()", db)
    assert db == "cip_test"

    tenant = f"t-share-{uuid.uuid4().hex[:8]}"
    customer = DimCustomer(
        code=f"share-{uuid.uuid4().hex[:8]}",
        name="Origin Shop",
        customer_status="active",
        is_key_account=False,
        tenant_id=tenant,
    )
    product = DimProduct(
        tenant_id=tenant,
        sku=f"sku-{uuid.uuid4().hex[:8]}",
        name="Catalogue item",
        ean=_EAN,
        model_name="ORIGIN14",
        is_active=True,
    )
    db_session.add_all([customer, product])
    db_session.flush()
    shop = ListingSite(tenant_id=tenant, site_key=_SITE, display_name="Origin Storefront", is_active=True)
    market = ListingSite(tenant_id=tenant, site_key="market-example", display_name="Market", is_active=True)
    db_session.add_all([shop, market])
    db_session.flush()
    db_session.add_all(
        [
            CustomerReportConfig(customer_id=int(customer.id), reports_expected=True, feed_profile_json={}),
            CustomerWebSite(
                tenant_id=tenant,
                customer_id=int(customer.id),
                domain=_DOMAIN,
                site_id=int(shop.id),
                status=WEB_SITE_CONFIRMED,
                source=WEB_SOURCE_STEWARD,
            ),
            CustomerListing(
                customer_id=int(customer.id),
                product_id=int(product.id),
                marketplace="market-example",
                url="https://market.example.test/p/1",
                status="active",
            ),
            FactCustomerSellthrough(
                source_key=f"share-{uuid.uuid4().hex}",
                tenant_id=tenant,
                customer_id=int(customer.id),
                product_id=int(product.id),
                period_start_date=date(2026, 12, 1),
                period_type="week",
                units_sold=1,
                reported_soh=2,
            ),
        ]
    )
    db_session.flush()

    seen: list[str] = []

    def http_get(url: str, headers=None):
        seen.append(url)
        if url.rstrip("/").endswith("/robots.txt"):
            return 200, "User-agent: *\nAllow: /\n"
        return 404, ""

    report = discover_reporting_customers(db_session, tenant_id=tenant, http_get=http_get)
    site_keys = {
        site["site_key"]
        for row in report["customers"]
        for site in row.get("sites") or []
    }
    assert "market-example" in site_keys
    assert any(_DOMAIN in url for url in seen)
    db_session.refresh(shop)
    db_session.refresh(market)
    assert shop.first_party_seller == "Origin Shop"
    assert not (market.first_party_seller or "").strip()

