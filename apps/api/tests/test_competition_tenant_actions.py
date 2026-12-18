"""Tenant scope for approve, reject, delete, and clear-all. Rolls back. cip_test only."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import httpx
import pytest
from app.api.deps import get_db
from app.db.session import engine
from app.main import app
from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.models.iam import Tenant
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.anyio
async def test_another_tenants_mappings_and_prices_stay_put():
    tag = secrets.token_hex(4)
    when = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    async with engine.connect() as conn:
        outer = await conn.begin()
        name = (await conn.execute(text("select current_database()"))).scalar_one()
        print(f"current_database={name}")
        if name != "cip_test":
            await outer.rollback()
            pytest.skip(f"database is {name}")
        seed = AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        previous = app.dependency_overrides.get(get_db)

        async def db_for_request():
            async with AsyncSession(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            ) as session:
                yield session

        app.dependency_overrides[get_db] = db_for_request
        try:
            other_id = f"other-{tag}"
            seed.add(Tenant(id=other_id, name=f"Other {tag}"))
            own_brand = DimCompetitorBrand(tenant_id="default", name=f"Own brand {tag}")
            other_brand = DimCompetitorBrand(tenant_id=other_id, name=f"Other brand {tag}")
            seed.add_all([own_brand, other_brand])
            await seed.flush()
            own_product = DimProduct(tenant_id="default", sku=f"OWN-{tag}", name=f"Own {tag}")
            other_product = DimProduct(tenant_id=other_id, sku=f"OTHER-{tag}", name=f"Other {tag}")
            own_comp = DimCompetitorProduct(
                tenant_id="default", brand_id=own_brand.id, sku=f"COWN-{tag}", name=f"Comp own {tag}"
            )
            other_comp = DimCompetitorProduct(
                tenant_id=other_id, brand_id=other_brand.id, sku=f"COTH-{tag}", name=f"Comp other {tag}"
            )
            seed.add_all([own_product, other_product, own_comp, other_comp])
            await seed.flush()
            own_mapping = FactCompetitorMapping(
                product_id=own_product.id,
                competitor_product_id=own_comp.id,
                score=0.9,
                explanation="own",
                approval_status="pending",
            )
            other_mapping = FactCompetitorMapping(
                product_id=other_product.id,
                competitor_product_id=other_comp.id,
                score=0.9,
                explanation="other",
                approval_status="pending",
            )
            own_price = FactCompetitorPrice(
                competitor_product_id=own_comp.id, observed_at=when, price=10, currency="USD", channel="web"
            )
            other_price = FactCompetitorPrice(
                competitor_product_id=other_comp.id, observed_at=when, price=20, currency="USD", channel="web"
            )
            seed.add_all([own_mapping, other_mapping, own_price, other_price])
            await seed.commit()

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                refused = await client.post("/api/v1/competition/mappings/clear-all", json={"confirm": False})
                assert refused.status_code == 400

                approved = await client.post(f"/api/v1/competition/mappings/{own_mapping.id}/approve")
                assert approved.status_code == 200 and approved.json()["ok"] is True

                foreign_approve = await client.post(f"/api/v1/competition/mappings/{other_mapping.id}/approve")
                foreign_reject = await client.post(f"/api/v1/competition/mappings/{other_mapping.id}/reject")
                assert foreign_approve.json()["ok"] is False
                assert foreign_reject.json()["ok"] is False

                foreign_delete = await client.delete(f"/api/v1/competition/mappings/{other_mapping.id}")
                foreign_price = await client.delete(f"/api/v1/competition/prices/{other_price.id}")
                assert foreign_delete.status_code == 404
                assert foreign_price.status_code == 404

                own_delete = await client.delete(f"/api/v1/competition/mappings/{own_mapping.id}")
                assert own_delete.status_code == 204

                cleared_maps = await client.post("/api/v1/competition/mappings/clear-all", json={"confirm": True})
                cleared_prices = await client.post("/api/v1/competition/prices/clear-all", json={"confirm": True})
                assert cleared_maps.status_code == 200
                assert cleared_prices.status_code == 200

            await seed.refresh(other_mapping)
            await seed.refresh(other_price)
            assert other_mapping.approval_status == "pending"
            assert float(other_price.price) == 20
            remaining_maps = await seed.scalar(
                select(func.count())
                .select_from(FactCompetitorMapping)
                .where(FactCompetitorMapping.id == other_mapping.id)
            )
            remaining_prices = await seed.scalar(
                select(func.count())
                .select_from(FactCompetitorPrice)
                .where(FactCompetitorPrice.id == other_price.id)
            )
            assert remaining_maps == 1 and remaining_prices == 1
            own_maps = await seed.scalar(
                select(func.count())
                .select_from(FactCompetitorMapping)
                .where(FactCompetitorMapping.product_id == own_product.id)
            )
            own_prices = await seed.scalar(
                select(func.count())
                .select_from(FactCompetitorPrice)
                .where(FactCompetitorPrice.id == own_price.id)
            )
            assert own_maps == 0 and own_prices == 0
        finally:
            if previous is None:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous
            await seed.close()
            await outer.rollback()
