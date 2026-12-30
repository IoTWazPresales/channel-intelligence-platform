"""Competition matrix read model. Rolls back. cip_test only."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import pytest
from app.db.session_sync import SessionLocal
from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimCustomer, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.models.listing_capture import CustomerListing, ListingObservation
from app.services.listing_capture.web_discovery.competition_matrix import build_competition_matrix
from sqlalchemy import text


def test_the_matrix_shows_our_shelf_price_and_their_stored_price():
    with SessionLocal() as session:
        name = session.execute(text("select current_database()")).scalar_one()
        print(f"current_database={name}")
        if name != "cip_test":
            pytest.skip(f"database is {name}")
        version = session.execute(text("select version_num from alembic_version")).scalar_one()
        if version < "20261218_0071":  # ids start with the date
            pytest.skip(f"alembic is {version}")
        tenant_id = session.execute(text("select id from tenant order by id limit 1")).scalar_one()
        tag = secrets.token_hex(4)
        when = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        own = DimProduct(tenant_id=tenant_id, sku=f"SKU-MX-{tag}", name="Notebook")
        session.add(own)
        session.flush()
        brand = DimCompetitorBrand(tenant_id=tenant_id, name=f"Brand {tag}")
        session.add(brand)
        session.flush()
        url = f"https://shop.example.test/p/matrix-{tag}"
        comp = DimCompetitorProduct(
            tenant_id=tenant_id,
            brand_id=brand.id,
            sku=f"CMP-MX-{tag}",
            name="Other notebook",
            page_url=url,
        )
        session.add(comp)
        session.flush()
        session.add(
            FactCompetitorMapping(
                product_id=own.id,
                competitor_product_id=comp.id,
                score=0.95,
                explanation="auto",
                approval_status="auto",
            )
        )
        session.add(
            FactCompetitorPrice(
                competitor_product_id=comp.id,
                observed_at=when,
                price=1499,
                currency="USD",
                on_promo=True,
                channel="shop.example.test",
            )
        )
        customer = DimCustomer(tenant_id=tenant_id, code=f"MX-{tag}", name=f"Shop {tag}")
        session.add(customer)
        session.flush()
        listing = CustomerListing(
            customer_id=customer.id,
            product_id=own.id,
            url=f"https://shop.example.test/ours-{tag}",
            marketplace="web",
        )
        session.add(listing)
        session.flush()
        html = (
            '<script type="application/ld+json">'
            '{"@type":"Product","offers":{"price":"1400.00","priceCurrency":"USD"}}'
            "</script>"
        )
        session.add(
            ListingObservation(
                listing_id=listing.id,
                fetched_at=when,
                raw_snapshot=html.encode(),
                parser_version="test",
            )
        )
        session.flush()
        matrix = build_competition_matrix(session, tenant_id=tenant_id)
        cell = next(row for row in matrix["cells"] if row["product_id"] == own.id)
        assert cell["host"] == "shop.example.test"
        assert cell["our_price"] == 1400.0 and cell["our_currency"] == "USD"
        assert cell["competitors"][0]["price"] == 1499.0
        assert cell["competitors"][0]["on_promo"] is True
        assert cell["competitors"][0]["observed_at"].startswith("2026-12-18")
        session.rollback()
