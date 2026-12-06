"""Readers that value or average what was sold use the realised price (Warren 2026-12-04).

A promo week's average price is revenue / units (``realised_unit_price``) when the file gave it,
not the regular selling price; a week without a realised price keeps the selling price. Planner
SRP readers keep the regular price. One rolled-back transaction; cip_test only.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.sync_url import sqlalchemy_sync_engine_url
from app.models.dimensions import DimCustomer, DimProduct
from app.models.fact_customer_sellthrough import FactCustomerSellthrough
from app.services.channel_intelligence.sell_through_causes import _latest_prices
from app.services.channel_intelligence.sell_through_product import product_detail

TENANT = "st-realised-test"
REGULAR_WEEK = date(2026, 9, 28)
PROMO_WEEK = date(2026, 10, 5)
OLD_WEEK = date(2026, 10, 12)  # loaded before realised prices existed


@pytest.fixture
def session():
    engine = create_engine(sqlalchemy_sync_engine_url(get_settings().database_url_sync))
    with engine.connect() as conn:
        if conn.execute(text("select current_database()")).scalar() != "cip_test":
            pytest.skip("cip_test only")
        if not conn.execute(
            text(
                "select count(*) from information_schema.columns where table_name = "
                "'fact_customer_sellthrough' and column_name = 'realised_unit_price'"
            )
        ).scalar():
            pytest.skip("20261204_0068 is not applied")
        conn.rollback()
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
            outer.rollback()
    engine.dispose()


def _seed(db: Session) -> tuple[int, int]:
    c = DimCustomer(code="ST-REALISED", name="Realised Retail", is_key_account=True)
    p = DimProduct(sku="ST-REALISED-1", name="Realised product", business_unit="NB")
    db.add_all([c, p])
    db.flush()
    weeks = [
        (REGULAR_WEEK, 100.0, 100.0, False),
        (PROMO_WEEK, 100.0, 80.0, True),
        (OLD_WEEK, 100.0, None, None),
    ]
    for i, (week, regular, realised, promo) in enumerate(weeks):
        db.add(
            FactCustomerSellthrough(
                source_key=f"st-realised-{i}",
                tenant_id=TENANT,
                customer_id=c.id,
                product_id=p.id,
                period_start_date=week,
                period_type="weekly",
                period_grain="week",
                units_sold=10,
                unit_sell_price=regular,
                realised_unit_price=realised,
                on_promo=promo,
                vat_basis="inc_vat",
            )
        )
    db.flush()
    return int(c.id), int(p.id)


def test_causes_average_price_of_a_promo_week_is_the_realised_price(session: Session) -> None:
    cid, pid = _seed(session)
    prices = dict(_latest_prices(session, TENANT, [pid], REGULAR_WEEK, "inc_vat", 0.15)[(cid, pid)])
    assert prices == {REGULAR_WEEK: 100.0, PROMO_WEEK: 80.0, OLD_WEEK: 100.0}


def test_product_detail_prices_and_value_use_the_realised_price(session: Session) -> None:
    cid, pid = _seed(session)
    detail = product_detail(
        session, tenant_id=TENANT, product_id=pid, as_of=date(2026, 10, 18), vat="inc_vat", vat_rate=0.15
    )
    assert detail is not None
    row = next(r for r in detail["customers"] if r["customer_id"] == cid)
    by_period = {x["period"]: x["price"] for x in row["price_history"]}
    assert by_period[PROMO_WEEK.isoformat()] == 80.0
    assert by_period[REGULAR_WEEK.isoformat()] == 100.0
    assert by_period[OLD_WEEK.isoformat()] == 100.0
