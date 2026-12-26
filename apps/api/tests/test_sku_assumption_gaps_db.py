"""The file of line-up products without a SKU assumption: download, fill in, upload, reserve.

Real SQL on cip_test inside ``rolled_back_async_session``: nothing is written for good.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime

import pytest
from app.models.commercial_planner import CommercialSkuAssumption
from app.models.fx_rate import FxDailyRate
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner.sku_assumption_gaps import (
    lineup_quarters,
    missing_products_csv,
)
from app.services.commercial_planner.sku_economics_import import (
    TEMPLATE_HEADERS,
    apply_sku_economics_import,
    preview_sku_economics_import,
)
from app.services.lineup import reservation_terms as terms
from sqlalchemy import select
from tests.rolled_back_async_session import rolled_back_async_session
from tests.test_lineup_reservation_terms_db import PERIOD, World, _reasons

AS_OF = date(2097, 7, 2)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def world():
    async with rolled_back_async_session() as db:
        yield World(db)


@pytest.fixture
def tenant(monkeypatch):
    """VAT 15%, prices in a currency no other test stores a rate for."""
    monkeypatch.setattr(tenant_profile, "configured_vat_rate_pct", lambda _t="default": 0.15)
    monkeypatch.setattr(tenant_profile, "tenant_currency_code", lambda _t="default": "XTS")


async def rate(world, value, day):
    await world.add(
        FxDailyRate(
            rate_date=day,
            quote_pair="USDXTS",
            rate=value,
            source="test",
            fetched_at=datetime.now(UTC),
        )
    )


async def download(world, period=PERIOD):
    def run(sync):
        return missing_products_csv(sync, period_label=period, tenant_id="default", as_of=AS_OF)

    return await world.db.run_sync(run)


def rows_of(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def filled(rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, TEMPLATE_HEADERS)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode()


async def gap_world(world):
    """One product ready, two without an assumption, all with terms and a distributor."""
    customer, _ready, distributor, _item = await world.ready(units=10)
    small, big = await world.product(sku=False), await world.product(sku=False)
    for product, units in ((small, 5), (big, 100)):
        await world.line(customer, product, distributor)
        await world.item(customer, product, units=units)
    # Another quarter's product is not in this quarter's file.
    await world.item(
        customer, await world.product(sku=False), label="2096Q1", start=date(2096, 1, 1)
    )
    return small, big


@pytest.mark.anyio
async def test_file_lists_only_missing_products_and_fills_in_only_what_is_known(world, tenant):
    small, big = await gap_world(world)
    await rate(world, 19.5, date(2097, 7, 1))
    await rate(world, 18.0, date(2097, 6, 1))
    await rate(world, 25.0, date(2097, 7, 3))
    text = await download(world)
    assert text.splitlines()[0] == ",".join(TEMPLATE_HEADERS)
    rows = rows_of(text)
    assert [r["sku"] for r in rows] == [big.sku, small.sku]
    for row in rows:
        assert (row["vat_rate_pct"], row["fx_plan_currency_per_cost_currency"]) == ("0.15", "19.5")
        assert row["controlled_cost_currency_code"] == "USD"
        assert row["controlled_cost_amount"] == ""
        assert row["reserve_total_pct"] == ""
        assert row["campaign_support_reserve_split_pct"] == ""


@pytest.mark.anyio
async def test_unknown_vat_and_rate_stay_empty(world, tenant, monkeypatch):
    await gap_world(world)
    monkeypatch.setattr(tenant_profile, "configured_vat_rate_pct", lambda _t="default": None)
    row = rows_of(await download(world))[0]
    assert row["vat_rate_pct"] == row["fx_plan_currency_per_cost_currency"] == ""
    assert row["controlled_cost_currency_code"] == ""


@pytest.mark.anyio
async def test_the_filled_in_file_uploads_and_the_reservation_grows(world, tenant):
    small, big = await gap_world(world)
    await rate(world, 20.0, date(2097, 7, 1))
    before, coverage = await world.derive()
    assert _reasons(coverage) == {terms.MISSING_SKU: 2} and len(before) == 1

    rows = rows_of(await download(world))
    untouched = await preview_sku_economics_import(world.db, filled(rows))
    assert untouched["summary"]["skipped"] == 2 and untouched["can_apply"] is False

    rows[0].update(
        controlled_cost_amount="300",
        reserve_total_pct="10",
        campaign_support_reserve_split_pct="60",
    )
    content = filled(rows)
    preview = await preview_sku_economics_import(world.db, content)
    assert [(r["action"], r["blocking"]) for r in preview["rows"]] == [
        ("create", False),
        ("skip", False),
    ]
    assert preview["can_apply"] is True
    assert (await apply_sku_economics_import(world.db, content))["applied_creates"] == 1
    saved = (
        (
            await world.db.execute(
                select(CommercialSkuAssumption).where(
                    CommercialSkuAssumption.product_id.in_([small.id, big.id])
                )
            )
        )
        .scalars()
        .all()
    )
    assert [s.product_id for s in saved] == [big.id]

    after, coverage = await world.derive()
    assert _reasons(coverage) == {terms.MISSING_SKU: 1}
    total = {row["product_id"]: row["reserved_amount"] for row in after}
    assert total[big.id] == pytest.approx(41.013 * 100)
    assert [r["sku"] for r in rows_of(await download(world))] == [small.sku]


@pytest.mark.anyio
async def test_a_half_filled_row_still_blocks(world, tenant):
    await gap_world(world)
    rows = rows_of(await download(world))
    rows[0]["controlled_cost_amount"] = "300"
    preview = await preview_sku_economics_import(world.db, filled(rows))
    assert preview["can_apply"] is False and preview["summary"]["blocking_errors"] == 1


@pytest.mark.anyio
async def test_quarters_count_products_once_and_spellings_together(world):
    customer, *_ = await world.ready()
    product = await world.product(sku=False)
    await world.item(customer, product)
    await world.item(await world.customer(), product, label="97Q3")
    quarters = {q["period_label"]: q for q in await world.db.run_sync(lineup_quarters)}
    assert quarters[PERIOD] == {"period_label": PERIOD, "products": 2, "missing": 1}


def test_a_period_that_is_not_a_quarter_is_refused():
    from app.main import app
    from fastapi.testclient import TestClient

    path = "/api/v1/commercial-planner/sku-assumptions/lineup-gaps.csv"
    assert TestClient(app).get(path, params={"period_label": "soon"}).status_code in (400, 401)
