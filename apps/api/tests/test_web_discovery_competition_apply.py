"""Apply a scored competition plan on cip_test. Rolls back. Does not touch cip."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from app.db.session_sync import SessionLocal
from app.models.dimensions import DimCompetitorProduct, DimCustomer, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.models.listing_capture import CustomerListing, ListingObservation
from app.services.listing_capture.web_discovery.competition_apply import (
    apply_competition_plan,
    confirm_competition_rows,
    undo_auto_mappings,
    upsert_brand,
    upsert_product,
)
from app.services.listing_capture.web_discovery.competition_preview import load_shelf_price
from sqlalchemy import func, select, text


def test_auto_review_and_undo_roll_back_on_cip_test():
    with SessionLocal() as session:
        name = session.execute(text("select current_database()")).scalar_one()
        if name != "cip_test":
            pytest.skip(f"database is {name}")
        version = session.execute(text("select version_num from alembic_version")).scalar_one()
        if version < "20261218_0071":  # ids start with the date
            pytest.skip(f"alembic is {version}")
        tenant_id = session.execute(text("select id from tenant order by id limit 1")).scalar_one()
        tag = secrets.token_hex(4)
        own = DimProduct(tenant_id=tenant_id, sku=f"SKU-APPLY-{tag}", name="Notebook", category="Notebook")
        session.add(own)
        session.flush()
        plan = {
            "approval": {"auto_min": 0.9, "review_min": 0.7},
            "candidates": [
                {
                    "id": "auto",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/auto-{tag}",
                    "brand": "Example Brand",
                    "name": "Other notebook",
                    "score": 0.95,
                    "eligible": False,
                },
                {
                    "id": "review",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/review-{tag}",
                    "brand": "Example Brand",
                    "name": "Review notebook",
                    "score": 0.8,
                    "eligible": True,
                },
                {
                    "id": "bare",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/bare-{tag}",
                    "brand": "Example Brand",
                    "name": "Unscored",
                    "score": None,
                    "eligible": True,
                    "decision": "auto",
                },
            ],
        }
        user = {"tenant_id": tenant_id}
        first = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert first["auto"] == 1 and first["dropped"] == 0
        assert [row["id"] for row in first["queued"]] == ["review"]
        assert {"id": "bare", "reason": "unscored"} in first["skipped"]
        mapping = session.get(FactCompetitorMapping, first["mapping_ids"][0])
        assert mapping is not None and mapping.approval_status == "auto"
        product = session.get(DimCompetitorProduct, mapping.competitor_product_id)
        assert product is not None and product.tenant_id == tenant_id
        second = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert second["auto"] == 0
        assert {"id": "auto", "reason": "existing"} in second["skipped"]
        confirmed = confirm_competition_rows(
            session,
            plan,
            tenant_id=tenant_id,
            user=user,
            candidate_ids={"review", "bare"},
        )
        assert confirmed["confirmed"] == 1
        assert {"id": "bare", "reason": "not_review"} in confirmed["skipped"]
        undone = undo_auto_mappings(
            session,
            tenant_id=tenant_id,
            mapping_ids=first["mapping_ids"],
            user=user,
        )
        assert undone["mapping_ids"] == first["mapping_ids"]
        session.flush()
        assert session.get(FactCompetitorMapping, first["mapping_ids"][0]) is None
        assert session.get(DimCompetitorProduct, product.id) is not None
        session.rollback()


def test_one_page_and_one_price_observation_and_the_stored_shelf_price():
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
        own = DimProduct(tenant_id=tenant_id, sku=f"SKU-PRICE-{tag}", name="Notebook", category="Notebook")
        session.add(own)
        session.flush()
        url = f"https://shop.example.test/p/price-{tag}"
        when = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        plan = {
            "approval": {"auto_min": 0.9, "review_min": 0.7},
            "candidates": [
                {
                    "id": "auto",
                    "product_id": own.id,
                    "url": url,
                    "brand": f"Brand {tag}",
                    "name": "Other notebook",
                    "score": 0.95,
                    "price": "1499.00",
                    "currency": "USD",
                    "on_promo": True,
                    "observed_at": when.isoformat(),
                }
            ],
        }
        user = {"tenant_id": tenant_id}
        first = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert first["auto"] == 1 and first["prices"] == 1
        mapping = session.get(FactCompetitorMapping, first["mapping_ids"][0])
        assert mapping is not None
        brand_id = upsert_brand(session, tenant_id, f"Brand {tag}")
        again = upsert_product(
            session,
            tenant_id=tenant_id,
            brand_id=brand_id,
            sku="different-sku",
            name="Renamed",
            page_url=url,
        )
        assert again == mapping.competitor_product_id
        plan["candidates"][0]["price"] = "999.00"
        plan["candidates"][0]["on_promo"] = False
        second = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert second["auto"] == 0 and second["prices"] == 1
        assert {"id": "auto", "reason": "existing"} in second["skipped"]
        prices = session.scalars(
            select(FactCompetitorPrice).where(
                FactCompetitorPrice.competitor_product_id == mapping.competitor_product_id
            )
        ).all()
        assert len(prices) == 1
        assert float(prices[0].price) == 999.0
        assert prices[0].currency == "USD" and prices[0].on_promo is False
        assert prices[0].channel == "shop.example.test"
        pages = session.scalar(
            select(func.count())
            .select_from(DimCompetitorProduct)
            .where(DimCompetitorProduct.tenant_id == tenant_id, DimCompetitorProduct.page_url == url)
        )
        assert pages == 1

        customer = DimCustomer(tenant_id=tenant_id, code=f"C-{tag}", name=f"Shop {tag}")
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
        assert load_shelf_price(session, tenant_id, own.id, "shop.example.test") == (1400.0, "USD")
        assert load_shelf_price(session, tenant_id, own.id, "other.example.test") is None
        session.add(
            ListingObservation(
                listing_id=listing.id,
                fetched_at=when + timedelta(minutes=5),
                raw_snapshot=b"<html>no price</html>",
                parser_version="test",
            )
        )
        session.flush()
        assert load_shelf_price(session, tenant_id, own.id, "shop.example.test") is None
        session.rollback()
