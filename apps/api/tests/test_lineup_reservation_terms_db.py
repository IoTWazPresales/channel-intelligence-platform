"""The planned reservation, calculated from each customer's and distributor's own terms.

Real SQL on cip_test inside ``rolled_back_async_session``: nothing is written for good.
"""

from __future__ import annotations

import secrets
from datetime import date, timedelta

import pytest
from app.api.v1.endpoints import lineup as endpoint
from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.commercial_planner import (
    CommercialCustomerTerm,
    CommercialDistributorTerm,
    CommercialSkuAssumption,
)
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.facts import FactInboundShipment
from app.models.lineup import FactLineupPlanItem
from app.services.budget_ledger import _reserve_parts
from app.services.cpor.promo_plan_builder import derive_planned_reservation_sync
from app.services.lineup import reservation_terms as terms
from app.services.lineup.budget_position import (
    build_budget_position,
    derive_planned_reservations_sync,
    derive_planned_reservations_with_diagnostics,
)
from fastapi import HTTPException
from tests.rolled_back_async_session import rolled_back_async_session

PERIOD = "2097Q3"
START = date(2097, 7, 1)
MARGIN, REBATE, DISTI = 0.10, 0.02, 0.07
# 11,500 incl VAT -> 10,000 ex VAT -> x 0.90 x 0.98 x 0.93 = 8,202.60, over 20 to the dollar.
SELL_IN = 410.13
RESERVE_PER_UNIT = 41.013


@pytest.fixture
def anyio_backend():
    return "asyncio"


class World:
    def __init__(self, db):
        self.db = db
        self.tag = f"RT-{secrets.token_hex(4)}"
        self.n = 0

    async def add(self, row):
        self.db.add(row)
        await self.db.flush()
        return row

    def _next(self, kind: str) -> str:
        self.n += 1
        return f"{self.tag}-{kind}{self.n}"

    async def customer(self, *, terms_set: bool = True) -> DimCustomer:
        name = self._next("C")
        row = await self.add(DimCustomer(code=name, name=name, tenant_id=self.tag))
        await self.add(CustomerReportConfig(customer_id=row.id, reports_expected=True))
        if terms_set:
            await self.add(
                CommercialCustomerTerm(
                    customer_id=row.id, customer_margin_pct=MARGIN, customer_rebate_pct=REBATE
                )
            )
        return row

    async def distributor(self, margin: float | None = DISTI) -> DimDistributor:
        name = self._next("D")
        row = await self.add(DimDistributor(code=name, name=name, tenant_id=self.tag))
        if margin is not None:
            await self.add(
                CommercialDistributorTerm(distributor_id=row.id, distributor_margin_pct=margin)
            )
        return row

    async def product(self, *, sku: bool = True) -> DimProduct:
        name = self._next("P")
        row = await self.add(DimProduct(sku=name, name=name, tenant_id=self.tag))
        if sku:
            await self.add(
                CommercialSkuAssumption(
                    product_id=row.id,
                    controlled_cost_amount=300,
                    controlled_cost_currency_code="USD",
                    vat_rate_pct=0.15,
                    fx_plan_currency_per_cost_currency=20,
                    reserve_total_pct=0.10,
                    promo_reserve_split_pct=0.6,
                )
            )
        return row

    async def line(self, customer, product, distributor, *, superseded=False, **extra):
        case = await self.add(
            CommercialLineupCase(period_label="2096 Q1", inferred_period_start=date(2096, 1, 1))
        )
        if superseded:
            newer = await self.add(CommercialLineupCase(period_label="2096 Q1"))
            case.superseded_by_case_id = newer.id
        values = {"msrp_local": 11500, "quantity_units": 5, **extra}
        return await self.add(
            CommercialLineupLine(
                case_id=case.id,
                customer_id=customer.id,
                product_id=product.id,
                distributor_id=None if distributor is None else distributor.id,
                **values,
            )
        )

    async def shipment(self, customer, product, distributor, *, days_ago=30, **over):
        values = {
            "line_state": "shipped",
            "ship_confirm_date": date.today() - timedelta(days=days_ago),
            **over,
        }
        return await self.add(
            FactInboundShipment(
                tenant_id=self.tag,
                source_key=self._next("S"),
                fact_upsert_key=self._next("K"),
                report_type="shipped",
                raw_source_row={},
                product_resolution_status="resolved",
                distributor_resolution_status="resolved",
                customer_id=customer.id,
                product_id=product.id,
                distributor_id=distributor.id,
                **values,
            )
        )

    async def item(self, customer, product, *, units=100, label=PERIOD, start=START):
        return await self.add(
            FactLineupPlanItem(
                customer_id=customer.id,
                product_id=product.id,
                period_start=start,
                period_label=label,
                planned_volume_units=units,
                approval_status="draft",
            )
        )

    async def ready(self, **item):
        customer, product, distributor = (
            await self.customer(),
            await self.product(),
            await self.distributor(),
        )
        await self.line(customer, product, distributor)
        row = await self.item(customer, product, **item)
        return customer, product, distributor, row

    async def derive(self, period=PERIOD, **kw):
        return await self.db.run_sync(
            lambda s: derive_planned_reservations_sync(s, period_label=period, **kw)
        )


@pytest.fixture
async def world():
    async with rolled_back_async_session() as db:
        yield World(db)


def _reasons(coverage) -> dict[str, int]:
    return {row["reason"]: row["items"] for row in coverage["skipped"]}


@pytest.mark.anyio
async def test_full_reservation_uses_the_chain_and_every_caller_agrees(world):
    customer, product, distributor, item = await world.ready()
    planned, coverage = await world.derive()
    assert coverage["status"] == "ok"
    assert (coverage["items_used"], coverage["items_total"]) == (1, 1)
    assert planned[0]["reserved_amount"] == pytest.approx(RESERVE_PER_UNIT * 100)
    assert planned[0]["revenue"] == pytest.approx(SELL_IN * 100)
    # Adding the margins (19%) would have given 405.00 a unit: not the same figure.
    assert planned[0]["revenue"] != pytest.approx(405.0 * 100)

    async_planned, _ = await derive_planned_reservations_with_diagnostics(
        world.db, period_label=PERIOD
    )
    assert async_planned == planned
    draft = await world.db.run_sync(
        lambda s: derive_planned_reservation_sync(s, period_label=PERIOD)
    )
    assert draft["planned_reservation_usd"] == pytest.approx(RESERVE_PER_UNIT * 100)
    campaign, other = await world.db.run_sync(lambda s: _reserve_parts(s, item))
    assert (campaign, other) == (
        pytest.approx(RESERVE_PER_UNIT * 60),
        pytest.approx(RESERVE_PER_UNIT * 40),
    )
    body = endpoint.BuilderEconomicsBody(
        product_id=product.id,
        customer_id=customer.id,
        distributor_id=distributor.id,
        net_requirement_units=100,
        target_srp_local=11500,
    )
    out = await endpoint.post_lineup_builder_economics(body, db=world.db)
    assert out["reservation"]["total"] == pytest.approx(RESERVE_PER_UNIT * 100)


@pytest.mark.anyio
async def test_missing_customer_terms_skip_the_item_and_name_the_customer(world):
    customer = await world.customer(terms_set=False)
    product, distributor = await world.product(), await world.distributor()
    await world.line(customer, product, distributor)
    await world.item(customer, product)
    planned, coverage = await world.derive()
    assert planned == [] and coverage["status"] == "not_configured"
    assert _reasons(coverage) == {terms.MISSING_CUSTOMER_TERMS: 1}
    assert [r["name"] for r in coverage["missing_customer_terms"]] == [customer.name]
    out = await build_budget_position(world.db, period_label=PERIOD)
    assert out["reservation_status"] == "not_configured"
    assert out["tracks"]["money"]["planned_reservation_usd"] is None
    assert out["tracks"]["money"]["remaining_usd"] is None


@pytest.mark.anyio
async def test_missing_distributor_terms_skip_the_item_and_name_the_distributor(world):
    customer, product = await world.customer(), await world.product()
    distributor = await world.distributor(margin=None)
    await world.line(customer, product, distributor)
    await world.item(customer, product)
    _planned, coverage = await world.derive()
    assert _reasons(coverage) == {terms.MISSING_DISTRIBUTOR_TERMS: 1}
    assert [r["name"] for r in coverage["missing_distributor_terms"]] == [distributor.name]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("margins", "reason"),
    [
        ((), terms.NO_DISTRIBUTOR),
        ((0.07, 0.07), None),
        ((0.07, 0.05), terms.DISTRIBUTOR_MARGINS_DIFFER),
    ],
)
async def test_distributor_comes_from_the_customers_current_lines(world, margins, reason):
    customer, product = await world.customer(), await world.product()
    for margin in margins:
        await world.line(customer, product, await world.distributor(margin))
    if not margins:
        await world.line(customer, product, None)
        # Another customer's distributor and a superseded line-up are not this customer's.
        await world.line(await world.customer(), product, await world.distributor())
        await world.line(customer, product, await world.distributor(), superseded=True)
    await world.item(customer, product)
    planned, coverage = await world.derive()
    if reason is None:
        assert planned[0]["reserved_amount"] == pytest.approx(RESERVE_PER_UNIT * 100)
    else:
        assert planned == [] and _reasons(coverage) == {reason: 1}


@pytest.mark.anyio
async def test_distributor_order_is_lineup_then_product_then_customer_shipments(world):
    customer, product, other = (
        await world.customer(),
        await world.product(),
        await world.product(),
    )
    named, by_product, by_customer = [await world.distributor(m) for m in (0.01, 0.02, 0.03)]
    await world.line(customer, product, None)
    await world.item(customer, product)

    async def used():
        planned, coverage = await world.derive()
        if not planned:
            return _reasons(coverage)
        source = planned[0]["distributor_source"]
        assert coverage["distributor_sources"] == {source: 1}
        return source, round(planned[0]["revenue"] / 100 / (SELL_IN / (1 - DISTI)), 4)

    assert await used() == {terms.NO_DISTRIBUTOR: 1}
    await world.shipment(customer, other, by_customer)
    assert await used() == ("shipped_customer", 0.97)
    # Any age counts for the product itself.
    await world.shipment(customer, product, by_product, days_ago=900)
    assert await used() == ("shipped_product", 0.98)
    await world.line(customer, product, named)
    assert await used() == ("lineup", 0.99)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "over",
    [
        {"line_state": "open_order", "ship_confirm_date": None},
        {"line_state": "closed_shipped"},
        {"superseded_by_fact_id": 1},
        {"days_ago": 366},
        {"days_ago": -1},
    ],
)
async def test_only_current_shipped_rows_of_the_last_year_name_a_customers_distributor(world, over):
    customer, product = await world.customer(), await world.product()
    await world.line(customer, product, None)
    await world.item(customer, product)
    await world.shipment(customer, await world.product(), await world.distributor(), **over)
    # Another customer's shipment of the same product is not this customer's.
    await world.shipment(await world.customer(), product, await world.distributor())
    _planned, coverage = await world.derive()
    assert _reasons(coverage) == {terms.NO_DISTRIBUTOR: 1}
    # The same row, shipped and current, does name one.
    await world.shipment(customer, await world.product(), await world.distributor())
    assert (await world.derive())[1]["status"] == "ok"


@pytest.mark.anyio
async def test_several_shipping_distributors_need_one_margin_and_are_named(world):
    customer, product = await world.customer(), await world.product()
    await world.line(customer, product, None)
    await world.item(customer, product)
    first, second = await world.distributor(0.07), await world.distributor(0.07)
    await world.shipment(customer, product, first)
    await world.shipment(customer, product, second)
    planned, _coverage = await world.derive()
    assert planned[0]["reserved_amount"] == pytest.approx(RESERVE_PER_UNIT * 100)
    third = await world.distributor(0.05)
    await world.shipment(customer, product, third)
    planned, coverage = await world.derive()
    assert planned == [] and _reasons(coverage) == {terms.DISTRIBUTOR_MARGINS_DIFFER: 1}
    named = coverage["differing_distributors"]
    assert [row["items"] for row in named] == [1]
    assert {(d["name"], d["margin_pct"]) for d in named[0]["distributors"]} == {
        (first.name, 0.07),
        (second.name, 0.07),
        (third.name, 0.05),
    }


@pytest.mark.anyio
async def test_dap_is_never_read_as_a_shelf_price(world):
    customer, product = await world.customer(), await world.product()
    await world.line(
        customer, product, await world.distributor(), msrp_local=None, dap_evidence_local=410
    )
    await world.item(customer, product)
    planned, coverage = await world.derive()
    assert planned == [] and _reasons(coverage) == {terms.MISSING_SRP: 1}


@pytest.mark.anyio
async def test_import_tax_given_by_the_file_is_taken_off(world):
    customer, product = await world.customer(), await world.product()
    chain = {"inputs": {"import_tax_pct": 0.25}, "sources": {"import_tax_pct": "file"}}
    await world.line(customer, product, await world.distributor(), pricing_chain_json=chain)
    await world.item(customer, product)
    planned, _ = await world.derive()
    assert planned[0]["reserved_amount"] == pytest.approx(RESERVE_PER_UNIT * 100 / 1.25, abs=0.01)


@pytest.mark.anyio
async def test_partial_reservation_never_blocks_a_case(world, monkeypatch):
    import app.services.budget_ledger as ledger
    from app.services.cpor.promo_plan_builder import build_promo_plan_draft

    customer, *_ = await world.ready(units=1)
    await world.item(customer, await world.product(sku=False), units=9)
    _planned, coverage = await world.derive()
    assert coverage["status"] == "partial"
    assert (coverage["items_used"], coverage["items_total"]) == (1, 2)
    assert (coverage["units_used"], coverage["units_total"]) == (1, 10)

    monkeypatch.setattr(ledger, "used_usd", lambda *_a, **_k: 1_000_000.0)

    def draft(sync):
        return build_promo_plan_draft(
            sync, customer_id=customer.id, period_label=PERIOD, tenant_id=world.tag
        )

    check = (await world.db.run_sync(draft))["budget_check"]
    assert check["reservation_status"] == "partial"
    assert check["tracks"]["money"]["planned_reservation_usd"] == pytest.approx(41.013)
    assert check["tracks"]["money"]["remaining_usd"] is None
    assert check["create_blocked"] is False and check["over_budget_warn"] is False
    position = await build_budget_position(world.db, period_label=PERIOD)
    assert position["tracks"]["money"]["status"] == "partial"

    # The same money drawn against a full reservation keeps today's confirm step.
    await world.db.run_sync(
        lambda s: s.query(FactLineupPlanItem)
        .filter(FactLineupPlanItem.planned_volume_units == 9)
        .delete(synchronize_session=False)
    )
    check = (await world.db.run_sync(draft))["budget_check"]
    assert check["reservation_status"] == "ok"
    assert check["over_budget_warn"] is True


@pytest.mark.anyio
async def test_period_is_applied_before_the_row_limit(world):
    customer, product, *_ = await world.ready(label="2096Q1", start=date(2096, 1, 1))
    await world.item(customer, product, label="97Q3")
    planned, coverage = await world.derive(limit=1)
    assert [p["period_label"] for p in planned] == ["97Q3"]
    assert coverage["status"] == "ok"
    _planned, everything = await world.derive(period=None, limit=1)
    assert everything["limit_reached"] is True and everything["status"] != "ok"


@pytest.mark.anyio
async def test_no_lineup_for_the_quarter(world):
    planned, coverage = await world.derive(period="2095Q4")
    assert planned == [] and coverage["status"] == "no_lineup"


@pytest.mark.anyio
async def test_profit_endpoint_cannot_calculate_without_customer_and_distributor(world):
    customer, product, distributor, _ = await world.ready()
    unknown = await world.customer(terms_set=False)
    cases = [
        ({"customer_id": customer.id}, "customer_and_distributor_required"),
        ({"distributor_id": distributor.id}, "customer_and_distributor_required"),
        (
            {"customer_id": unknown.id, "distributor_id": distributor.id},
            "missing_customer_terms",
        ),
    ]
    for ids, code in cases:
        body = endpoint.BuilderEconomicsBody(
            product_id=product.id, net_requirement_units=1, target_srp_local=100, **ids
        )
        with pytest.raises(HTTPException) as err:
            await endpoint.post_lineup_builder_economics(body, db=world.db)
        assert err.value.status_code == 400 and err.value.detail["code"] == code
