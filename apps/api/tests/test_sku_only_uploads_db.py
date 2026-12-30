"""Entries that carry a SKU column only: the one product matcher decides and no product is created.

Hand-entered customer stock, forecasts, line-up plan items and the import types without a step of
their own (D-068). One rolled-back transaction on cip_test, synthetic data, two tenants.
"""

from __future__ import annotations

import secrets

import pandas as pd
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api.v1.endpoints import forecasts, inventory
from app.core.tenant_scope import request_tenant_id
from app.ingestion.pipeline import _process_inventory_sku_gate
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_demand_forecast import FactDemandForecast
from app.models.facts import FactInventoryCustomer
from app.models.iam import Tenant
from app.models.ingestion import ImportJob, ImportRowResult, SourceDefinition
from app.models.lineup import FactLineupPlanItem
from app.services.lineup import bulk
from tests.rolled_back_async_session import rolled_back_async_session


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def world():
    async with rolled_back_async_session() as db:
        tag = secrets.token_hex(4).upper()
        mine, other = f"t-{tag}-a", f"t-{tag}-b"
        db.add_all([Tenant(id=mine, name=mine), Tenant(id=other, name=other)])
        await db.flush()

        def product(tenant: str, n: int, model: str) -> DimProduct:
            code = f"PN-{tag}-{n}"
            return DimProduct(sku=code, part_number=code, name=code, sales_model_name=model, tenant_id=tenant)

        one, twin, twin2 = (
            product(mine, 1, f"ONE-{tag}"), product(mine, 2, f"TWIN-{tag}"), product(mine, 3, f"TWIN-{tag}")
        )
        theirs = product(other, 4, f"THEIRS-{tag}")
        customer = DimCustomer(code=f"C-{tag}", name=f"Customer {tag}", tenant_id=mine)
        db.add_all([one, twin, twin2, theirs, customer])
        await db.flush()
        token = request_tenant_id.set(mine)
        yield db, tag, mine, one, theirs, customer
        request_tenant_id.reset(token)


async def _products(db) -> int:
    return (await db.execute(select(func.count()).select_from(DimProduct))).scalar_one()


@pytest.mark.anyio
async def test_hand_entered_stock_takes_a_known_code_and_refuses_the_rest(world, monkeypatch):
    db, tag, mine, one, theirs, customer = world
    before = await _products(db)
    monkeypatch.setattr(db, "commit", db.flush)

    def row(sku: str):
        return inventory.InventoryCustomerRowIn(
            sku=sku, customer_code=customer.code, as_of_date="2026-10-01", on_hand_units=4
        )

    user = {"tenant_id": mine}
    for code in (one.sku, one.sku.replace("-", ""), one.sales_model_name):
        made = await inventory.create_inventory_customer(row(code), db, user)
        assert (await db.get(FactInventoryCustomer, made["id"])).product_id == one.id

    for code, why in [
        (f"NEW-{tag}", "No product in the catalogue has the code"),
        (theirs.sku, "No product in the catalogue has the code"),  # another tenant's product
        (f"TWIN-{tag}", "Several products fit"),
    ]:
        with pytest.raises(HTTPException) as refused:
            await inventory.create_inventory_customer(row(code), db, user)
        assert refused.value.status_code == 400 and why in refused.value.detail
        with pytest.raises(HTTPException) as refused:
            await inventory.bulk_create_inventory_customer(
                inventory.InventoryCustomerBulkBody(rows=[row(one.sku), row(code)]), db
            )
        assert refused.value.detail.startswith("Row 2: ") and why in refused.value.detail
    assert await _products(db) == before


@pytest.mark.anyio
async def test_a_forecast_takes_a_known_code_and_the_same_row_twice_is_one_forecast(world, monkeypatch):
    db, tag, mine, one, _theirs, customer = world
    monkeypatch.setattr(db, "commit", db.flush)

    async def add(sku: str):
        body = forecasts.ForecastBulkBody(
            rows=[forecasts.ForecastRowIn(sku=sku, period_start="2026-10-01", forecast_units=3,
                                          customer_code=customer.code)]
        )
        return await forecasts.bulk_create_forecasts(body, db, {"tenant_id": mine})

    from app.models.dimensions import DimDistributor

    dist = DimDistributor(code=f"D-{tag}", name=f"D {tag}", tenant_id=mine)
    db.add(dist)
    await db.flush()

    async def fixed(_db, _code):
        return dist.id

    monkeypatch.setattr(forecasts, "_resolve_distributor_id", fixed)
    await add(one.sku)
    await add(one.sales_model_name)
    stored = (
        await db.execute(select(FactDemandForecast.product_id).where(FactDemandForecast.distributor_id == dist.id))
    ).scalars().all()
    assert stored == [one.id]
    with pytest.raises(HTTPException) as refused:
        await add(f"NEW-{tag}")
    assert "No product was created" in refused.value.detail


@pytest.mark.anyio
async def test_line_up_plan_items_take_a_known_code_and_say_why_not(world, monkeypatch):
    db, tag, _mine, one, _theirs, customer = world
    before = await _products(db)

    async def reporting(_db):
        return {customer.id}

    monkeypatch.setattr(bulk, "reporting_customer_ids", reporting)
    monkeypatch.setattr(db, "commit", db.flush)

    def item(sku: str, **more):
        return {"customer_code": customer.code, "sku": sku, "period_start": "2026-10-01", **more}

    out = await bulk.bulk_upsert_lineup_items(
        db,
        [item(one.sku), item(f"NEW-{tag}"), item(f"TWIN-{tag}"), item(f"PN-{tag}-2", successor_sku=f"NEW-{tag}")],
        replace_matching=False,
    )
    assert (out["inserted"], out["errors"]) == (1, 3)
    why = [r["errors"][0] for r in out["results"] if r["status"] == "error"]
    assert "No product in the catalogue has the code" in why[0]
    assert "Several products fit" in why[1]
    assert why[2].startswith("successor_sku: No product in the catalogue")
    stored = (
        await db.execute(select(FactLineupPlanItem.product_id).where(FactLineupPlanItem.customer_id == customer.id))
    ).scalars().all()
    assert stored == [one.id]
    assert await _products(db) == before


@pytest.mark.anyio
async def test_an_import_type_without_its_own_step_reports_the_rows_without_a_product(world):
    db, tag, mine, one, theirs, _customer = world

    def run(session):
        source = session.scalars(select(SourceDefinition).limit(1)).first()
        job = ImportJob(source_id=source.id, tenant_id=mine, template_slug="none", import_mode="validate", status="running", file_name="x")
        session.add(job)
        session.flush()
        frame = pd.DataFrame({"SKU": [one.sku, one.sales_model_name, theirs.sku, f"TWIN-{tag}", ""]})
        errors = _process_inventory_sku_gate(session, job, frame, {"SKU": "sku"})
        session.flush()
        rows = session.execute(
            select(ImportRowResult.row_number, ImportRowResult.code)
            .where(ImportRowResult.job_id == job.id).order_by(ImportRowResult.row_number)
        ).all()
        return errors, [tuple(r) for r in rows]

    assert await db.run_sync(run) == (2, [(3, "unmatched_product"), (4, "unmatched_product"), (5, "blank_sku")])
