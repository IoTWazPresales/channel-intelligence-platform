"""The aged list and the shared stock calculation against real rows. One rolled-back transaction; cip_test only."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.query.model.compiler import compile_plan, compile_stock_by_customer
from app.query.model.graph import V2Request, plan_request
from app.query.model.loader import default_model
from app.query.model.stock_by_customer import _parts, covers, tile_rows, tile_totals
from app.services.channel_intelligence.cst_read_model import load_cst_read_model
from app.services.channel_intelligence.sell_through_overview import (
    OverviewFilters,
    load_stock_positions,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

TENANT = "dash-load-test"
LAST = date(2026, 10, 12)


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
    engine.dispose()


_n = 0


def _row(db, cid, pid, start, units=0, *, soh=None, site=None, grain="week", price=None):
    global _n
    _n += 1
    db.add(
        FactCustomerSellthrough(
            source_key=f"dash-load-{_n}",
            tenant_id=TENANT,
            customer_id=cid,
            product_id=pid,
            period_start_date=start,
            period_type="monthly" if grain == "month" else "weekly",
            period_grain=grain,
            units_sold=units,
            unit_sell_price=price,
            vat_basis="ex_vat",
            reported_soh=soh,
            site_label=site,
        )
    )


def _seed(db):
    customers = []
    for code in ("DLA", "DLB", "DLC"):
        c = DimCustomer(code=code, name=f"{code} Retail", is_key_account=True)
        db.add(c)
        customers.append(c)
    products = []
    for tag in ("still", "moving", "gone", "twice"):
        p = DimProduct(sku=f"DL-{tag}", name=f"Load {tag}", sales_model_name=tag, business_unit="NB")
        db.add(p)
        products.append(p)
    db.flush()
    a, b, c = (int(x.id) for x in customers)
    still, moving, gone, twice = (int(x.id) for x in products)
    for ago in range(10):
        day = LAST - timedelta(weeks=ago)
        _row(db, a, still, day, soh=9, site="Store A")
        _row(db, a, moving, day, 5, soh=20, site="Store A")
        if ago:  # not on the latest report any more
            _row(db, a, gone, day, soh=50, site="Store A")
        # Two rows for one product, store and date: two article codes for one product.
        _row(db, a, twice, day, soh=3, site="Store B")
        _row(db, a, twice, day, soh=4, site=" Store B ")
        # A customer whose latest report is older than everyone else's.
        _row(db, b, still, day - timedelta(weeks=6), soh=2)
        # A customer that reports sales but never stock.
        _row(db, c, moving, day, 3)
    db.flush()
    return (a, b, c), (still, moving, gone, twice)


def _by_product(out):
    return {(i["customer_id"], i["product_id"]): i for i in out["items"]}


def test_aged_list_follows_the_reported_stock_rule(session: Session) -> None:
    (a, b, c), (still, moving, gone, twice) = _seed(session)
    aged = load_cst_read_model(session, tenant_id=TENANT, aged_only=True, page_size=50)
    assert aged["as_of"] == LAST.isoformat()
    got = {k: v["aged_factors"]["latest_soh"] for k, v in _by_product(aged).items()}
    assert got == {(a, still): 9.0, (a, twice): 7.0, (b, still): 2.0}
    assert [i["aged_factors"]["latest_soh"] for i in aged["items"]] == [9.0, 7.0, 2.0]
    assert aged["items"][0]["customer_name"]

    full = load_cst_read_model(session, tenant_id=TENANT, page_size=500)
    rows = _by_product(full)
    assert rows[(a, gone)]["factors"]["latest_soh"] == 0.0
    assert rows[(c, moving)]["factors"]["latest_soh"] is None
    assert {k for k, v in rows.items() if v["aged_dead_stock"]} == set(got)
    # The same stock as the "Reported stock on hand" tile, customer by customer and product by product.
    f = OverviewFilters(date_from=LAST - timedelta(days=90), date_to=LAST, tenant_id=TENANT)
    positions, _dates = load_stock_positions(session, f, LAST)
    tile = {k: float(v["soh"]) for k, v in positions.items() if v["soh"]}
    assert {k: v["factors"]["latest_soh"] for k, v in rows.items() if v["factors"]["latest_soh"]} == tile


def test_full_list_groups_by_store_pages_and_is_measured_to_one_day(session: Session) -> None:
    (a, b, _c), (_still, moving, gone, _twice) = _seed(session)
    full = load_cst_read_model(session, tenant_id=TENANT, page_size=500)
    assert full["total"] == len(full["items"]) == 6
    assert full["items"][0]["product_id"] == moving and full["items"][0]["velocity_4wk"] == 5.0
    assert full["items"][0]["site_label"] == "Store A" and full["items"][0]["data_state"] == "ok"
    assert full["items"][-1]["customer_id"] == b  # most recently reported first
    assert _by_product(full)[(a, gone)]["last_period"] == (LAST - timedelta(weeks=1)).isoformat()
    pages = [load_cst_read_model(session, tenant_id=TENANT, page=p, page_size=4) for p in (1, 2, 3)]
    assert [i for p in pages for i in p["items"]] == full["items"]
    # A product filter narrows the list, never which report is the latest one.
    one = load_cst_read_model(session, tenant_id=TENANT, product_id=gone, as_of=LAST)
    assert one["items"][0]["factors"]["latest_soh"] == 0.0


@pytest.mark.parametrize("window", [(LAST - timedelta(weeks=5), LAST), (None, LAST - timedelta(weeks=3)), (None, None), (LAST + timedelta(days=30), LAST + timedelta(days=60))])
@pytest.mark.parametrize("by", [[], ["customer"]])
@pytest.mark.parametrize("filtered", [False, True])
def test_the_shared_stock_calculation_equals_the_general_route(session: Session, window, by, filtered) -> None:
    (a, _b, c), _p = _seed(session)
    dm = default_model()
    m = "cst_sellthrough."
    plan = plan_request(
        dm,
        V2Request(
            # "Per week" needs both ends of the window.
            measures=[m + "reported_soh", m + "stock_cover", m + "units", *([m + "units_per_week"] if None not in window else [])],
            breakdowns=by,
            filters={"customer": [a, c]} if filtered else {},
            period_grain=None,
            period_from=window[0],
            period_to=window[1],
        ),
        v1_catalog=None,
    )
    assert not plan.refusals
    assert covers(dm, plan)
    compiled = compile_plan(dm, plan, tenant_id=TENANT)
    stock, units = _parts(plan)
    shared = [
        dict(r._mapping)
        for r in session.execute(
            compile_stock_by_customer(
                dm, plan.model, stock=stock, units=units, tenant_id=TENANT, period_from=window[0], period_to=window[1],
                customer_ids=sorted([a, c]) if filtered else None,
            )
        )
    ]
    general = [dict(r._mapping) for r in session.execute(compiled.rows)]
    mine = [r._mapping for r in tile_rows(plan, compiled.measure_labels, shared)]
    assert [{k: g[k] for k in r} for r, g in zip(mine, general, strict=True)] == mine
    totals = dict(session.execute(compiled.totals).one()._mapping)
    row, cover = tile_totals(plan, compiled.total_labels, shared)
    assert {k: totals[k] for k in row} == row
    assert cover == session.execute(compiled.stock_cover_total).scalar_one()


@pytest.mark.parametrize(
    "over",
    [
        {"breakdowns": ["product"]},
        {"filters": {"product": [1]}},
        {"measures": ["cst_sellthrough.units"]},
        {"measures": ["cst_sellthrough.reported_soh", "cst_sellthrough.stores_reporting"]},
        {"breakdowns": ["period"], "period_grain": "month"},
    ],
)
def test_other_requests_keep_the_general_route(over) -> None:
    dm = default_model()
    base = {"measures": ["cst_sellthrough.reported_soh"], "breakdowns": [], "filters": {}, "period_grain": None}
    plan = plan_request(dm, V2Request(**{**base, **over}), v1_catalog=None)
    assert plan.refusals or not covers(dm, plan)
