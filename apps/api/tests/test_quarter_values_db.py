"""Costs and reserves per product, quarter and customer: finding them, uploading them, keeping them.

Real SQL on cip_test inside ``rolled_back_async_session``: nothing is written for good.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from app.core.product_line_scope import request_editable_product_lines
from app.core.tenant_scope import request_tenant_id
from app.models.commercial_planner import CommercialSkuAssumption
from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fx_rate import FxDailyRate
from app.services import commercial_tenant_profile as tenant_profile
from app.services.commercial_planner import quarter_values as qv
from app.services.commercial_planner.quarter_values_file import build_file, read_file
from app.services.commercial_planner.sku_assumption_gaps import (
    lineup_quarters,
    quarter_file,
    quarter_file_rows,
)
from app.services.commercial_planner.sku_economics_import import (
    PreviewOutdated,
    preview_upload,
    save_upload,
)
from app.services.cpor.case_margin import build_case_margin
from app.services.cpor.support_bias import build_support_bias
from app.services.lineup import reservation_terms as terms
from sqlalchemy import select
from tests.rolled_back_async_session import rolled_back_async_session
from tests.test_lineup_reservation_terms_db import PERIOD, RESERVE_PER_UNIT, World, _reasons

Q3, Q4 = PERIOD, "2097Q4"
Q4_START = date(2097, 10, 1)
AS_OF = date(2097, 7, 2)
COLUMNS = (
    "quarter",
    "customer",
    "sku",
    "controlled_cost_amount",
    "controlled_cost_currency_code",
    "fx_plan_currency_per_cost_currency",
    "vat_rate_pct",
    "reserve_total_pct",
    "promo_reserve_split_pct",
)
FULL = {
    "controlled_cost_amount": "300",
    "controlled_cost_currency_code": "USD",
    "fx_plan_currency_per_cost_currency": "20",
    "vat_rate_pct": "15%",
    "reserve_total_pct": "10%",
    "promo_reserve_split_pct": "60%",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Values(World):
    """A line-up for two quarters, with uploads."""

    async def lineup(self, *quarters: str, units: int = 10):
        customer, distributor = await self.customer(), await self.distributor()
        product = await self.product(sku=False)
        await self.line(customer, product, distributor)
        for quarter in quarters:
            start = date(int(quarter[:4]), 3 * int(quarter[5]) - 2, 1)
            await self.item(customer, product, label=quarter, start=start, units=units)
        return customer, product

    async def preview(self, content: bytes, quarter: str, customer: DimCustomer | None = None):
        cid = customer.id if customer else None
        return (await self.db.run_sync(lambda s: preview_upload(s, content, quarter=quarter, customer_id=cid)))[0]

    async def upload(self, quarter: str, *rows: dict, customer: DimCustomer | None = None, name="costs.csv"):
        content = sheet(quarter, *rows, customer=customer)
        shown = await self.preview(content, quarter, customer)
        assert shown["error"] is None and shown["summary"]["rejected"] == 0, shown
        await self.save(content, quarter, shown["fingerprint"], customer, name)
        return shown

    async def save(self, content, quarter, fingerprint, customer=None, name="costs.csv"):
        return await self.db.run_sync(
            lambda s: save_upload(
                s,
                content,
                quarter=quarter,
                customer_id=customer.id if customer else None,
                fingerprint=fingerprint,
                saved_by="planner",
                file_name=name,
            )
        )

    async def values(self, product, quarter, customer=None):
        cid = customer.id if customer else None
        book = await qv.load_values_async(self.db, [product.id], customer_ids=[cid])
        return book.get(product.id, quarter, cid)

    async def reserved(self, quarter: str) -> float | None:
        planned, _coverage = await self.derive(quarter)
        return sum(r["reserved_amount"] for r in planned) if planned else None

    async def rows(self, product) -> list[CommercialSkuAssumption]:
        stmt = select(CommercialSkuAssumption).where(CommercialSkuAssumption.product_id == product.id)
        return list((await self.db.scalars(stmt.order_by(CommercialSkuAssumption.id))).all())


def sheet(quarter: str, *rows: dict, customer: DimCustomer | None = None) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, COLUMNS)
    writer.writeheader()
    who = customer.name if customer else "All customers"
    writer.writerows({"quarter": quarter, "customer": who, **row} for row in rows)
    return buf.getvalue().encode()


def full(product: DimProduct, **over: str) -> dict[str, str]:
    return {"sku": product.sku, **FULL, **over}


@pytest.fixture
async def world():
    async with rolled_back_async_session() as db:
        values = Values(db)
        token = request_tenant_id.set(values.tag)  # the uploads come from this tenant
        yield values
        request_tenant_id.reset(token)


@pytest.fixture
def tenant(monkeypatch):
    """VAT 15%, prices in a currency no other test stores a rate for."""
    monkeypatch.setattr(tenant_profile, "configured_vat_rate_pct", lambda _t="default": 0.15)
    monkeypatch.setattr(tenant_profile, "tenant_currency_code", lambda _t="default": "XTS")


async def rate(world, value, day):
    await world.add(
        FxDailyRate(rate_date=day, quote_pair="USDXTS", rate=value, source="test", fetched_at=datetime.now(UTC))
    )


# --- which value applies ------------------------------------------------------


@pytest.mark.anyio
async def test_a_new_quarter_does_not_change_the_quarter_before_it(world):
    _customer, product = await world.lineup(Q3, Q4)
    await world.upload(Q3, full(product))
    before = await world.reserved(Q3)
    assert before == pytest.approx(RESERVE_PER_UNIT * 10)
    assert await world.reserved(Q4) is None  # not borrowed from Q3

    await world.upload(Q4, full(product, reserve_total_pct="20%", fx_plan_currency_per_cost_currency="25"))
    assert await world.reserved(Q3) == before
    assert await world.reserved(Q4) == pytest.approx(RESERVE_PER_UNIT * 10 * 2 * 20 / 25)


@pytest.mark.anyio
async def test_a_missing_quarter_names_the_last_known_one_and_never_uses_it(world):
    _customer, product = await world.lineup(Q3, Q4)
    await world.upload(Q3, full(product))
    book = await qv.load_values_async(world.db, [product.id])
    assert book.get(product.id, Q4) is None
    told = book.describe(product.id, Q4)
    assert told["last_known"] == Q3 and set(told["missing"]) == set(qv.REQUIRED_FIELDS)
    # A later quarter is not "last known" either.
    assert book.describe(product.id, "2097Q2")["last_known"] is None
    _planned, coverage = await world.derive(Q4)
    assert _reasons(coverage) == {terms.MISSING_SKU: 1}
    assert [r["period_label"] for r in coverage["missing_values_quarters"]] == [Q4]


@pytest.mark.anyio
async def test_a_customers_own_value_comes_before_the_quarters(world):
    customer, product = await world.lineup(Q3, Q4)
    other = await world.customer()
    await world.upload(Q3, full(product))
    await world.upload(Q3, {"sku": product.sku, "reserve_total_pct": "25%"}, customer=customer)

    own = await world.values(product, Q3, customer)
    assert (own.reserve_total_pct, own.controlled_cost_amount) == (0.25, 300)
    assert own.sources["reserve_total_pct"] == "customer"
    assert own.sources["controlled_cost_amount"] == "quarter"
    assert (await world.values(product, Q3, other)).reserve_total_pct == 0.10
    assert (await world.values(product, Q3)).reserve_total_pct == 0.10
    assert await world.values(product, Q4, customer) is None
    assert await world.reserved(Q3) == pytest.approx(RESERVE_PER_UNIT * 10 * 2.5)


@pytest.mark.anyio
async def test_an_undated_row_applies_until_the_quarter_has_its_own(world):
    _customer, product = await world.lineup(Q3, Q4)
    old = await world.add(
        CommercialSkuAssumption(product_id=product.id, reserve_total_pct=0.10, vat_rate_pct=0.15)
    )
    assert (await world.values(product, Q3)).sources == {
        "reserve_total_pct": "no_quarter",
        "vat_rate_pct": "no_quarter",
    }
    await world.upload(Q3, full(product, reserve_total_pct="12%"))
    assert (await world.values(product, Q3)).reserve_total_pct == 0.12
    assert (await world.values(product, Q4)).reserve_total_pct == 0.10
    await world.db.refresh(old)
    assert old.period_label is None and old.superseded_at is None


@pytest.mark.anyio
async def test_a_reserve_without_a_cost_gives_a_reservation(world):
    _customer, product = await world.lineup(Q3)
    row = full(product, controlled_cost_amount="")
    await world.upload(Q3, row)
    values = await world.values(product, Q3)
    assert values.controlled_cost_amount is None
    assert await world.reserved(Q3) == pytest.approx(RESERVE_PER_UNIT * 10)


@pytest.mark.anyio
async def test_a_cost_without_a_reserve_gives_none_and_no_guess(world):
    _customer, product = await world.lineup(Q3)
    await world.upload(Q3, full(product, reserve_total_pct="", promo_reserve_split_pct=""))
    values = await world.values(product, Q3)
    assert values.controlled_cost_amount == 300
    assert values.reserve_total_pct is None and values.promo_reserve_split_pct is None
    assert await world.reserved(Q3) is None
    # The reserve arrives later, alone. The cost stays.
    await world.upload(Q3, {"sku": product.sku, "reserve_total_pct": "10%"})
    assert (await world.values(product, Q3)).controlled_cost_amount == 300
    assert await world.reserved(Q3) == pytest.approx(RESERVE_PER_UNIT * 10)


def test_a_rate_in_another_currency_is_not_used_with_the_cost():
    def row(label, **v):
        base = dict.fromkeys(qv.VALUE_FIELDS)
        return qv.StoredValues(id=1, product_id=1, period_label=label, customer_id=None, **{**base, **v})

    book = qv.ValueBook(
        [
            row(None, controlled_cost_currency_code="USD", fx_plan_currency_per_cost_currency=18.0),
            row(Q3, controlled_cost_currency_code="CNY", controlled_cost_amount=900.0),
        ]
    )
    values = book.get(1, Q3)
    assert (values.controlled_cost_currency_code, values.fx_plan_currency_per_cost_currency) == ("CNY", None)


@pytest.mark.parametrize(
    ("label", "start", "quarter"),
    [("26Q3", None, "2026Q3"), ("2026-Q3", None, "2026Q3"), (None, date(2026, 5, 9), "2026Q2"), ("Q4", None, None)],
)
def test_every_spelling_of_a_quarter_is_one_quarter(label, start, quarter):
    assert qv.quarter_of(label, start) == quarter


# --- uploading ----------------------------------------------------------------


@pytest.mark.anyio
async def test_a_second_upload_keeps_the_first(world):
    _customer, product = await world.lineup(Q3)
    await world.upload(Q3, full(product), name="first.csv")
    shown = await world.upload(Q3, full(product, controlled_cost_amount="310"), name="second.csv")
    assert shown["summary"]["changed"] == 1
    [change] = shown["rows"][0]["changes"]
    assert (change["field"], change["old"], change["new"]) == ("controlled_cost_amount", 300, 310)

    first, second = await world.rows(product)
    await world.db.refresh(first)
    assert (first.source_file, float(first.controlled_cost_amount)) == ("first.csv", 300)
    assert first.superseded_at is not None and first.superseded_by == "planner"
    assert (second.source_file, second.saved_by, second.superseded_at) == ("second.csv", "planner", None)
    uploads = await world.db.run_sync(lambda s: qv.list_uploads(s, quarter=Q3))
    assert {u["source_file"]: u["in_use"] for u in uploads} == {"first.csv": 0, "second.csv": 1}


@pytest.mark.anyio
async def test_the_same_file_twice_changes_nothing(world):
    customer, product = await world.lineup(Q3)
    for who in (None, customer):
        over = {"reserve_total_pct": "33.333%"} if who else {}
        await world.upload(Q3, full(product, **over), customer=who)
        n = len(await world.rows(product))
        again = await world.upload(Q3, full(product, **over), customer=who)
        assert again["summary"]["unchanged"] == 1 and again["summary"]["to_save"] == 0
        assert len(await world.rows(product)) == n


@pytest.mark.anyio
async def test_the_preview_sorts_the_rows_and_saves_nothing(world):
    _customer, product = await world.lineup(Q3)
    more = [await world.product(sku=False) for _ in range(4)]
    await world.upload(Q3, full(product), full(more[0]))
    content = sheet(
        Q3,
        full(product),
        full(more[0], reserve_total_pct="11%"),
        full(more[1]),
        full(more[2], controlled_cost_amount="", reserve_total_pct="", promo_reserve_split_pct=""),
        full(more[3], controlled_cost_amount="-5"),
        full(more[1]),
        {"sku": "no such product", **FULL},
    )
    shown = await world.preview(content, Q3)
    assert [r["status"] for r in shown["rows"]] == [
        "unchanged",
        "changed",
        "new",
        "empty",
        "rejected",
        "rejected",
        "rejected",
    ]
    assert all(r["messages"] for r in shown["rows"] if r["status"] == "rejected")
    assert await world.rows(more[1]) == []
    # The good rows are saved, the rejected ones are not.
    await world.save(content, Q3, shown["fingerprint"])
    assert len(await world.rows(more[1])) == 1 and await world.rows(more[3]) == []


@pytest.mark.anyio
async def test_a_file_for_another_quarter_or_customer_is_refused(world):
    customer, product = await world.lineup(Q3)
    other = await world.customer()
    whole, own = sheet(Q3, full(product)), sheet(Q3, full(product), customer=customer)
    assert "2097Q3" in (await world.preview(whole, Q4))["error"]
    assert customer.name in (await world.preview(own, Q3))["error"]
    assert customer.name in (await world.preview(own, Q3, other))["error"]
    assert "All customers" in (await world.preview(whole, Q3, customer))["error"]
    with pytest.raises(ValueError, match="2097Q3"):
        await world.save(whole, Q4, "x")
    assert await world.rows(product) == []


@pytest.mark.anyio
async def test_a_save_after_someone_elses_save_is_stopped(world):
    _customer, product = await world.lineup(Q3)
    content = sheet(Q3, full(product))
    shown = await world.preview(content, Q3)
    await world.upload(Q3, full(product, controlled_cost_amount="310"))
    with pytest.raises(PreviewOutdated):
        await world.save(content, Q3, shown["fingerprint"])


@pytest.mark.anyio
async def test_only_a_product_line_the_user_may_edit_is_saved(world):
    _customer, product = await world.lineup(Q3)
    product.product_line = "A"
    await world.db.flush()
    token = request_editable_product_lines.set(frozenset({"B"}))
    try:
        shown = await world.preview(sheet(Q3, full(product)), Q3)
    finally:
        request_editable_product_lines.reset(token)
    assert shown["rows"][0]["status"] == "rejected" and shown["summary"]["to_save"] == 0


# --- the file to fill in ------------------------------------------------------


@pytest.mark.anyio
async def test_the_download_lists_what_the_quarter_misses_and_uploads_again(world, tenant):
    customer, ready = await world.lineup(Q3, Q4)
    gap = await world.product(sku=False)
    await world.item(customer, gap, units=500)
    await world.upload(Q3, full(ready))
    await rate(world, 19.5, date(2097, 7, 1))
    await rate(world, 25.0, date(2097, 7, 3))

    async def download(quarter, **kw):
        args = {"quarter": quarter, "tenant_id": "default", "as_of": AS_OF, **kw}
        return await world.db.run_sync(lambda s: quarter_file_rows(s, **args))

    [row] = await download(Q3)
    assert (row["sku"], row["quarter"], row["customer"]) == (gap.sku, Q3, "All customers")
    assert (row["vat_rate_pct"], row["fx_plan_currency_per_cost_currency"]) == (0.15, 19.5)
    assert row["exchange_rate_date"] == "2097-07-01"
    assert row["controlled_cost_amount"] is None and row["reserve_total_pct"] is None
    assert [r["sku"] for r in await download(Q3, only_missing=False)] == [gap.sku, ready.sku]
    # A product with values in Q3 only is missing in Q4, with Q3 named and nothing filled in from it.
    [later] = await download(Q4)
    assert later["sku"] == ready.sku and later["controlled_cost_amount"] is None
    assert "Last known 2097Q3: PM cost 300 USD" in later["note"]
    assert [r["sku"] for r in await download(Q3, customer_id=customer.id)] == [gap.sku]

    content = await world.db.run_sync(
        lambda s: quarter_file(s, quarter=Q3, tenant_id="default", as_of=AS_OF, only_missing=False)
    )
    shown = await world.preview(content, Q3)
    assert [r["status"] for r in shown["rows"]] == ["empty", "unchanged"]
    quarters = {q["period_label"]: q for q in await world.db.run_sync(lineup_quarters)}
    assert (quarters[Q3]["products"], quarters[Q3]["missing"]) == (2, 1)
    assert quarters[Q3]["customers"] == [
        {"customer_id": customer.id, "customer_name": customer.name, "products": 2, "missing": 1}
    ]


@pytest.mark.anyio
async def test_unknown_vat_and_rate_stay_empty(world, tenant, monkeypatch):
    await world.lineup(Q3)
    monkeypatch.setattr(tenant_profile, "configured_vat_rate_pct", lambda _t="default": None)
    [row] = await world.db.run_sync(lambda s: quarter_file_rows(s, quarter=Q3, tenant_id="default", as_of=AS_OF))
    assert row["vat_rate_pct"] is row["fx_plan_currency_per_cost_currency"] is None
    assert row["controlled_cost_currency_code"] is None


def test_the_excel_file_reads_back_as_written_and_names_are_text():
    row = {"quarter": Q3, "customer": "=1+1", "sku": "A", "controlled_cost_amount": 300.5, "reserve_total_pct": 0.01}
    [(number, back)], problem = read_file(build_file([row]))
    assert problem is None and number == 2
    assert back["customer"] == "=1+1"
    assert (back["controlled_cost_amount"], back["reserve_total_pct"]) == ("300.5", "1.00%")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"", "empty"),
        (b"sku,dap_local\nX,1\n", "not allowed"),
        (b"sku,sku\nX,Y\n", "twice"),
        (b"note\nX\n", "no SKU"),
        (b"PK\x03\x04broken", "cannot be opened"),
    ],
)
def test_a_file_that_cannot_be_used_says_why(content, problem):
    assert problem in read_file(content)[1]


# --- promotions ---------------------------------------------------------------


@pytest.mark.anyio
async def test_a_promotion_with_two_customers_uses_each_customers_own_values(world):
    first, product = await world.lineup(Q3)
    second = await world.customer()
    distributor = await world.distributor()
    await world.upload(Q3, full(product))
    own = full(product, controlled_cost_amount="200", reserve_total_pct="20%")
    await world.upload(Q3, own, customer=second)
    case = await world.add(
        CporCase(
            case_code=world._next("CASE"),
            promotion_type="Sell out",
            currency_code="ZAR",
            channel="Retail",
            customer_id=first.id,
            tenant_id=world.tag,
            status="approved",
            window_start=date(2097, 8, 1),
            window_end=date(2097, 8, 31),
            roe_snapshot=20,
        )
    )
    for customer, start in ((first, date(2097, 8, 1)), (second, date(2097, 8, 1)), (second, Q4_START)):
        await world.add(
            CporCaseLine(
                case_id=case.id,
                customer_id=customer.id,
                product_id=product.id,
                distributor_id=distributor.id,
                window_start=start,
                window_end=start,
                srp=11500,
                vat_rate=0.15,
                dealer_margin_pct=0.10,
                support_usd=5,
                estimate_qty=10,
            )
        )
    margin = await world.db.run_sync(lambda s: build_case_margin(s, case))
    lines = sorted(margin["lines"], key=lambda r: r["line_id"])
    # The last line starts in Q4, which has no values.
    assert [r["pm_controlled_cost_per_unit"] for r in lines] == [300, 200, None]
    assert [r["values_quarter"] for r in lines] == [Q3, Q3, Q4]

    support = await world.db.run_sync(lambda s: build_support_bias(s, case_id=case.id))
    by_line = {r["line_id"]: r for r in support["cases"][0]["lines"]}
    planned = [by_line[r["line_id"]]["planned_usd"] for r in lines]
    assert planned[1] == pytest.approx(2 * planned[0]) and planned[2] is None


# --- one place reads the table ------------------------------------------------


def test_only_the_shared_function_reads_the_table():
    """Every reader asks ``quarter_values``. The last entry only counts references to a product."""
    app = Path(qv.__file__).parents[2]
    allowed = {
        "models/commercial_planner.py",
        "models/__init__.py",
        "services/commercial_planner/quarter_values.py",
        "services/product_usage.py",
    }
    names = re.compile(r"CommercialSkuAssumption\b|(?:from|join|update|into)\s+commercial_sku_assumption\b", re.I)
    found = {
        path.relative_to(app).as_posix()
        for path in app.rglob("*.py")
        if names.search(path.read_text(encoding="utf-8"))
    }
    assert found <= allowed
